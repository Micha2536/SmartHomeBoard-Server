"""Integration with the SHB runtime, without connecting to any household device."""
import asyncio
import json
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from server.database import Database
from server.modules import ModuleContext
from server.runtime import Runtime


CONFIG = {"enabled": True, "host": "homee.local", "port": 1883,
          "publisher_id": "test", "node_ids": [10], "control_node_ids": [10]}
COMMAND = "shb/test/10/a101/set"


def relay(key=10, value=0, **extra):
    return {"id": key, "name": f"Licht {key}", "state": 1, "protocol": 20,
            "attributes": [{"id": key * 10 + 1, "type": 1, "name": "Kanal",
                            "editable": True, "current_value": value, "target_value": 1}], **extra}


async def until(check):
    async def wait():
        while not check():
            await asyncio.sleep(.01)
    await asyncio.wait_for(wait(), 3)


class Client:
    def __init__(self):
        self.frames = []
        self.topics = set()
        self.queue = asyncio.Queue()
        self.closed = False
        self.deny = set()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        self.closed = True

    async def publish(self, topic, payload, qos, retain):
        self.frames.append((topic, json.loads(payload), qos, retain))

    async def subscribe(self, topic, qos):
        if topic in self.deny:
            return [128]
        self.topics.add(topic)
        return [qos]

    async def unsubscribe(self, topic):
        self.topics.remove(topic)

    @property
    def messages(self):
        return self

    def __aiter__(self):
        return self

    async def __anext__(self):
        return await self.queue.get()

    def send(self, payload=b"ON", topic=COMMAND, retain=False):
        self.queue.put_nowait(SimpleNamespace(topic=topic, payload=payload, retain=retain))


class BridgeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Database(folder.name)
        self.addCleanup(self.db._connection.close)
        self.runtime = Runtime(self.db, None)
        self.bridge = self.runtime.mqtt
        self.addAsyncCleanup(self.bridge.stop)
        self.client = Client()
        self.bridge.client_factory = lambda _: self.client
        self.adapter = AsyncMock()
        self.runtime.adapters["s"] = self.adapter
        self.db.save_integration({"id": "s", "module_id": "shelly", "name": "Shelly"})
        await self.runtime.publish_node("s", relay())

    async def connect(self, **changes):
        await self.bridge.configure(dict(CONFIG, **changes))
        await until(lambda: any(t.endswith("/state") for t, *_ in self.client.frames))

    async def test_source_checks_and_strict_settings(self):
        self.db.save_integration({"id": "h", "module_id": "homee", "name": "homee"})
        await self.runtime.publish_node("h", relay(11))
        await self.runtime.publish_node("s", relay(12, protocol=29))
        await self.runtime.publish_node("s", relay(13))
        await self.runtime.set_device_dashboard_enabled(13, False)
        await self.runtime.publish_node("s", relay(14, attributes=[
            {"type": 5, "id": 141, "name": "Temperatur", "unit": "°C", "current_value": 21}]))
        status = self.bridge.snapshot()
        self.assertFalse(status["configuration"]["enabled"])
        self.assertEqual([(10, True), (14, False)], [(d["id"], d["controllable"]) for d in status["devices"]])
        for bad in ({"node_ids": [10, 11]}, {"node_ids": [10, 12]}, {"node_ids": [10, 13]},
                    {"control_node_ids": [12]}, {"node_ids": [14], "control_node_ids": [14]},
                    {"host": "http://homee"}, {"host": "host:1883"}, {"host": ""},
                    {"publisher_id": "bad/#"}, {"port": 0}, {"enabled": 1}, {"node_ids": [True]}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                await self.bridge.configure(dict(CONFIG, **bad))
        self.assertIsNone(self.bridge.task)
        self.assertIsNone(self.db.setting("homee_mqtt"))

    async def test_reconfigure_while_connecting_closes_old_socket_before_publishing(self):
        started = asyncio.Event()
        ready = asyncio.Event()

        class OpeningClient(Client):
            async def __aenter__(self):
                started.set()
                await ready.wait()
                return self

        previous = self.client = OpeningClient()
        await self.bridge.configure(CONFIG)
        await asyncio.wait_for(started.wait(), timeout=1)
        self.client = Client()
        change = asyncio.create_task(self.bridge.configure(dict(CONFIG, control_node_ids=[])))
        await asyncio.sleep(0)
        ready.set()
        await asyncio.wait_for(change, timeout=1)
        await until(lambda: self.client.frames)
        self.assertTrue(previous.closed)
        self.assertEqual([], previous.frames)
        self.assertFalse(self.client.topics)

    async def test_audited_route_no_echo_until_feedback_and_unchanged_suppression(self):
        await self.connect()
        config, state = self.client.frames
        self.assertEqual(("homeassistant/device/shb_test_10/config", 0, True), (config[0], *config[2:]))
        self.assertEqual(COMMAND, config[1]["components"]["a101"]["command_topic"])
        self.assertEqual(("shb/test/10/state", {"a101": "OFF"}, 0, False), state)
        self.assertEqual({COMMAND}, self.client.topics)
        self.client.send(retain=True)
        self.client.send(topic="shb/test/10/a102/set")
        self.client.send(payload=b"2")
        self.client.send()
        await until(lambda: self.adapter.set_value.await_count)
        self.adapter.set_value.assert_awaited_once_with(10, 101, 1)
        self.assertEqual("mqtt", self.db.command_audit()[0]["source"])
        self.assertEqual(2, len(self.client.frames))
        await self.runtime.publish_node("s", relay(value=1, state_estimated=True))
        await asyncio.sleep(.03)
        self.assertEqual(2, len(self.client.frames))
        await self.runtime.publish_node("s", relay(value=1))
        await until(lambda: len(self.client.frames) == 3)
        self.assertEqual({"a101": "ON"}, self.client.frames[-1][1])
        await self.runtime.publish_node("s", relay(value=1))
        await asyncio.sleep(.04)
        self.assertEqual(3, len(self.client.frames))
        self.client.send()
        await until(lambda: self.adapter.set_value.await_count == 2)
        await self.runtime.publish_node("s", relay(value=1))
        await until(lambda: len(self.client.frames) == 4)

    async def test_enocean_transmitter_can_drive_without_publishing_a_guessed_position(self):
        self.db.save_integration({"id": "tx", "module_id": "enocean", "name": "EnOcean"})
        tx = self.runtime.adapters["tx"] = AsyncMock()
        await self.runtime.publish_node("tx", {
            "id": 13, "name": "Rollo", "state": 1, "state_estimated": True, "command_only": True,
            "attributes": [{"id": 131, "type": 135, "name": "Richtung", "editable": True,
                            "minimum": 0, "maximum": 2, "current_value": 2}],
        })
        await self.bridge.configure(dict(CONFIG, node_ids=[13], control_node_ids=[13]))
        await until(lambda: self.client.frames)
        config = self.client.frames[0][1]
        self.assertNotIn("state_topic", config)
        topic = config["components"]["antrieb"]["command_topic"]
        self.client.send(b"STOP", topic)
        await until(lambda: tx.set_value.await_count)
        tx.set_value.assert_awaited_once_with(13, 131, 2)
        await asyncio.sleep(.35)
        self.assertEqual(1, len(self.client.frames))

    async def test_renaming_keeps_identity_revoking_control_and_stopping(self):
        await self.connect()
        original = self.client.frames[0]
        await self.runtime.rename_node(10, "Leseleuchte")
        await until(lambda: len(self.client.frames) >= 4)
        updated = self.client.frames[2]
        self.assertEqual(original[0], updated[0])
        self.assertEqual("Leseleuchte", updated[1]["device"]["name"])
        previous, self.client = self.client, Client()
        await self.connect(control_node_ids=[])
        self.assertTrue(previous.closed)
        self.assertFalse(self.client.topics)
        self.assertNotIn("command_topic", self.client.frames[0][1]["components"]["a101"])
        self.client.send()
        await asyncio.sleep(.03)
        self.adapter.set_value.assert_not_awaited()
        await self.bridge.configure(dict(CONFIG, enabled=False, node_ids=[], control_node_ids=[]))
        self.assertTrue(self.client.closed)
        self.assertIsNone(self.bridge.task)
        self.assertEqual(0, self.bridge.snapshot()["published_count"])

    async def test_no_cached_publication_after_restart_or_source_loss(self):
        await self.connect()
        await self.bridge.stop()
        runtime = Runtime(self.db, None)
        runtime.adapters["s"] = self.adapter
        bridge = runtime.mqtt
        self.addAsyncCleanup(bridge.stop)
        client = Client()
        bridge.client_factory = lambda _: client
        bridge.start()
        await until(lambda: bridge.connected)
        self.assertEqual(dict(CONFIG, attribute_ids={}), bridge.snapshot()["configuration"])
        self.assertFalse(client.frames)
        await runtime.publish_node("s", relay())
        await until(lambda: COMMAND in client.topics)
        context = ModuleContext(runtime, "s", "Shelly")
        await context.set_status("Nicht erreichbar", "Timeout")
        await until(lambda: not client.topics)
        client.send()
        self.assertFalse(bridge.snapshot()["devices"][0]["online"])
        await runtime.publish_node("s", relay())
        await until(lambda: COMMAND in client.topics)
        await context.remove_node(10)
        await until(lambda: not client.topics)
        self.adapter.set_value.assert_not_awaited()
        # A different adapter with the same numeric ID must not take over.
        self.db.save_integration({"id": "s2", "module_id": "shelly", "name": "Andere Bridge"})
        runtime.adapters["s2"] = AsyncMock()
        await runtime.publish_node("s2", relay())
        with self.assertRaises(ValueError):
            await bridge.configure(CONFIG)
        self.assertFalse(bridge.snapshot()["devices"])

    async def test_slow_device_does_not_block_second_device(self):
        await self.runtime.publish_node("s", relay(20))
        await self.connect(node_ids=[10, 20], control_node_ids=[10, 20])
        blocked = asyncio.Event()
        async def handler(key, attr, value):
            if key == 10:
                await blocked.wait()
        self.adapter.set_value.side_effect = handler
        self.client.send()
        self.client.send(topic="shb/test/20/a201/set")
        await until(lambda: self.adapter.set_value.await_count == 2)
        self.assertEqual({10, 20}, {call.args[0] for call in self.adapter.set_value.await_args_list})
        blocked.set()

    async def test_adding_offline_hue_light_publishes_only_its_discovery_then_recovers(self):
        self.db.save_integration({"id": "lights", "module_id": "philips_hue", "name": "Hue"})
        lamps = self.runtime.adapters["lights"] = AsyncMock()

        async def lamp(key, reachable):
            await self.runtime.publish_node("lights", {
                "id": key, "name": "Lampe" if key != 33 else "Stripe", "state": 1,
                "attributes": [
                    {"id": key * 10 + 1, "type": 1, "name": "An/Aus", "current_value": 1, "editable": True},
                    {"id": key * 10 + 2, "type": 2, "name": "Helligkeit", "unit": "%",
                     "current_value": 100, "editable": True},
                    {"id": key * 10 + 3, "type": 222, "name": "Verbindung", "unit": "text",
                     "current_value": int(reachable)},
                ]})

        await lamp(11, True)
        await lamp(22, True)
        await lamp(33, False)
        await self.connect(node_ids=[11, 22], control_node_ids=[11, 22])
        await until(lambda: len(self.client.frames) == 4)
        current_task = self.bridge.task
        self.client.frames.clear()
        await self.bridge.configure(dict(CONFIG, node_ids=[11, 22, 33], control_node_ids=[11, 22, 33]))
        await until(lambda: self.bridge.snapshot()["published_count"] == 3)
        self.assertIs(current_task, self.bridge.task)
        self.assertFalse(self.client.closed)
        self.assertEqual(len(self.client.frames), 1)
        topic, config, qos, retained = self.client.frames[0]
        self.assertEqual(("homeassistant/device/shb_test_33/config", 0, True), (topic, qos, retained))
        item = config["components"]["licht"]
        self.assertEqual("light", item["platform"])
        self.assertNotIn(item["command_topic"], self.client.topics)
        status = self.bridge.snapshot()["publication"]
        self.assertEqual(sum(row["online"] for row in status.values()), 2)
        self.assertIn("Hue meldet nicht erreichbar", status["33"]["message"])
        self.assertIsNone(self.bridge.discovery(33)["state_json"])
        self.client.send(b'{"state":"OFF"}', item["command_topic"])
        self.assertIsNone((await self.bridge.republish(33))["state_json"])
        self.assertEqual(len(self.client.frames), 2)
        lamps.set_value.assert_not_awaited()

        await lamp(33, True)
        await until(lambda: self.client.frames[-1][0].endswith("/state"))
        self.assertEqual(self.client.frames[-1][1]["state"], "ON")
        self.assertIn(item["command_topic"], self.client.topics)
        self.assertTrue(self.bridge.snapshot()["publication"]["33"]["online"])
        self.client.send(b'{"state":"OFF"}', item["command_topic"])
        await until(lambda: lamps.set_value.await_count == 1)
        lamps.set_value.assert_awaited_once_with(33, 331, 0)
        await lamp(33, False)
        await until(lambda: item["command_topic"] not in self.client.topics)
        self.assertEqual(3, self.bridge.snapshot()["published_count"])
        await lamp(33, True)
        await until(lambda: sum(t.endswith("/state") for t, *_ in self.client.frames) == 2)
        self.assertTrue(all("_33/config" in t or "/33/state" in t for t, *_ in self.client.frames))

    async def test_hue_strip_keeps_light_profile_if_broker_refuses_control(self):
        self.db.save_integration({"id": "lights", "module_id": "philips_hue", "name": "Hue"})
        lamps = self.runtime.adapters["lights"] = AsyncMock()
        await self.runtime.publish_node("lights", {
            "id": 33, "name": "Stripe", "state": 1, "attributes": [
                {"id": 331, "type": 1, "name": "An/Aus", "current_value": 1, "editable": True},
                {"id": 332, "type": 2, "name": "Helligkeit", "unit": "%", "current_value": 50, "editable": True},
                {"id": 333, "type": 42, "name": "Farbtemperatur", "unit": "K", "current_value": 2188,
                 "minimum": 2000, "maximum": 6536, "editable": True},
                {"id": 334, "type": 23, "name": "Farbe", "current_value": 0xff0000, "editable": True},
            ]})
        await self.connect(node_ids=[33], control_node_ids=[])
        row = next(item for item in self.bridge.snapshot()["devices"] if item["id"] == 33)
        self.assertEqual(["state", "brightness", "color_temp", "rgb"],
                         [a["light_role"] for a in row["attributes"]])
        read = self.bridge.discovery(33)
        self.assertEqual(["licht"], list(json.loads(read["config_json"])["components"]))
        self.assertIn("/readonly", read["config_json"])
        self.assertNotIn("/set", read["config_json"])
        self.assertIn("Nur Anzeige", read["message"])
        self.assertEqual([], read["subscribed_topics"])
        self.assertFalse(read["control_requested"])

        topic = "shb/test/33/a331/set"
        self.client = Client()
        self.client.deny.add(topic)
        await self.connect(node_ids=[33], control_node_ids=[33])
        denied = self.bridge.discovery(33)
        self.assertTrue(denied["control_denied"])
        self.assertTrue(denied["control_requested"])
        self.assertFalse(denied["subscribed_topics"])
        self.assertFalse(self.bridge._current(33).command_topics)
        self.assertEqual(read["config_topic"], denied["config_topic"])
        self.assertEqual(["licht"], list(json.loads(denied["config_json"])["components"]))
        light = json.loads(denied["config_json"])["components"]["licht"]
        self.assertEqual(read["config_json"], denied["config_json"])
        self.assertEqual("shb/test/33/a331/readonly", light["command_topic"])
        self.assertEqual((153, 500), (light["min_mireds"], light["max_mireds"]))
        self.assertEqual({"r": 255, "g": 0, "b": 0}, json.loads(denied["state_json"])["color"])
        self.client.send(b'{"state":"OFF"}', topic)
        await until(lambda: self.client.queue.empty())
        self.client.deny.clear()
        retried = await self.bridge.republish(33)
        self.assertEqual(dict(light, command_topic=topic), json.loads(retried["config_json"])["components"]["licht"])
        self.assertFalse(retried["control_denied"])
        self.assertEqual([topic], retried["subscribed_topics"])
        lamps.set_value.assert_not_awaited()
        self.client.send(b'{"state":"ON"}', light["command_topic"])
        self.client.send(b'{"state":"OFF"}', topic)
        await until(lambda: lamps.set_value.await_count == 1)
        lamps.set_value.assert_awaited_once_with(33, 331, 0)

    async def test_denied_subscription_keeps_sensors_and_other_controls(self):
        self.client.deny.add(COMMAND)
        await self.runtime.publish_node("s", relay(20))
        await self.connect(node_ids=[10, 20], control_node_ids=[10, 20])
        await until(lambda: sum(t.endswith("/state") for t, *_ in self.client.frames) == 2)
        self.assertEqual({"shb/test/20/a201/set"}, self.client.topics)
        self.assertIn("abgelehnt", self.bridge.snapshot()["error"])
        self.assertTrue(self.bridge.connected)
        self.assertEqual(2, self.bridge.snapshot()["published_count"])
        info = self.bridge.discovery(10)
        self.assertTrue(info["control_denied"])
        self.assertNotIn("command_topic", info["config_json"])
        self.assertEqual([], info["subscribed_topics"])
        self.assertTrue((await self.bridge.republish(10))["control_denied"])
        self.client.deny.clear()
        retried = await self.bridge.republish(10)
        self.assertFalse(retried["control_denied"])
        self.assertEqual([COMMAND], retried["subscribed_topics"])
        self.assertIsNone(self.bridge.snapshot()["error"])
        self.assertEqual({COMMAND, "shb/test/20/a201/set"}, self.client.topics)
        self.adapter.set_value.assert_not_awaited()

    async def test_resend_reuses_saved_filter_and_only_sends_requested_device(self):
        await self.runtime.publish_node("s", relay(20))
        await self.connect(node_ids=[10, 20], control_node_ids=[20])
        await until(lambda: len(self.client.frames) == 4)
        original = self.bridge.discovery(10)
        self.assertEqual("published", original["source"])
        self.assertFalse(original["control_requested"])
        self.assertEqual([], original["subscribed_topics"])
        self.assertNotIn("command_topic", original["config_json"])
        self.assertTrue(original["state_sent_at"])
        await self.runtime.publish_node("s", relay(value=1, state_estimated=True))
        info = await self.bridge.republish(10)
        self.assertIsNone(info["state_json"])
        self.assertEqual(5, len(self.client.frames))
        self.assertNotEqual(original["sent_at"], info["sent_at"])
        await self.runtime.publish_node("s", relay(value=1))
        await until(lambda: len(self.client.frames) == 6)
        self.client.frames.clear()
        info = await self.bridge.republish(10)
        self.assertEqual(self.client.frames, [
            (info["config_topic"], json.loads(info["config_json"]), 0, True),
            (info["state_topic"], json.loads(info["state_json"]), 0, False),
        ])
        self.assertEqual("binary_sensor", json.loads(info["config_json"])["components"]["a101"]["platform"])
        self.assertEqual(1, json.loads(info["state_json"])["a101"])
        self.assertEqual({"shb/test/20/a201/set"}, self.client.topics)
        self.adapter.set_value.assert_not_awaited()

    async def test_discovery_preview_offline_and_removed_grant(self):
        await self.bridge.configure(dict(CONFIG, enabled=False))
        info = self.bridge.discovery(10)
        self.assertEqual("preview", info["source"])
        self.assertIsNone(info["sent_at"])
        self.assertIsNone(info["state_json"])
        self.assertFalse(info["can_republish"])
        with self.assertRaises(ValueError):
            await self.bridge.republish(10)
        self.assertFalse(self.client.frames)
        await self.connect()
        self.bridge.adapter_stopped("s")
        with self.assertRaises(ValueError):
            await self.bridge.republish(10)
        await until(lambda: not self.client.topics)
        self.assertEqual("preview", self.bridge.discovery(10)["source"])
        await self.bridge.configure(dict(CONFIG, enabled=False, node_ids=[], control_node_ids=[]))
        with self.assertRaises(ValueError):
            self.bridge.discovery(10)
        with self.assertRaises(ValueError):
            await self.bridge.republish(10)

    async def test_pending_resend_does_not_cross_a_reconnect(self):
        await self.connect()
        resend = asyncio.create_task(self.bridge.republish(10))
        await until(lambda: len(self.client.frames) == 3)
        with self.assertRaisesRegex(ValueError, "bereits"):
            await self.bridge.republish(10)
        await self.bridge.stop()
        with self.assertRaisesRegex(ValueError, "unterbrochen"):
            await resend
        self.assertEqual("preview", self.bridge.discovery(10)["source"])
        self.assertFalse(self.bridge.discovery(10)["can_republish"])
