"""One outgoing MQTT 3.1.1 connection for selected local server devices."""
from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import logging
import re
import secrets
from contextlib import AsyncExitStack
from dataclasses import dataclass
from datetime import datetime, timezone

from .mqtt_devices import build_device, cover_battery_ids

log = logging.getLogger("smarthomeboard.mqtt")
_SETTING = "homee_mqtt"
_FIELDS = {"enabled", "host", "port", "publisher_id", "node_ids", "control_node_ids"}


def _client(config):
    # The setup process and servers with MQTT disabled never need a broker.
    import aiomqtt

    return aiomqtt.Client(
        config["host"], config["port"], identifier="shb-" + config["publisher_id"],
        protocol=aiomqtt.ProtocolVersion.V311, clean_session=True, keepalive=30,
        timeout=5, max_queued_incoming_messages=64, max_queued_outgoing_messages=64,
    )


def _host(value):
    if not isinstance(value, str):
        raise ValueError("Ungültige homee-Adresse.")
    host = value.strip()
    if not host:
        return ""
    try:
        return str(ipaddress.ip_address(host))
    except ValueError:
        pass
    if (len(host) > 253 or re.fullmatch(r"[0-9.]+", host) or not all(
        re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", label)
        for label in host.removesuffix(".").split(".")
    )):
        raise ValueError("Bitte IP-Adresse oder Hostnamen ohne Protokoll und Port eingeben.")
    return host


def _ids(values):
    if not isinstance(values, list) or any(type(i) is not int or not 0 < i < 2**63 for i in values):
        raise ValueError("Ungültige Geräte- oder Attributauswahl.")
    return sorted(set(values))


def _validate(payload):
    if set(payload) - {"attribute_ids"} != _FIELDS or type(payload["enabled"]) is not bool:
        raise ValueError("Unvollständige oder ungültige MQTT-Einstellungen.")
    config = dict(payload)
    config["host"] = _host(payload["host"])
    if type(config["port"]) is not int or not 1 <= config["port"] <= 65535:
        raise ValueError("Der Port muss zwischen 1 und 65535 liegen.")
    publisher = config["publisher_id"]
    if not isinstance(publisher, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", publisher):
        raise ValueError("Ungültige Publisher-ID. Erlaubt sind 1 bis 32 Buchstaben, Ziffern, - und _.")
    for field in ("node_ids", "control_node_ids"):
        config[field] = _ids(config[field])
    # No entry means all supported attributes. An explicit list is a grant
    # for exactly these IDs, even if an adapter adds more channels later.
    requested = payload.get("attribute_ids", {})
    if not isinstance(requested, dict) or set(requested) - {str(i) for i in config["node_ids"]}:
        raise ValueError("Attribute dürfen nur für freigegebene Geräte gewählt werden.")
    config["attribute_ids"] = {key: _ids(ids) for key, ids in requested.items()}
    if any(not ids for ids in config["attribute_ids"].values()):
        raise ValueError("Wähle mindestens ein Attribut je freigegebenem Gerät aus.")
    if not set(config["control_node_ids"]).issubset(config["node_ids"]):
        raise ValueError("Nur freigegebene Geräte dürfen gesteuert werden.")
    if config["enabled"] and (not config["host"] or not config["node_ids"]):
        raise ValueError("Zum Aktivieren die homee-Adresse und mindestens ein Gerät angeben.")
    return config


def _json(data):
    # Keep the drive before ancillary sensors and state_topic before components.
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


@dataclass
class _Publication:
    config: bytes
    routes: set[str]
    sent_at: str
    online: bool
    state: bytes | None = None
    state_sent_at: str | None = None


@dataclass
class _Resend:
    done: asyncio.Future
    published: bool = False


class MQTTBridge:
    def __init__(self, runtime, client_factory=_client):
        self.runtime = runtime
        self.db = runtime.database
        self.client_factory = client_factory
        self.task = None
        self.lock = asyncio.Lock()
        self.connected = False
        self.status = "Deaktiviert"
        self.error = None
        self._fresh = {}  # Only samples received from the current adapter, never stale SQLite rows.
        self._wake = asyncio.Event()
        self._pending = set()
        self._sent = {}
        self._resends = {}
        self._followups = {}
        self._routes = {}
        self._denied = set()
        self._awaiting_sample = set()
        self._confirmations = set()
        self._config = None
        self._owners = {}
        self._controls = set()

    def _load(self):
        if self._config is not None:
            return
        stored = self.db.setting(_SETTING, {}) or {}
        if stored:
            config = _validate(stored["configuration"])
            owners = {int(k): v for k, v in stored["owners"].items()}
            if set(owners) != set(config["node_ids"]) or any(
                not isinstance(pair, list) or len(pair) != 2 or
                not all(isinstance(part, str) and part for part in pair)
                for pair in owners.values()
            ):
                raise ValueError("Gerätezuordnung fehlt")
            self._apply(config, owners)
            return
        server_id = self.db.setting("server_id", "") or secrets.token_hex(16)
        self._apply({"enabled": False, "host": "", "port": 1883,
                     "publisher_id": hashlib.sha256(server_id.encode()).hexdigest()[:12],
                     "node_ids": [], "control_node_ids": []}, {})

    def _apply(self, config, owners):
        config.setdefault("attribute_ids", {})
        self._config = config
        self._owners = owners
        # Remove obsolete voltage IDs from mixed selections in the portal.
        # A voltage-only grant must never turn into "all attributes".
        for key, ids in config["attribute_ids"].items():
            node = self._shared_node(int(key))
            if node:
                attrs = [a for a in node["attributes"] if isinstance(a, dict) and "id" in a and "type" in a]
                remaining = set(ids) - cover_battery_ids(attrs, node["integration_module"])
                if remaining:
                    config["attribute_ids"][key] = sorted(remaining)
        self._attributes = {int(key): set(ids) for key, ids in config["attribute_ids"].items()}
        self._controls = set(config["control_node_ids"])

    def start(self):
        try:
            self._load()
        except (KeyError, ValueError, TypeError, AttributeError):
            log.exception("Ungültige MQTT-Einstellungen. Export bleibt aus.")
            self._apply({"enabled": False, "host": "", "port": 1883, "publisher_id": secrets.token_hex(6),
                         "node_ids": [], "control_node_ids": []}, {})
            self.error = "Gespeicherte MQTT-Einstellungen sind ungültig. Bitte neu speichern."
        if self._config["enabled"] and self.task is None:
            self.status = "Verbindung wird aufgebaut"
            self.task = asyncio.create_task(self._run(), name="homee-mqtt")

    async def stop(self):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.task = None
        self._reset_session()
        self.status = "Deaktiviert"

    def _reset_session(self):
        self.connected = False
        for request in self._resends.values():
            if not request.done.done():
                request.done.set_result("Die MQTT-Verbindung wurde unterbrochen. Bitte erneut versuchen.")
        self._resends.clear()
        for handle in self._followups.values():
            handle.cancel()
        self._followups.clear()
        self._routes.clear()
        self._denied.clear()
        self._sent.clear()
        self._pending.clear()
        self._awaiting_sample.clear()
        self._confirmations.clear()
        self._wake.clear()

    @staticmethod
    def _owner(node, instance):
        # Check both the module currently registered in SHB and the origin of
        # the snapshot. Never re-export a homee import, including MQTT nodes.
        if (not node or not instance or not instance["enabled"] or not node.get("dashboard_enabled", True)
                or node.get("integration_source") != "server"
                or instance["id"] != node.get("integration_id")
                or instance["module_id"] != node.get("integration_module")
                or instance["module_id"].casefold() == "homee" or node.get("protocol") == 29):
            return None
        return [instance["id"], instance["module_id"]]

    def _has_sample(self, node):
        source = node["integration_id"]
        return self._fresh.get(node["id"]) == source and source in self.runtime.adapters

    def _online(self, node):
        if not self._has_sample(node) or node.get("state") != 1:
            return False
        if node["integration_module"] == "philips_hue":
            return not any(a.get("type") == 222 and a.get("name") == "Verbindung"
                           and a.get("current_value") != 1 for a in node["attributes"])
        return True

    def _catalog(self):
        instances = {item["id"]: item for item in self.db.integrations()}
        for node in self.db.nodes():
            instance = instances.get(node.get("integration_id"))
            owner = self._owner(node, instance)
            if not owner:
                continue
            try:
                device = build_device(node, self._config["publisher_id"])
                if device:
                    labels = [str(c["name"]) for c in device.config["components"].values()]
                    attributes = [
                        {"id": a["id"], "name": str(a.get("name") or f"Attribut {a['id']}"),
                         "unit": str(a.get("unit") or "") if a.get("unit") not in ("text", "choice") else "",
                         "controllable": device.source_controls[a["id"]], "drive": a["id"] in device.drive_ids,
                         **({"light_role": device.light_roles[a["id"]]} if a["id"] in device.light_roles else {})}
                        for a in node["attributes"] if isinstance(a, dict) and a.get("id") in device.source_controls
                    ]
                    yield owner, {
                        "id": node["id"], "name": device.config["device"]["name"],
                        "integration_name": instance["name"], "module_id": instance["module_id"],
                        "online": self._online(node), "sample_received": self._has_sample(node), "components": labels,
                        "controllable": bool(device.command_topics), "attributes": attributes,
                    }
            except (TypeError, ValueError, KeyError, AttributeError, ArithmeticError):
                log.warning("MQTT überspringt ungültiges Gerät %s", node.get("id"), exc_info=True)

    def _publication_status(self, key, row):
        published = key in self._sent
        online = bool(row and row["online"])
        if not row:
            message = "Gerät in SHB derzeit nicht verfügbar"
        elif not self._config["enabled"]:
            message = "MQTT Discovery deaktiviert"
        elif not self.connected:
            message = "Warte auf den MQTT-Broker"
        elif not row["sample_received"]:
            message = "Warte auf die erste Meldung der Integration"
        elif key in self._denied:
            message = "Broker hat die Steuerung abgelehnt"
        elif not published:
            chosen = self._attributes.get(key)
            if chosen and chosen.isdisjoint(a["id"] for a in row["attributes"]):
                message = "Bitte die Attributauswahl prüfen"
            else:
                message = "Discovery ausstehend"
        elif not online:
            message = "Hue meldet nicht erreichbar" if row["module_id"] == "philips_hue" else "Gerät offline"
        else:
            message = "Erreichbar"
        return {"published": published, "online": online,
                "message": ("Discovery gesendet · " if published else "") + message}

    def snapshot(self):
        self._load()
        rows = [row for owner, row in self._catalog() if self._owners.get(row["id"], owner) == owner]
        rows.sort(key=lambda d: (d["integration_name"].casefold(), d["name"].casefold(), d["id"]))
        error = self.error
        if self._denied and not error:
            error = f"Gerät {min(self._denied)}: homee hat die Steuerung abgelehnt. Nur Anzeige verfügbar."
        by_id = {row["id"]: row for row in rows}
        publication = {str(k): self._publication_status(k, by_id.get(k)) for k in self._owners}
        return {"configuration": self._config, "connected": self.connected, "status": self.status,
                "error": error, "published_count": len(self._sent), "publication": publication, "devices": rows}

    def _only_additions(self, config, owners):
        # All existing grants must be identical. Revocations and changed
        # permissions still close the old session and its command workers.
        if not self.connected or not self._owners.keys() < owners.keys():
            return False
        if any(config[k] != self._config[k] for k in ("enabled", "host", "port", "publisher_id")):
            return False
        if set(config["control_node_ids"]).intersection(self._owners) != self._controls:
            return False
        return all(config["attribute_ids"].get(str(k)) == self._config["attribute_ids"].get(str(k))
                   for k in self._owners)

    async def configure(self, payload):
        config = _validate(payload)
        async with self.lock:
            self._load()
            catalog = {row["id"]: (owner, row) for owner, row in self._catalog()}
            owners = {}
            for key in config["node_ids"]:
                owner, device = catalog.get(key, (None, None))
                prior = self._owners.get(key)
                if (not owner and not prior) or (owner and prior and owner != prior):
                    raise ValueError(f"Gerät {key} steht für MQTT nicht zur Verfügung.")
                # Older clients send only device IDs. Such a save must not
                # silently widen an existing attribute grant.
                prior_ids = self._attributes.get(key, set())
                if "attribute_ids" not in payload and prior_ids:
                    config["attribute_ids"][str(key)] = sorted(prior_ids)
                chosen = config["attribute_ids"].get(str(key))
                if chosen is not None:
                    available = {a["id"] for a in device["attributes"]} if device else set()
                    if set(chosen) - available - prior_ids:
                        raise ValueError(f"Die Attributauswahl für Gerät {key} ist nicht mehr aktuell.")
                if key in config["control_node_ids"] and not (
                    (device and device["controllable"]) or (key in self._controls and prior)
                ):
                    raise ValueError(f"Gerät {key} unterstützt keine MQTT-Steuerung.")
                owners[key] = owner or prior
            # A selection belongs to the actual adapter, not just a reusable numeric ID.
            self.db.set_setting(_SETTING, {"configuration": config, "owners": owners})
            if self._only_additions(config, owners):
                added = owners.keys() - self._owners.keys()
                self._apply(config, owners)
                for key in added:
                    self.changed(key)
                return self.snapshot()
            await self.stop()
            self.error = None
            self._apply(config, owners)
            self.start()
            return self.snapshot()

    def changed(self, node_id):
        if self.connected and node_id in self._owners:
            self._pending.add(node_id)
            self._wake.set()

    def observed(self, node_id, integration_id):
        self._fresh[node_id] = integration_id
        if node_id in self._awaiting_sample:
            self._awaiting_sample.discard(node_id)
            self._confirmations.add(node_id)
        self.changed(node_id)

    def removed(self, node_id, integration_id):
        if self._fresh.get(node_id) == integration_id:
            del self._fresh[node_id]
            self.changed(node_id)

    def adapter_stopped(self, integration_id):
        for key, source in list(self._fresh.items()):
            if source == integration_id:
                self.removed(key, source)

    def _shared_node(self, key):
        if key not in self._owners:
            return None
        node = self.db.node(key)
        if not node:
            return None
        instance = self.db.integration(node.get("integration_id"))
        if self._owner(node, instance) != self._owners[key]:
            return None
        return node

    def _publication_device(self, key):
        # A fresh inventory from a running adapter describes the capabilities
        # of offline endpoints, too. Never advertise cached-only SQLite rows.
        node = self._shared_node(key)
        if not node or not self._has_sample(node):
            return None, False
        online = self._online(node)
        device = build_device(node, self._config["publisher_id"],
                              attribute_ids=self._attributes.get(key),
                              allow_control=key in self._controls and key not in self._denied)
        if device and (not online or node.get("state_estimated")):
            # Some adapters optimistically update the dashboard before a
            # poll/event confirms the command. Do not replay that estimate.
            device.state.clear()
        return device, online

    def _current(self, key):
        device, online = self._publication_device(key)
        return device if online else None

    def discovery(self, key):
        """Report bytes handed to the client during this session or a labelled saved preview."""
        self._load()
        node = self._shared_node(key)
        if not node:
            raise ValueError("Das Gerät ist nicht verfügbar oder nicht für MQTT freigegeben.")
        controlled = key in self._controls
        device = build_device(node, self._config["publisher_id"],
                              attribute_ids=self._attributes.get(key), allow_control=controlled and key not in self._denied)
        if not device:
            raise ValueError("Die gespeicherte Auswahl enthält derzeit keine übertragbaren Attribute.")
        sent = self._sent.get(key)
        subscribed = sorted(topic for topic, owner in self._routes.items() if owner == key)
        online = self._online(node)
        enabled = self._config["enabled"]
        allowed = enabled and self.connected and self._has_sample(node)
        if not enabled:
            message = "MQTT Discovery ist deaktiviert."
        elif not self.connected:
            message = "Der Server ist nicht mit dem MQTT-Broker verbunden."
        elif not self._has_sample(node):
            message = "Die Integration hat noch keine aktuellen Daten geliefert."
        elif not online:
            message = ("Discovery gesendet. " if sent else "") + "Das Gerät ist offline. SHB wartet mit Werten und Steuerung auf die Verbindung."
        elif key in self._denied:
            message = "Der Broker hat die Steuerung abgelehnt. Erneutes Senden versucht das Abonnement noch einmal."
        elif not sent:
            message = "In dieser Verbindung wurde noch keine Discovery für das Gerät gesendet."
        elif controlled and not subscribed:
            message = "Für die ausgewählten Attribute ist kein Steuerbefehl verfügbar."
        elif not controlled and device.light_roles:
            message = "Licht · Nur Anzeige. SHB abonniert das Topic mit /readonly nie. Zum Schalten „Anzeigen und steuern“ auswählen und speichern."
        elif not controlled:
            message = "Nur Anzeige. Zum Steuern „Anzeigen und steuern“ auswählen und speichern."
        else:
            message = "SHB hat die Discovery gesendet. Die Profilzuordnung lässt sich nur in homee prüfen."
        return {
            "node_id": key, "source": "published" if sent else "preview",
            "config_topic": device.config_topic, "state_topic": device.state_topic,
            "config_json": (sent.config if sent else _json(device.config)).decode(),
            "state_json": sent.state.decode() if sent and sent.state else None,
            "sent_at": sent.sent_at if sent else None, "state_sent_at": sent.state_sent_at if sent else None,
            "subscribed_topics": subscribed, "control_requested": controlled, "control_denied": key in self._denied,
            "can_republish": allowed and key not in self._resends, "message": message,
            "qos": 0, "config_retain": True, "state_retain": False,
        }

    async def republish(self, key):
        """Ask the single publisher to send a fresh config and any confirmed state."""
        if key in self._resends:
            raise ValueError("Die Discovery wird für dieses Gerät bereits gesendet.")
        info = self.discovery(key)
        if not info["can_republish"]:
            raise ValueError(info["message"])
        request = _Resend(asyncio.get_running_loop().create_future())
        self._resends[key] = request
        # A previous failed subscription only disables writes for that session.
        # Retry the original grant through the same subscribe-before-publish path.
        self._denied.discard(key)
        self.changed(key)
        try:
            error = await asyncio.wait_for(request.done, timeout=7)
            if error:
                raise ValueError(error)
        except asyncio.TimeoutError as exc:
            raise ValueError("Zeitüberschreitung beim Senden. Bitte den MQTT-Status prüfen.") from exc
        finally:
            if self._resends.get(key) is request:
                del self._resends[key]
        result = self.discovery(key)
        if result["source"] != "published":
            raise ValueError("Die MQTT-Verbindung hat gewechselt. Bitte den Status aktualisieren.")
        return result

    def _repeat_cover_state(self, key):
        self._followups.pop(key, None)
        if key in self._sent:
            self._confirmations.add(key)
            self.changed(key)

    async def _run(self):
        delay = 1
        while True:
            connected_at = None
            try:
                async with AsyncExitStack() as stack:
                    # aiomqtt opens the socket in an executor. Cancelling an
                    # in-flight __aenter__ can leave that socket connected
                    # without an __aexit__ when settings change during startup.
                    opening = asyncio.create_task(stack.enter_async_context(self.client_factory(self._config)))
                    try:
                        client = await asyncio.shield(opening)
                    except asyncio.CancelledError:
                        await asyncio.gather(opening, return_exceptions=True)
                        raise
                    connected_at = asyncio.get_running_loop().time()
                    self.connected = True
                    self.status = "Verbunden"
                    self.error = None
                    for key in self._owners:
                        self.changed(key)
                    await self._session(client)
                    raise ConnectionError("Verbindung beendet")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                # Disconnect errors during client teardown must not turn a
                # cancelled service back into a reconnecting publisher.
                if asyncio.current_task().cancelling():
                    return
                if connected_at is not None and asyncio.get_running_loop().time() - connected_at > 30:
                    delay = 1
                self.error = str(exc)[:240] or type(exc).__name__
                self.status = "Verbindung wird wiederhergestellt"
                log.warning("homee MQTT: %s. Neuer Versuch in %d s", self.error, delay)
            finally:
                self._reset_session()
            await asyncio.sleep(delay)
            delay = min(60, delay * 2)

    async def _session(self, client):
        tasks = [asyncio.create_task(self._publish_changes(client)),
                 asyncio.create_task(self._receive(client))]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _publish_changes(self, client):
        while True:
            await self._wake.wait()
            self._wake.clear()
            pending, self._pending = self._pending, set()
            first_states = []
            for key in sorted(pending):
                request = self._resends.get(key)
                confirm = key in self._confirmations
                self._confirmations.discard(key)
                try:
                    device, online = self._publication_device(key)
                    config = _json(device.config) if device else None
                    state = _json(device.state) if device and device.state else None
                except (TypeError, ValueError, KeyError, ArithmeticError, AttributeError):
                    log.warning("Ungültige MQTT-Gerätedaten für %s", key, exc_info=True)
                    device = config = state = None
                previous = self._sent.get(key)
                topics = previous.routes if previous else set()
                routes = set(device.command_topics) if device and online else set()
                for topic in sorted(topics - routes):
                    self._routes.pop(topic, None)
                    await client.unsubscribe(topic)
                if not device:
                    self._sent.pop(key, None)
                    self._awaiting_sample.discard(key)
                    if request and not request.done.done():
                        request.done.set_result("Das Gerät ist zurzeit nicht zum Senden verfügbar.")
                    continue
                rejected = False
                for topic in sorted(routes - topics):
                    codes = await client.subscribe(topic, qos=0)
                    if any(getattr(code, "value", code) >= 128 for code in codes):
                        self._denied.add(key)
                        for subscribed in [t for t, owner in self._routes.items() if owner == key]:
                            del self._routes[subscribed]
                            await client.unsubscribe(subscribed)
                        self._sent.pop(key, None)
                        self.changed(key)
                        rejected = True
                        break
                    self._routes[topic] = key
                if rejected:
                    continue
                if (not previous or config != previous.config or (online and not previous.online)
                        or (request and not request.published)):
                    await client.publish(device.config_topic, config, qos=0, retain=True)
                    self._sent[key] = _Publication(config, routes, datetime.now(timezone.utc).isoformat(), online)
                    if request:
                        request.published = True
                    # A stationary cover may not deliver another position for
                    # hours if homee misses the first state during discovery.
                    if old_timer := self._followups.pop(key, None):
                        old_timer.cancel()
                    if online and device.drive_ids and "state_topic" in device.config:
                        self._followups[key] = asyncio.get_running_loop().call_later(2, self._repeat_cover_state, key)
                    # Allow homee to subscribe after discovery before the first
                    # non-retained state. One delay per batch, not per device.
                    first_states.append(key)
                    continue
                previous.online = online
                previous.routes = routes
                if state and (state != previous.state or confirm):
                    await client.publish(device.state_topic, state, qos=0, retain=False)
                    previous.state = state
                    previous.state_sent_at = datetime.now(timezone.utc).isoformat()
                if request and not request.done.done():
                    request.done.set_result(None)
            if first_states:
                await asyncio.sleep(0.3)
                for key in first_states:
                    self.changed(key)

    async def _receive(self, client):
        # Ordering is per device. A slow adapter must not block other devices
        # or recognition of a disconnected broker. Never replay a backlog.
        queues, workers = {}, []
        loop = asyncio.get_running_loop()
        try:
            async for message in client.messages:
                topic = str(message.topic)
                key = self._routes.get(topic)
                if (message.retain or key not in self._controls or not message.payload
                        or len(message.payload) > 1024):
                    continue
                if key not in queues:
                    queues[key] = asyncio.Queue(maxsize=8)
                    workers.append(asyncio.create_task(self._commands(key, queues[key])))
                queue = queues[key]
                if queue.full():
                    queue.get_nowait()
                queue.put_nowait((loop.time(), topic, bytes(message.payload)))
        finally:
            for worker in workers:
                worker.cancel()
            await asyncio.gather(*workers, return_exceptions=True)

    async def _commands(self, key, queue):
        while True:
            received, topic, payload = await queue.get()
            if self._routes.get(topic) != key or asyncio.get_running_loop().time() - received > 5:
                continue
            try:
                device = self._current(key)
                if not device or topic not in device.command_topics:
                    continue
                writes = device.commands(topic, payload)
            except (ValueError, KeyError, TypeError, ArithmeticError, AttributeError, RecursionError):
                log.warning("Ungültiger MQTT-Befehl für Gerät %s", key)
                continue
            try:
                audit = dict(source="mqtt", source_detail="homee MQTT",
                             client_id=self._config["publisher_id"], metadata={"topic": topic})
                if (self._owners[key][1] == "philips_hue" and writes
                        and all(attr_id in device.light_roles for attr_id, _ in writes)):
                    self._awaiting_sample.add(key)
                    if await asyncio.wait_for(self.runtime.try_set_light_values(key, writes, **audit), timeout=20):
                        continue
                for attr_id, value in writes:
                    # Revalidate after an awaited multi-field write. The adapter
                    # can have disappeared or changed capabilities in between.
                    current = self._current(key)
                    if not current or current.config != device.config:
                        break
                    self._awaiting_sample.add(key)
                    await asyncio.wait_for(self.runtime.set_value(key, attr_id, value, **audit), timeout=20)
                # No optimistic echo. Only a source publication triggers state.
            except Exception as exc:
                self.error = f"Gerät {key}: Schaltbefehl fehlgeschlagen ({type(exc).__name__})"
                log.warning("MQTT: %s", self.error, exc_info=True)
