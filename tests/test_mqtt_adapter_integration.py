"""Offline checks across the actual adapters, discovery, and command conversion."""
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

from modules.philips_hue.module import HueAdapter
from modules.motionblinds.module import MotionBlindsAdapter
from modules.shelly.module import ShellyAdapter
from modules.zwave.module import ZWaveAdapter
from server.modules import ModuleContext
from server.mqtt_devices import build_device


class AdapterMappingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.context = Mock(spec=ModuleContext)
        self.context.stable_node_id.return_value = 1700000012
        self.context.attribute_id = ModuleContext.attribute_id
        self.context.load_state.return_value = {}

    def snapshot(self, module):
        node = self.context.publish_node.await_args.args[0]
        return build_device(dict(node, integration_module=module), "shb1")

    async def command(self, adapter, device, topic, payload):
        node = self.context.publish_node.await_args.args[0]
        for attr_id, value in device.commands(topic, payload):
            await adapter.set_value(node["id"], attr_id, value)

    async def test_motionblinds_drive_matches_homee_reference_and_routes_actual_commands(self):
        adapter = MotionBlindsAdapter({}, self.context)
        adapter._send = AsyncMock()
        adapter._follow_command = AsyncMock()
        adapter.access_token = "test"
        mac = "simulated"
        adapter.details_by_mac[mac] = {"data": {"currentPosition": 0, "batteryLevel": 1259, "name": "Rollo"}}
        await adapter._publish(mac)
        node = dict(self.context.publish_node.await_args.args[0], integration_module="motionblinds")
        base = node["id"] * 100
        full = build_device(node, "haus")
        self.assertEqual(full.drive_ids, {base + 1, base + 2})
        self.assertEqual(node["attributes"][2]["current_value"], 12.59)
        self.assertEqual(list(full.config["components"]), ["antrieb"])
        self.assertNotIn(base + 3, full.source_controls)
        self.assertEqual(full.state, {"state": "open", "position": 100})
        d = build_device(node, "haus", attribute_ids=full.drive_ids)
        self.assertEqual(full.config_topic, d.config_topic)
        self.assertEqual({"state": "open", "position": 100}, d.state)
        self.assertEqual(set(d.config["components"]), {"antrieb"})
        drive = d.config["components"]["antrieb"]
        self.assertEqual(drive, full.config["components"]["antrieb"])
        self.assertEqual(drive, {
            "platform": "cover", "name": "Rollladen", "device_class": "shutter",
            "unique_id": f"{d.identifier}_a{base + 1}",
            "command_topic": f"{d.base}/a{base + 1}/set",
            "payload_open": "OPEN", "payload_close": "CLOSE", "payload_stop": "STOP",
            "position_topic": d.state_topic, "position_template": "{{ value_json.position }}",
            "set_position_topic": f"{d.base}/a{base + 1}/position/set",
            "position_open": 100, "position_closed": 0, "value_template": "{{ value_json.state }}",
            "state_open": "open", "state_closed": "closed", "state_opening": "opening",
            "state_closing": "closing", "state_stopped": "stopped",
        })
        for payload, expected in ((b"OPEN", 1), (b"CLOSE", 0), (b"STOP", 2)):
            await self.command(adapter, d, drive["command_topic"], payload)
            self.assertEqual(adapter._send.await_args.args[0]["data"], {"operation": expected})
        await self.command(adapter, d, drive["set_position_topic"], b"30.0")
        self.assertEqual(adapter._send.await_args.args[0]["data"], {"targetPosition": 70})
        await adapter.refresh_tasks[node["id"]]
        voltage = build_device(node, "haus", attribute_ids={base + 3})
        self.assertIsNone(voltage)
        read_only = build_device(node, "haus", allow_control=False)
        self.assertEqual(list(read_only.config["components"]), ["antrieb"])
        self.assertEqual(read_only.state, full.state)
        self.assertFalse(read_only.command_topics)

    async def test_shelly_cover_state_and_command_channels_are_paired(self):
        adapter = ShellyAdapter({}, self.context)
        adapter._rpc = AsyncMock()
        gateway = {"host": "shelly.invalid", "info": {"id": "test", "gen": 2},
                   "status": {"cover:0": {"state": "closing", "current_pos": 67},
                              "cover:1": {"state": "closed", "pos_control": False}}}
        await adapter._publish_gateway(gateway)
        d = self.snapshot("shelly")
        first, second = d.config["components"].values()
        self.assertEqual(set(d.state.values()), {"closing", 67, "closed"})
        self.assertNotIn("set_position_topic", second)
        await self.command(adapter, d, first["set_position_topic"], b"75")
        await self.command(adapter, d, second["command_topic"], b"OPEN")
        self.assertEqual(adapter._rpc.await_args_list, [
            call("shelly.invalid", "Cover.GoToPosition", {"id": 0, "pos": 75}),
            call("shelly.invalid", "Cover.Open", {"id": 1}),
        ])

    async def test_hue_null_mirek_keeps_ct_capability_and_rgb_ct_identity(self):
        adapter = HueAdapter({}, self.context)
        self.addAsyncCleanup(adapter.client.aclose)
        adapter._put_resource = AsyncMock()
        adapter.resources = {
            "lamp": {"id": "lamp", "type": "device", "metadata": {"name": "Stehlampe"},
                     "identify": {"action_values": ["identify"]}},
            "led": {"id": "led", "type": "light", "owner": {"rid": "lamp", "rtype": "device"},
                    "on": {"on": False}, "dimming": {"brightness": 50},
                    "color_temperature": {"mirek": None, "mirek_valid": False,
                                          "mirek_schema": {"mirek_minimum": 153, "mirek_maximum": 500}},
                    "color": {"xy": {"x": 0.3, "y": 0.3}}},
        }
        adapter._rebuild_index()
        await adapter._publish_all()
        d = self.snapshot("philips_hue")
        topic, = d.command_topics
        light, = d.config["components"].values()
        self.assertEqual(light["supported_color_modes"], ["rgb", "color_temp"])
        self.assertEqual(d.state["color_mode"], "rgb")
        self.assertNotIn("color_temp", d.state)
        await self.command(adapter, d, topic, b'{"state":"ON","color_temp":333}')
        self.assertEqual(adapter._put_resource.await_args_list, [
            call("light", "led", {"color_temperature": {"mirek": 333}}),
            call("light", "led", {"on": {"on": True}}),
        ])
        warm = self.snapshot("philips_hue")
        self.assertEqual(warm.config, d.config)
        self.assertEqual(warm.state, {"state": "ON", "brightness": 128, "color_mode": "color_temp", "color_temp": 333})
        await self.command(adapter, warm, topic, b'{"color":{"r":0,"g":255,"b":0}}')
        green = self.snapshot("philips_hue")
        self.assertEqual(green.config, d.config)
        self.assertEqual(green.state["color_mode"], "rgb")
        self.assertNotIn("color_temp", green.state)

    async def test_hue_feedback_keeps_rgb_separate_from_dimming_and_white_mode(self):
        adapter = HueAdapter({}, self.context)
        self.addAsyncCleanup(adapter.client.aclose)
        adapter._put_resource = AsyncMock()
        adapter.resources = {
            "lamp": {"id": "lamp", "type": "device", "metadata": {"name": "Strip"}},
            "led": {"id": "led", "type": "light", "owner": {"rid": "lamp", "rtype": "device"},
                    "on": {"on": True}, "dimming": {"brightness": 50},
                    "color_temperature": {"mirek": 457, "mirek_valid": True},
                    "color": {"xy": {"x": 0.507021, "y": 0.414446}}},
        }
        adapter._rebuild_index()
        await adapter._publish_all()
        lamp = self.snapshot("philips_hue")
        topic, = lamp.command_topics
        self.assertEqual(lamp.state, {"state": "ON", "brightness": 128, "color_mode": "color_temp", "color_temp": 457})
        await self.command(adapter, lamp, topic, b'{"color":{"r":0,"g":255,"b":0},"state":"ON"}')
        await adapter._consume_sse_data('[{"type":"update","data":[{"id":"led","type":"light",'
                                        '"color":{"xy":{"x":0.172416,"y":0.746797}},'
                                        '"color_temperature":{"mirek_valid":false}}]}]')
        green = {"state": "ON", "brightness": 128, "color_mode": "rgb", "color": {"r": 0, "g": 255, "b": 0}}
        self.assertEqual(self.snapshot("philips_hue").state, green)
        await adapter._consume_sse_data('[{"type":"update","data":[{"id":"led","type":"light",'
                                        '"dimming":{"brightness":10}}]}]')
        dim = self.snapshot("philips_hue")
        self.assertEqual(dim.state, dict(green, brightness=26))
        node = self.context.publish_node.await_args.args[0]
        self.assertEqual(next(a["current_value"] for a in node["attributes"] if a["type"] == 23), 255 << 8)
        await self.command(adapter, dim, topic, b'{"color_temp":333,"state":"ON"}')
        self.assertEqual(self.snapshot("philips_hue").state,
                         {"state": "ON", "brightness": 26, "color_mode": "color_temp", "color_temp": 333})
        await self.command(adapter, dim, topic, b'{"color":{"r":255,"g":186,"b":81},"state":"ON"}')
        self.assertEqual(self.snapshot("philips_hue").state,
                         dict(green, brightness=26, color={"r": 255, "g": 186, "b": 81}))

    async def test_shelly_blu_cache_and_missing_values_are_not_new_samples(self):
        mac = "112233445566"
        self.context.load_state.return_value = {
            "blu_devices": {mac: {"name": "Flur", "template": "motion"}},
            "blu_values": {mac: {"obj:33:0": {"value": 1}, "obj:1:0": {"value": 90}}},
        }
        adapter = ShellyAdapter({}, self.context)
        await adapter._publish_known_blu()
        self.assertTrue(self.context.publish_node.await_args.args[0]["state_estimated"])
        cached = self.snapshot("shelly")
        self.assertEqual(cached.state, {})
        gateway = {"blu_components": {"d": {"mac": mac, "kind": "device"},
                                      "s": {"mac": mac, "kind": "sensor", "obj_id": 33}}}
        await adapter._handle_blu_status(gateway, "d", {"battery": 75})
        self.assertEqual(list(self.snapshot("shelly").state.values()), [75])
        await adapter._handle_blu_status(gateway, "s", {"value": 0})
        fresh = self.snapshot("shelly")
        self.assertEqual(fresh.config, cached.config)
        self.assertCountEqual(fresh.state.values(), [75, 0])

    async def test_shelly_channel_identity_drives_only_selected_physical_output(self):
        adapter = ShellyAdapter({}, self.context)
        adapter._rpc = AsyncMock()
        gateway = {"host": "shelly.invalid", "info": {"id": "relay", "gen": 2},
                   "status": {"switch:0": {"output": True, "apower": 60, "aenergy": {"total": 1250}},
                              "light:1": {"output": False, "brightness": 30}}}
        await adapter._publish_gateway(gateway)
        d = self.snapshot("shelly")
        parts = {c["platform"]: c for c in d.config["components"].values()}
        self.assertEqual(d.state["state"], "OFF")
        self.assertIn(1.25, d.state.values())  # Shelly Wh converted once to kWh
        await self.command(adapter, d, parts["light"]["command_topic"], b'{"brightness":255}')
        await self.command(adapter, d, parts["switch"]["command_topic"], b"OFF")
        self.assertEqual(adapter._rpc.await_args_list, [
            call("shelly.invalid", "Light.Set", {"id": 1, "brightness": 100}),
            call("shelly.invalid", "Light.Set", {"id": 1, "on": True}),
            call("shelly.invalid", "Switch.Set", {"id": 0, "on": False}),
        ])
        # The adapter sends RPCs, then waits for the real status update.
        self.context.publish_node.assert_awaited_once()
        gateway["status"]["light:1"].update(output=True, brightness=100)
        await adapter._publish_gateway(gateway)
        self.assertEqual(self.snapshot("shelly").state["brightness"], 255)

    async def test_zwave_current_value_for_feedback_and_target_for_writes(self):
        def value(prop, cc, current, writable):
            metadata = SimpleNamespace(type="boolean", readable=True, writeable=writable, secret=False,
                                       label=prop, unit="", min=0, max=1, states={})
            return SimpleNamespace(value_id=prop, property_=prop, command_class=cc, endpoint=0,
                                   property_key=None, property_key_name=None, metadata=metadata, value=current)

        target = value("targetValue", 37, True, True)
        values = [target, value("currentValue", 37, False, False), value("unrelated", 99, False, True)]
        node = SimpleNamespace(node_id=7, name="Schalter", ready=True, async_set_value=AsyncMock(),
                               values={v.value_id: v for v in values})
        adapter = ZWaveAdapter({}, self.context)
        await adapter._publish_node(node)
        d = self.snapshot("zwave")
        topic, = d.command_topics
        self.assertEqual(list(d.state.values()), ["OFF"])
        await self.command(adapter, d, topic, b"ON")
        node.async_set_value.assert_awaited_once_with(target, True)
