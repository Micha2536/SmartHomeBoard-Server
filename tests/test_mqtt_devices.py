import json
import unittest

from server.mqtt_devices import build_device


def attr(aid, kind, current, name, unit="", editable=False, **extra):
    return {"node_id": 42, "id": aid, "name": name, "type": kind, "current_value": current,
            "unit": unit, "editable": editable, **extra}


def device(module, *attrs, control=True, name="Küche", selected=None):
    node = {"id": 42, "name": name, "attributes": list(attrs), "integration_module": module}
    return build_device(node, "haus", allow_control=control, attribute_ids=selected)


class DiscoveryTests(unittest.TestCase):
    def test_shelly_dual_channel_identity_and_switch_feedback(self):
        relay = attr(1, 1, 0, "Relais 1", editable=True, target_value=1)
        relay2 = attr(3, 1, 1, "Relais 2", editable=True)
        power = attr(2, 3, 60, "Leistung", "W")
        meter = attr(4, 4, 1.25, "Energie", "kWh")
        d = device("shelly", relay, power, relay2, meter)
        self.assertEqual(d.config_topic, "homeassistant/device/shb_haus_42/config")
        self.assertEqual(d.config["device"]["identifiers"], ["shb_haus_42"])
        self.assertEqual(d.state_topic, d.config["state_topic"])
        self.assertEqual(d.state, {"a1": "OFF", "a2": 60, "a3": "ON", "a4": 1.25})
        components = d.config["components"]
        self.assertEqual(components["a2"]["state_class"], "measurement")
        self.assertEqual(components["a4"]["state_class"], "total_increasing")
        self.assertEqual(components["a4"]["value_template"], "{{ value_json.a4 }}")
        renamed = device("shelly", meter, relay2, power, relay, name="Bad")
        self.assertEqual(renamed.config_topic, d.config_topic)
        self.assertEqual(renamed.config["components"], components)
        self.assertEqual(len(d.command_topics), 2)
        self.assertEqual(d.commands(components["a1"]["command_topic"], b"ON"), [(1, 1)])
        self.assertEqual(d.commands(components["a3"]["command_topic"], b"OFF"), [(3, 0)])
        self.assertEqual(d.state["a1"], "OFF")  # commands never fake state
        with self.assertRaises(ValueError):
            d.commands(d.command_topics[0], b'{"value":1}')
        with self.assertRaises(ValueError):
            d.commands(d.base + "/a2/set", b"ON")

    def test_multisensor_and_no_fake_values(self):
        d = device("shelly", attr(1, 13, True, "Bewegung"), attr(2, 7, 45, "Feuchte", "%"),
                   attr(3, 23, 30, "Licht", "lx"), attr(4, 8, 92, "Batterie", "%"),
                   attr(5, 5, 21.25, "Temp", "°C"), attr(6, 14, False, "Kontakt"),
                   attr(7, 195, float("nan"), "Spannung", "V"),
                   attr(8, 193, None, "Strom", "A", target_value=3))
        self.assertEqual(d.state, {"a1": 1, "a2": 45, "a3": 30, "a4": 92, "a5": 21.25, "a6": 0})
        json.dumps(d.state, allow_nan=False)
        self.assertIs(type(d.state["a1"]), int)
        self.assertFalse(d.command_topics)
        parts = d.config["components"]
        self.assertEqual(parts["a1"]["payload_on"], "1")
        self.assertEqual(parts["a1"]["device_class"], "motion")
        self.assertEqual(parts["a3"]["device_class"], "illuminance")
        self.assertEqual(parts["a4"]["device_class"], "battery")
        self.assertEqual(parts["a6"]["payload_off"], "0")

    def test_appliance_state_is_a_label_and_does_not_expose_options(self):
        for module in ("home_connect", "roborock"):
            with self.subTest(module=module):
                d = device(module, attr(1, 213, 1, "Status", "text", data="Läuft"),
                           attr(2, 213, 7, "Auswahl", "choice", True, data="Optionen"))
                self.assertEqual(d.state, {"a1": "Läuft"})
                self.assertFalse(d.command_topics)

    def test_labels_and_battery_measurements(self):
        d = device("bosch-smart-home", attr(1, 10, 123456, "Kontakt", "text", data="Offen"),
                   attr(2, 13, 6789, "Wasser", "text", data="Trocken"))
        self.assertEqual(d.state, {"a1": 1, "a2": 0})
        self.assertEqual(d.config["components"]["a2"]["device_class"], "moisture")
        d = device("modbus-tcp", attr(1, 273, 70, "Ladestand", "%"),
                   attr(2, 268, -200, "Batterieleistung", "W"),
                   attr(3, 239, 2, "Energie", "kWh"), attr(4, 193, 1.5, "L1", "A"),
                   attr(5, 213, 2, "Modus", data="entladen"))
        self.assertEqual(d.state["a5"], "entladen")
        self.assertEqual(d.state["a2"], -200)
        self.assertEqual([x.get("device_class") for x in d.config["components"].values()],
                         ["battery", "power", "energy", "current", None])

    def test_no_identify_scenario_unrelated_writes_or_homee(self):
        identify = attr(3, 1, 0, "Erkennungsmodus", editable=True)
        self.assertIsNone(device("philips_hue", identify))
        self.assertIsNone(device("bosch-smart-home", attr(3, 1, 0, "Szenario ausführen", editable=True)))
        self.assertIsNone(device("homee", attr(2, 5, 12, "Temperatur", "°C")))
        self.assertIsNone(device("zwave", attr(1, 1, 1, "Setting", editable=True, command_class=64)))
        self.assertIsNone(device("shelly", attr(2, 1, 1, "A", editable=True, node_id=43)))
        a = attr(2, 1, 1, "A", editable=True)
        self.assertIsNone(device("shelly", a, a))
        d = device("shelly", attr(1, 1, 1, "Eingang"))
        self.assertFalse(d.command_topics)
        self.assertEqual(d.state["a1"], 1)

    def test_controls_disabled(self):
        for module, attrs in [
            ("shelly", [attr(1, 1, 1, "Schalter", editable=True)]),
            ("philips_hue", [attr(1, 1, 0, "An/Aus", editable=True), attr(2, 2, 55, "Helligkeit", "%", True)]),
            ("velux", [attr(3, 15, 75, "Position", "%", True), attr(4, 135, 2, "Richtung", "", True)]),
            ("enocean", [attr(4, 135, 2, "Richtung", "", True)]),
        ]:
            with self.subTest(module=module):
                d = device(module, *attrs, control=False)
                self.assertFalse(d.command_topics)
                self.assertNotIn("/set", json.dumps(d.config))
                for part in d.config["components"].values():
                    if module == "philips_hue":
                        self.assertEqual(part["platform"], "light")
                        self.assertEqual(part["command_topic"], d.base + "/a1/readonly")
                        self.assertEqual(d.source_controls, {1: False, 2: False})
                        with self.assertRaises(ValueError):
                            d.commands(part["command_topic"], b'{"state":"ON"}')
                    elif module in ("velux", "enocean"):
                        self.assertEqual(part["platform"], "cover")
                        self.assertNotIn("command_topic", part)
                        self.assertNotIn("set_position_topic", part)
                    else:
                        self.assertIn(part["platform"], ("sensor", "binary_sensor"))
                with self.assertRaises(ValueError):
                    d.commands(d.base + "/a1/set", b"ON")


class ActorTests(unittest.TestCase):
    def hue(self, active=False, kelvin=3000, selected=None):
        return device("philips_hue", attr(1, 1, 1, "An/Aus", "", True),
                      attr(2, 2, 50, "Helligkeit", "%", True, minimum=0, maximum=100),
                      attr(3, 23, 0xFE0100, "Farbe", "", True),
                      attr(4, 42, kelvin, "Farbtemperatur", "K", True, minimum=2700, maximum=6500,
                           color_active=active),
                      attr(5, 1, 0, "Erkennungsmodus", "", True), selected=selected)

    def test_partial_light_grants_restrict_json_even_on_the_shared_topic(self):
        complete = self.hue()
        self.assertEqual(complete.source_controls, {1: True, 2: True, 3: True, 4: True})
        dim = self.hue(selected={1, 2})
        self.assertEqual(complete.command_topics, dim.command_topics)
        self.assertEqual({"state": "ON", "brightness": 128}, dim.state)
        self.assertEqual(["brightness"], dim.config["components"]["licht"]["supported_color_modes"])
        topic, = dim.command_topics
        self.assertEqual(dim.commands(topic, b'{"brightness":255}'), [(2, 100), (1, 1)])
        for invalid in [b'{"color_temp":300,"state":"ON"}', b'{"color":{"r":0,"g":0,"b":0}}']:
            with self.assertRaises(ValueError):
                dim.commands(topic, invalid)
        switch = self.hue(selected={1})
        self.assertEqual({"state": "ON"}, switch.state)
        self.assertEqual(["onoff"], switch.config["components"]["licht"]["supported_color_modes"])
        with self.assertRaises(ValueError):
            switch.commands(topic, b'{"brightness":0}')
        readings = self.hue(selected={2, 3, 4})
        self.assertFalse(readings.command_topics)
        self.assertEqual({"a2": 50, "a3": "#FE0100", "a4": 3000}, readings.state)
        self.assertIsNone(self.hue(selected={999}))

    def test_cover_direction_and_position_are_independent_grants(self):
        attrs = (attr(1, 15, 20, "Position", "%", True), attr(2, 135, 3, "Richtung", "", True))
        complete = device("motionblinds", *attrs)
        self.assertEqual({1: True, 2: True}, complete.source_controls)
        pos = device("motionblinds", *attrs, selected={1})
        self.assertEqual({"position": 80, "state": "stopped"}, pos.state)
        self.assertNotIn("command_topic", pos.config["components"]["antrieb"])
        self.assertEqual(pos.command_topics, (pos.base + "/a1/position/set",))
        self.assertEqual(pos.commands(pos.command_topics[0], b"80"), [(1, 20)])
        with self.assertRaises(ValueError):
            pos.commands(pos.base + "/a1/set", b"OPEN")
        direction = device("motionblinds", *attrs, selected={2})
        self.assertEqual({"state": "opening"}, direction.state)
        self.assertNotIn("position_topic", direction.config["components"]["antrieb"])
        self.assertEqual(complete.config["components"]["antrieb"]["unique_id"],
                         direction.config["components"]["antrieb"]["unique_id"])
        self.assertEqual(direction.commands(direction.command_topics[0], b"STOP"), [(2, 2)])
        self.assertFalse(device("motionblinds", *attrs, selected={2}, control=False).command_topics)

    def test_read_only_hue_strip_has_one_light_and_no_writable_topic(self):
        attrs = [attr(1, 1, 1, "An/Aus", "", True), attr(2, 2, 50, "Helligkeit", "%", True),
                 attr(3, 42, 2188, "Farbtemperatur", "K", True, minimum=2000, maximum=6536),
                 attr(4, 23, 0xFFBA51, "Farbe", "", True)]
        for selected, modes in ((None, ["rgb", "color_temp"]), ({1, 2, 4}, ["rgb"])):
            read = device("philips_hue", *attrs, selected=selected, control=False)
            writable = device("philips_hue", *attrs, selected=selected)
            self.assertFalse(read.command_topics)
            self.assertFalse(any(read.source_controls.values()))
            self.assertEqual(read.state, writable.state)
            self.assertEqual(["licht"], list(read.config["components"]))
            light = read.config["components"]["licht"]
            self.assertEqual(light["supported_color_modes"], modes)
            self.assertEqual(light, dict(writable.config["components"]["licht"],
                                         command_topic="shb/haus/42/a1/readonly"))
            for target in (read, writable):
                with self.assertRaises(ValueError):
                    target.commands(light["command_topic"], b'{"state":"OFF"}')
            with self.assertRaises(ValueError):
                read.commands(writable.command_topics[0], b'{"state":"OFF"}')

    def test_rgb_light_matches_homee_json_and_keeps_anchor_identity(self):
        d = self.hue(selected={1, 2, 3})
        self.assertNotIn("state_topic", d.config)
        self.assertEqual(d.config["components"], {"licht": {
            "platform": "light", "name": "Licht", "unique_id": "shb_haus_42_a1",
            "schema": "json", "brightness": True, "brightness_scale": 255,
            "supported_color_modes": ["rgb"], "state_topic": "shb/haus/42/state",
            "command_topic": "shb/haus/42/a1/set", "transition": False, "retain": False, "qos": 0,
        }})
        self.assertEqual(d.command_topics, ("shb/haus/42/a1/set",))
        with self.assertRaises(ValueError):
            d.commands(d.command_topics[0], b'{"color_temp":300}')

    def test_rgb_ct_lamp_is_one_light(self):
        d = self.hue()
        self.assertEqual(d.state, {"state": "ON", "brightness": 128, "color_mode": "rgb",
                                   "color": {"r": 254, "g": 1, "b": 0}})
        self.assertEqual(len(d.config["components"]), 1)
        light = d.config["components"]["licht"]
        self.assertEqual(light["platform"], "light")
        self.assertEqual(light["state_topic"], d.state_topic)
        self.assertEqual(light["unique_id"], "shb_haus_42_a1")
        self.assertEqual(light["supported_color_modes"], ["rgb", "color_temp"])
        self.assertEqual(light["max_mireds"], 370)
        ct = self.hue(active=True)
        self.assertEqual(ct.config, d.config)
        self.assertEqual(ct.state["color_temp"], 333)
        self.assertNotIn("color", ct.state)
        self.assertEqual(self.hue(kelvin=None).config, d.config)
        topic, = d.command_topics
        self.assertEqual(d.commands(topic, b'{"color":{"r":0,"g":255,"b":0},"state":"ON"}'), [(3, 65280), (1, 1)])
        self.assertEqual(d.commands(topic, b'{"color_temp":333}'), [(4, 3003), (1, 1)])
        self.assertEqual(d.commands(topic, b'{"brightness":128}'), [(2, 50.1961), (1, 1)])
        self.assertEqual(d.commands(topic, b'{"brightness":0}'), [(1, 0)])
        self.assertEqual(d.commands(topic, b'{"state":"OFF"}'), [(1, 0)])

    def test_hue_brightness_preserves_every_mqtt_step(self):
        light = self.hue()
        topic, = light.command_topics
        for level in range(1, 256):
            payload = ('{"brightness":%d}' % level).encode()
            (_, percent), switch = light.commands(topic, payload)
            self.assertEqual(switch, (1, 1))
            self.assertTrue(0 < percent <= 100)
            self.assertEqual(round(percent * 255 / 100), level)

    def test_invalid_light_commands_reject_whole_payload(self):
        d = self.hue()
        for bad in (b'ON', b'{}', b'{"state":"ON","brightness":256}', b'{"state":"ON","attribute_id":5}',
                    b'{"color_temp":0}', b'{"brightness":true}', b'{"brightness":NaN}',
                    b'{"color":{"r":1,"g":2,"b":-2}}', b'{"color_mode":"rgb"}', b'{"state":"off"}',
                    b'{"color":{"r":1,"g":2,"b":3},"color_temp":333}', b'{"color_temp":333,"color_mode":"rgb"}'):
            with self.subTest(payload=bad), self.assertRaises(ValueError):
                d.commands(d.command_topics[0], bad)

    def test_shelly_dimmer_and_separate_relay(self):
        d = device("shelly", attr(1, 1, 1, "Relais", "", True, shelly_component="switch:0"),
                   attr(2, 1, 0, "LED", "", True, shelly_component="light:0"),
                   attr(3, 15, 50, "LED · Helligkeit", "%", True, shelly_component="light:0"))
        self.assertEqual(d.config["components"]["licht"]["platform"], "light")
        self.assertEqual(d.config["components"]["licht"]["state_topic"], d.state_topic)
        self.assertEqual(d.config["components"]["a1"]["state_topic"], d.state_topic)
        self.assertEqual(d.config["components"]["a1"]["platform"], "switch")
        self.assertEqual(d.commands(d.base + "/a2/set", b'{"brightness":255}'), [(3, 100), (2, 1)])

    def test_cover_direction_position_and_stop(self):
        for module in ("velux", "motionblinds"):
            d = device(module, attr(1, 15, 20, "Position", "%", True),
                       attr(2, 135, 2, "Richtung", "", True, minimum=0, maximum=2))
            self.assertEqual(d.state, {"position": 80, "state": "stopped"})
            c = d.config["components"]["antrieb"]
            self.assertEqual(c["position_open"], 100)
            self.assertEqual(d.commands(c["set_position_topic"], b"90"), [(1, 10)])
            self.assertEqual(d.commands(c["set_position_topic"], b"50.0"), [(1, 50)])
            for bad in (b"100.01", b"-1", b"nan", b"OPEN", b"true"):
                with self.assertRaises(ValueError):
                    d.commands(c["set_position_topic"], bad)
            for command, value in [(b"OPEN", 0), (b"CLOSE", 1), (b"STOP", 2)]:
                self.assertEqual(d.commands(c["command_topic"], command), [(2, value)])
            with self.assertRaises(ValueError):
                d.commands(c["set_position_topic"], b"120")
        d = device("enocean", attr(2, 135, 4, "Richtung", "", True, minimum=0, maximum=2))
        self.assertEqual(d.state, {"state": "closing"})
        self.assertNotIn("position_topic", d.config["components"]["antrieb"])

    def test_blind_position_and_direction_without_unavailable_tilt(self):
        pos = attr(1, 15, 100, "Position", "%", True, minimum=0, maximum=100)
        direction = attr(2, 135, 2, "Richtung", "", True, minimum=0, maximum=2)
        for name in ("Jalousie", "Raffstore EG"):
            d = device("velux", direction, pos, name=name)
            c = d.config["components"]["antrieb"]
            self.assertEqual(("cover", "blind"), (c["platform"], c["device_class"]))
            self.assertFalse(any(k.startswith("tilt_") for k in c))
            self.assertEqual({"position": 0, "state": "closed"}, d.state)
            self.assertEqual(d.commands(c["command_topic"], b"OPEN"), [(2, 0)])
            self.assertEqual(d.commands(c["set_position_topic"], b"100"), [(1, 0)])
            read_only = device("velux", direction, pos, name=name, control=False)
            self.assertEqual(read_only.config["components"]["antrieb"]["device_class"], "blind")
            self.assertFalse(read_only.command_topics)

    def test_zwave_cover_and_bosch_position_do_not_expose_unsupported_stop(self):
        level = attr(8, 15, 99, "Position", "%", True, maximum=99, command_class=38,
                     zwave_property="currentValue")
        d = device("zwave", level)
        c = d.config["components"]["antrieb"]
        self.assertEqual({"position": 100, "state": "open"}, d.state)
        self.assertEqual(d.commands(c["command_topic"], b"OPEN"), [(8, 99)])
        self.assertIsNone(c["payload_stop"])
        pos = attr(1, 15, 42, "Position", "%", True)
        motion = attr(2, 135, 3, "Richtung", "", False)
        d = device("bosch-smart-home", pos, motion)
        c = d.config["components"]["antrieb"]
        self.assertEqual({"position": 42, "state": "opening"}, d.state)
        self.assertEqual(d.commands(c["command_topic"], b"CLOSE"), [(1, 0)])
        with self.assertRaises(ValueError):
            d.commands(c["command_topic"], b"STOP")

    def test_position_only_and_dimmer_scale(self):
        d = device("shelly", attr(1, 14, 20, "Position", "%", True))
        self.assertEqual(d.state["position"], 20)
        topic = d.config["components"]["antrieb"]["command_topic"]
        self.assertEqual(d.commands(topic, b"OPEN"), [(1, 100)])
        with self.assertRaises(ValueError):
            d.commands(topic, b"STOP")
        d = device("zwave", attr(7, 2, 99, "Level", "", True, maximum=99, command_class=38,
                                  zwave_property="currentValue"))
        self.assertEqual(d.state["brightness"], 255)
        self.assertEqual(d.commands(d.command_topics[0], b'{"brightness":128}'), [(7, 50)])
        self.assertEqual(d.commands(d.command_topics[0], b'{"state":"OFF"}'), [(7, 0)])
        self.assertEqual(d.commands(d.command_topics[0], b'{"state":"ON"}'), [(7, 99)])
