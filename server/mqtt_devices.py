"""Translate a single server node to homee's HA device discovery dialect.

Only explicit command topics created while mapping the snapshot can result in
writes. Never derive an attribute ID from a received topic or from JSON.
"""
from __future__ import annotations

import json
import re
from typing import Callable, Optional

Writes = list[tuple[int, float]]


def _number(value):
    if isinstance(value, bool):
        return int(value)
    if type(value) in (float, int) and -1e308 < value < 1e308:
        return value
    return None


def _editable(attr):
    return attr.get("editable") in (True, 1)


def _key(attr):
    return f"a{attr['id']}"


def _current(attr):
    if attr.get("value_unconfirmed"):
        return None
    return _number(attr.get("current_value"))


def _write(attr, value):
    low = _number(attr.get("minimum"))
    high = _number(attr.get("maximum"))
    if not _editable(attr) or (low is not None and value < low) or (high is not None and value > high):
        raise ValueError("Unzulässiger MQTT-Zielwert")
    return attr["id"], value


def _choice(message, values):
    if message not in values:
        raise ValueError("Ungültiger MQTT-Befehl")
    return values[message]


def _integer(value, low=0, high=255):
    if type(value) is not int or not low <= value <= high:
        raise ValueError("Ungültiger MQTT-Zahlenwert")
    return value


class Device:
    def __init__(self, node: dict, publisher_id: str):
        node_id = node["id"]
        self.identifier = f"shb_{publisher_id}_{node_id}"
        self.config_topic = f"homeassistant/device/{self.identifier}/config"
        self.base = f"shb/{publisher_id}/{node_id}"
        self.state_topic = self.base + "/state"
        self.state = {}
        self.config = {
            "device": {"identifiers": [self.identifier], "name": node.get("name") or f"SHB {node_id}",
                       "manufacturer": "SmartHomeBoard", "model": node.get("integration_module") or "SHB"},
            "origin": {"name": "SmartHomeBoard"},
            "state_topic": self.state_topic,
            "components": {},
        }
        self._routes: dict[str, Callable[[str], Writes]] = {}
        # A light or cover represents multiple source attributes on one topic.
        # Keep these IDs separate from the public discovery payload.
        self.source_controls: dict[int, bool] = {}
        self.drive_ids: set[int] = set()
        self.light_roles: dict[int, str] = {}

    @property
    def command_topics(self) -> tuple[str, ...]:
        return tuple(self._routes)

    def commands(self, topic: str, payload: bytes) -> Writes:
        if topic not in self._routes or not isinstance(payload, bytes) or not 0 < len(payload) <= 1024:
            raise ValueError("Unbekanntes MQTT-Thema oder ungültiger Befehl")
        return self._routes[topic](payload.decode("utf-8").strip())

    def route(self, key, handler):
        topic = f"{self.base}/{key}/set"
        self._routes[topic] = handler
        return topic

    def component(self, attr, platform, *, component_key=None, **options):
        key = _key(attr)
        item = {"platform": platform, "unique_id": f"{self.identifier}_{key}",
                "name": attr.get("name") or f"Attribut {attr['id']}", **options}
        self.config["components"][component_key or key] = item
        if platform != "cover":
            self.source_controls[attr["id"]] = "command_topic" in options
        return item

    def value(self, attr, platform, value, **options):
        key = _key(attr)
        self.component(attr, platform, value_template="{{ value_json." + key + " }}", **options)
        if value is not None:
            self.state[key] = value

    def switch(self, attr):
        def command(message):
            return [_write(attr, _choice(message, {"ON": 1, "OFF": 0}))]
        self.value(attr, "switch", {0: "OFF", 1: "ON"}.get(_current(attr)),
                   command_topic=self.route(_key(attr), command), payload_on="ON", payload_off="OFF")


# The adapters do not all use the same type IDs. Units take precedence for
# energy values (e.g. go-e 239 in kWh vs. homee 239 in W) and Shelly Lux.
_UNITS = {
    "W": "power", "kW": "power", "VA": "apparent_power", "Wh": "energy", "kWh": "energy",
    "V": "voltage", "mV": "voltage", "A": "current", "mA": "current", "Hz": "frequency",
    "°C": "temperature", "°F": "temperature", "lx": "illuminance", "hPa": "pressure",
    "Pa": "pressure", "bar": "pressure", "dBm": "signal_strength",
}
_PERCENT = {7: "humidity", 8: "battery", 273: "battery"}
_BINARY = {
    1: None, 10: "window", 12: "moisture", 14: "opening", 16: "smoke", 19: None, 25: "motion",
    30: "tamper", 68: "moisture", 69: "battery", 207: "motion", 209: "vibration",
}


def _sensor(device, attr, module):
    kind, unit = attr["type"], attr.get("unit") or ""
    value = _current(attr)
    if module == "shelly" and kind == 13:
        kind = 25  # BLU motion
    elif module == "shelly" and kind == 11 and not unit:
        kind = 19  # digital input
    elif module == "bosch-smart-home" and kind == 13:
        kind = 12  # WaterLeakageSensor
    if kind in _BINARY and unit in ("", "text"):
        if module == "bosch-smart-home" and unit == "text":
            # The Bosch adapter stores a hash for these enum strings.
            value = {"Offen": 1, "Geschlossen": 0, "Trocken": 0, "Wasser erkannt": 1}.get(
                attr.get("data"), value)
        if kind == 10 and value == 2:  # tilted
            value = 1
        if value not in (0, 1, None):
            return
        binary_class = _BINARY[kind]
        device.value(attr, "binary_sensor", value, payload_on="1", payload_off="0",
                     **({"device_class": binary_class} if binary_class else {}))
        return
    if module == "zwave" and _level(attr, module) and not unit:
        unit = "%"
        maximum = _number(attr.get("maximum", 99))
        value = round(100 * value / maximum) if maximum and value is not None and 0 <= value <= maximum else None
    if unit.casefold() == "lux":
        unit = "lx"
    sensor_class = _UNITS.get(unit)
    if unit == "%":
        sensor_class = _PERCENT.get(kind)
    if unit == "ppm" and kind == 20:
        sensor_class = "carbon_dioxide"
    if sensor_class:
        state_class = "total_increasing" if sensor_class == "energy" else "measurement"
        device.value(attr, "sensor", value, device_class=sensor_class, unit_of_measurement=unit,
                     state_class=state_class)
    elif unit in ("%", "°", "K", "s", "h", "min"):
        device.value(attr, "sensor", value, unit_of_measurement=unit, state_class="measurement")
    elif module == "philips_hue" and kind == 23 and not unit:
        # A standalone colour without its on/off channel is a read-only value.
        rgb = f"#{int(value):06X}" if value is not None and 0 <= value <= 0xFFFFFF else None
        device.value(attr, "sensor", rgb)
    elif kind == 213 and module in {"home_connect", "roborock"} and unit == "text" and not _editable(attr):
        # These adapters store a display label alongside an internal enum code.
        label = attr.get("data")
        if isinstance(label, str) and label.strip():
            device.value(attr, "sensor", label)
    elif kind == 213 and module in {"modbus-tcp", "go-e"} and not unit:
        label = attr.get("data")
        device.value(attr, "sensor", label if value is not None and isinstance(label, str) else value)
    elif kind == 222 and not unit:
        device.value(attr, "sensor", value)


def _switch_attribute(attr, module):
    if attr["type"] != 1 or attr.get("unit") or not _editable(attr):
        return False
    if attr.get("minimum", 0) != 0 or attr.get("maximum", 1) != 1:
        return False
    # Type 1 is also used for transient actions, settings, and Hue Identify.
    name = attr.get("name", "")
    if module == "philips_hue":
        return name == "An/Aus"
    if module == "bosch-smart-home":
        return name in ("Schalter", "Kameralicht")
    if module == "shelly":
        return attr.get("shelly_field", "output") == "output"
    if module == "zwave":
        return attr.get("command_class") == 37 and attr.get("zwave_property") == "currentValue"
    if module == "go-e":
        return name == "Ladefreigabe"
    if module == "sonos":
        return name in ("Wiedergabe", "Stumm", "Gruppe stumm", "Loudness")
    if module == "roborock":
        return name == "Reinigung"
    return module == "modbus-tcp" and attr.get("minimum") == 0 and attr.get("maximum") == 1


def _level(attr, module):
    kind = attr["type"]
    if module == "zwave":
        return (kind == 2 and attr.get("command_class") == 38
                and attr.get("zwave_property") == "currentValue")
    if module == "shelly":
        return kind == 15 and attr.get("unit") == "%" and attr.get("shelly_field", "brightness") == "brightness"
    if module == "bosch-smart-home":
        return kind == 15 and attr.get("name") == "Helligkeit"
    return kind == 2 and module == "philips_hue"


def _light(device, attrs, module, selected, writable):
    """JSON lights own the root state/brightness/color fields of the device."""
    switches = [a for a in attrs if _switch_attribute(a, module)]
    levels = [a for a in attrs if _editable(a) and _level(a, module)]
    if not levels and not (module == "philips_hue" and switches):
        return set()
    if len(levels) > 1:
        return set()  # No unambiguous single JSON brightness channel.
    level = levels[0] if levels else None
    if level:
        switches = [a for a in switches if a.get("instance") == level.get("instance")
                    and a.get("shelly_component") == level.get("shelly_component")]
    if len(switches) != 1 and not (level and not switches and module in ("zwave", "bosch-smart-home")):
        return set()
    switch = switches[0] if switches else None
    # Resolve the original channel first. Removing one switch must never
    # make a different relay or dimmer take over its commands.
    if switch and switch["id"] not in selected:
        return set()
    if level and level["id"] not in selected:
        level = None
    anchor = switch or level
    if not anchor:
        return set()
    colors = {a["type"]: a for a in attrs if module == "philips_hue" and _editable(a)
              and a["id"] in selected and a["type"] in (23, 42)
              and a.get("instance") == anchor.get("instance")}
    rgb, ct = colors.get(23), colors.get(42)
    modes = []
    options = {}
    if level:
        maximum = _number(level.get("maximum", 100))
        if not maximum or not 1 <= maximum <= 255 or level.get("minimum", 0) != 0:
            return set()
        options.update(brightness=True, brightness_scale=255)
        brightness = _current(level)
        if brightness is not None and 0 <= brightness <= maximum:
            device.state["brightness"] = round(255 * brightness / maximum)
            if not switch:
                device.state["state"] = "ON" if brightness else "OFF"
    if switch and _current(switch) in (0, 1):
        device.state["state"] = "ON" if _current(switch) else "OFF"
    if rgb:
        modes.append("rgb")
    if ct:
        lo, hi = _number(ct.get("minimum")), _number(ct.get("maximum"))
        if lo and hi and 0 < lo < hi <= 1_000_000:
            modes.append("color_temp")
            options.update(color_temp_kelvin=False, min_mireds=round(1e6 / hi), max_mireds=round(1e6 / lo))
        else:
            ct = None
    if ct and _current(ct) and _current(ct) > 0 and (not rgb or ct.get("color_active")):
        device.state.update(color_temp=round(1e6 / _current(ct)), color_mode="color_temp")
    elif rgb and _current(rgb) is not None and 0 <= _current(rgb) <= 0xFFFFFF:
        # Hue adapters from SHB 0.20.30 supplied undimmed RGB separately.
        full = rgb.get("color_rgb_full")
        color = full if type(full) is int and 0 <= full <= 0xFFFFFF else int(_current(rgb))
        device.state.update(color_mode="rgb", color={"r": color >> 16, "g": (color >> 8) & 255, "b": color & 255})

    def command(message):
        obj = json.loads(message)
        if not isinstance(obj, dict) or not obj or obj.keys() - {"state", "brightness", "color", "color_temp", "color_mode"}:
            raise ValueError("Ungültiger Lichtbefehl")
        writes = []
        if "brightness" in obj:
            if not level:
                raise ValueError("Licht ist nicht dimmbar")
            value = _integer(obj["brightness"])
            if value:
                # Hue v2 accepts fractional percentages. Retain all 255
                # nonzero MQTT steps, including the first one below 1 %.
                scaled = maximum * value / 255
                target = round(scaled, 4) if module == "philips_hue" else max(1, round(scaled))
                writes.append(_write(level, target))
        if "color" in obj:
            color = obj["color"]
            if not rgb or not isinstance(color, dict) or color.keys() != {"r", "g", "b"} or "color_temp" in obj:
                raise ValueError("Ungültiger RGB-Befehl")
            r, g, b = (_integer(color[key]) for key in "rgb")
            writes.append(_write(rgb, (r << 16) | (g << 8) | b))
        if "color_temp" in obj:
            if not ct:
                raise ValueError("Keine Farbtemperatur")
            mired = _integer(obj["color_temp"], options["min_mireds"], options["max_mireds"])
            writes.append(_write(ct, min(hi, max(lo, round(1e6 / mired)))))
        if "color_mode" in obj:
            mode = "rgb" if "color" in obj else "color_temp" if "color_temp" in obj else None
            if not mode or obj["color_mode"] != mode:
                raise ValueError("Ungültiger Farbmodus")
        if "state" in obj and obj["state"] not in ("ON", "OFF"):
            raise ValueError("Ungültiger Schaltzustand")
        if obj.get("state") == "OFF" or obj.get("brightness") == 0:
            return [_write(anchor, 0)]
        if switch:
            writes.append(_write(switch, 1))
        elif not writes:
            writes.append(_write(level, maximum))
        return writes

    # Match the single JSON light used by homee. The anchor still identifies
    # the entity and its command topic across changes to the colour selection.
    # HA requires a command_topic even for a JSON light used for display.
    # Never subscribe to /readonly, even after a later control grant.
    topic = device.route(_key(anchor), command) if writable else f"{device.base}/{_key(anchor)}/readonly"
    device.component(anchor, "light", component_key="licht", name="Licht", schema="json",
                     command_topic=topic,
                     supported_color_modes=modes or ["brightness" if level else "onoff"],
                     transition=False, retain=False, qos=0, **options)
    for channel, role in ((switch, "state"), (level, "brightness"), (rgb, "rgb"), (ct, "color_temp")):
        if channel:
            device.light_roles[channel["id"]] = role
    return set(device.light_roles)


def _cover_groups(attrs, module):
    """Match motor and position by physical channel before applying grants."""
    groups = {}
    for attr in attrs:
        kind = attr["type"]
        direction = kind == 135 and module in {"motionblinds", "velux", "enocean", "shelly", "bosch-smart-home"}
        if module == "shelly":
            position = kind == 14 and attr.get("unit") == "%" and attr.get("shelly_field", "current_pos") == "current_pos"
            channel = attr.get("shelly_component")
        elif module == "zwave":
            position = (kind == 15 and attr.get("command_class") == 38
                        and attr.get("zwave_property") == "currentValue")
            channel = attr.get("instance")
        else:
            position = module in ("motionblinds", "velux", "bosch-smart-home") and kind == 15 and attr.get("name") == "Position"
            channel = None
        if not (direction or position):
            continue
        slot = "direction" if direction else "position"
        group = groups.setdefault(channel, {})
        if slot in group:
            group["ambiguous"] = True
        group[slot] = attr
    return [g for g in groups.values() if not g.get("ambiguous")]


def cover_battery_ids(attrs, module, groups=None):
    """Keep motor battery voltage local, including when an older grant lists it explicitly."""
    if module != "motionblinds" and not (groups if groups is not None else _cover_groups(attrs, module)):
        return set()
    return {
        a["id"] for a in attrs
        if (a["type"] == 195 or a.get("unit") == "V")
        and (module == "motionblinds" or any(word in str(a.get("name", "")).casefold()
                                           for word in ("batt", "akku", "accu")))
    }


def _cover(device, group, node, allow_control, selected, multi):
    module = node["integration_module"]
    direction, position = group.get("direction"), group.get("position")
    # Keep the actuator identity across filters, including a direction-only
    # selection. A Shelly may temporarily lose its position on recalibration.
    anchor = (direction or position) if module == "shelly" else (position or direction)
    key = _key(anchor)
    has_motor = direction is not None and _editable(direction)
    if direction and direction["id"] not in selected:
        direction = None
    if position and position["id"] not in selected:
        position = None
    if position:
        maximum = _number(position.get("maximum", 100))
        if not maximum or not 1 <= maximum <= 100 or position.get("minimum", 0) != 0:
            position = None
    if not direction and not position:
        return set()

    can_position = bool(allow_control and position and _editable(position))
    can_drive = bool(allow_control and direction and _editable(direction))
    command_only = module == "enocean" and node.get("command_only") is True
    if command_only and not can_drive:
        return set()
    blind = any(word in device.config["device"]["name"].casefold()
                for word in ("jalousie", "raffstore", "venetian blind"))
    name = "Jalousie" if blind else "Rollladen"
    suffix = "_" + key if multi else ""
    if multi:
        name += " · " + str(anchor.get("shelly_component") or f"Kanal {anchor.get('instance', key)}")
    state_field, pos_field = "state" + suffix, "position" + suffix
    options = {"device_class": "blind" if blind else "shutter"}
    state = None
    if position:
        # SHB uses 0 for fully open on these two adapters. All MQTT positions
        # are 0 closed, 100 open. Z-Wave may use a native range of 0 to 99.
        invert = module in ("motionblinds", "velux")
        current = _current(position)
        if current is not None and 0 <= current <= maximum:
            percent = round(current * 100 / maximum)
            percent = 100 - percent if invert else percent
            state = {0: "closed", 100: "open"}.get(percent, "stopped")
            device.state[pos_field] = percent

        def target(message):
            if not re.fullmatch(r"[0-9]{1,3}(?:[.][0-9]+)?", message):
                raise ValueError("Ungültige Rollladenposition")
            value = float(message)
            if value > 100:
                raise ValueError("Ungültige Rollladenposition")
            value = 100 - value if invert else value
            return [_write(position, round(value * maximum / 100))]

        options.update(position_topic=device.state_topic, position_template="{{ value_json." + pos_field + " }}",
                       position_open=100, position_closed=0)
        if can_position:
            options["set_position_topic"] = device.route(key + "/position", target)

    if direction and not command_only:
        motion = {3: "opening", 4: "closing"}.get(_current(direction))
        if module == "shelly" and direction.get("data") in ("open", "closed") and not state:
            state = direction["data"]
        state = motion or state or ("stopped" if _current(direction) == 2 else None)
    if not command_only:
        if state is not None:
            device.state[state_field] = state
        options.update(value_template="{{ value_json." + state_field + " }}",
                       state_open="open", state_closed="closed", state_opening="opening",
                       state_closing="closing", state_stopped="stopped")

    def command(message):
        if can_drive:
            return [_write(direction, _choice(message, {"OPEN": 0, "CLOSE": 1, "STOP": 2}))]
        return target(_choice(message, {"OPEN": "100", "CLOSE": "0"}))

    if can_drive or (can_position and not has_motor):
        options.update(command_topic=device.route(key, command), payload_open="OPEN", payload_close="CLOSE",
                       payload_stop="STOP" if can_drive else None)
    # Match the tested homee cover discovery. The component name and key
    # describe the drive, not its position sensor. Preserve the unique_id.
    device.component(anchor, "cover", component_key="antrieb" + suffix, name=name, **options)
    used = set()
    for attr, controllable in ((position, can_position), (direction, can_drive)):
        if attr:
            device.source_controls[attr["id"]] = controllable
            used.add(attr["id"])
    device.drive_ids.update(used)
    return used


def build_device(node: dict, publisher_id: str, *, allow_control: bool = True,
                 attribute_ids: Optional[set[int]] = None) -> Optional[Device]:
    module = node.get("integration_module", "")
    if module == "homee" or type(node.get("id")) is not int or not re.fullmatch(r"[a-zA-Z0-9_-]+", publisher_id):
        return None
    attrs = [a for a in node.get("attributes", []) if isinstance(a, dict)
             and type(a.get("id")) is int and a["id"] > 0 and type(a.get("type")) is int
             and a.get("node_id", node["id"]) == node["id"]]
    available = {a["id"] for a in attrs}
    if len(available) != len(attrs):
        return None
    selected = available if attribute_ids is None else available & attribute_ids
    groups = _cover_groups(attrs, module)
    selected -= cover_battery_ids(attrs, module, groups)
    if not selected:
        return None
    device = Device(node, publisher_id)
    used = set()
    for group in groups:
        used.update(_cover(device, group, node, allow_control, selected, len(groups) > 1))
    # Hue's An/Aus identifies a physical light even when read-only or
    # temporarily denied by the broker. Keep the same entity and state format.
    if not used and (allow_control or module == "philips_hue"):
        used = _light(device, attrs, module, selected, allow_control)
        device.source_controls.update(dict.fromkeys(used, allow_control))
    for attr in attrs:
        if attr["id"] not in selected or attr["id"] in used:
            continue
        switch = _switch_attribute(attr, module)
        if attr["type"] == 1 and _editable(attr) and not switch:
            continue
        if allow_control and switch:
            device.switch(attr)
        else:
            _sensor(device, attr, module)
    # homee's JSON light example puts the state topic directly on the light.
    # A mixed device's remaining components need their state topic too.
    if device.light_roles or (module == "enocean" and node.get("command_only") is True):
        device.config.pop("state_topic", None)
        for component in device.config["components"].values():
            if component["platform"] != "cover":
                component["state_topic"] = device.state_topic
    return device if device.config["components"] else None
