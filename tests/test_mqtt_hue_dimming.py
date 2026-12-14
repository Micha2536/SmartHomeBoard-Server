"""MQTT to Hue with the actual adapters, simulated network and real audit trail."""
import json
import tempfile
import unittest
from unittest.mock import AsyncMock, call

from modules.philips_hue.module import HueAdapter
from server.database import Database
from server.modules import ModuleContext
from server.runtime import Runtime
from tests.test_mqtt_bridge import Client, CONFIG, until


class HueDimmingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = Database(temp.name)
        self.addCleanup(self.db._connection.close)
        self.db.save_integration({"id": "hue", "module_id": "philips_hue", "name": "Hue"})
        self.runtime = Runtime(self.db, None)
        self.client = Client()
        self.bridge = self.runtime.mqtt
        self.bridge.client_factory = lambda _: self.client
        context = ModuleContext(self.runtime, "hue", "Hue")
        self.hue = self.runtime.adapters["hue"] = HueAdapter({}, context)
        self.addAsyncCleanup(self.hue.client.aclose)
        self.addAsyncCleanup(self.bridge.stop)
        self.request = self.hue._request = AsyncMock(return_value={"errors": []})
        self.hue.resources = {
            "candle": {"id": "candle", "type": "device", "metadata": {"name": "Kerze"}},
            "rgb": {"id": "rgb", "type": "light", "owner": {"rid": "candle", "rtype": "device"},
                    "on": {"on": True}, "dimming": {"brightness": 100},
                    "color": {"xy": {"x": 0.51, "y": 0.41}}},
            "ceiling": {"id": "ceiling", "type": "device", "metadata": {"name": "Deckenlampe"}},
            "white": {"id": "white", "type": "light", "owner": {"rid": "ceiling", "rtype": "device"},
                      "on": {"on": False}, "dimming": {"brightness": 100},
                      "color_temperature": {"mirek": 245, "mirek_valid": True}},
        }
        self.hue._rebuild_index()
        await self.hue._publish_all()
        self.candle, self.ceiling = ids = [context.stable_node_id(f"hue:{name}") for name in ("candle", "ceiling")]
        await self.bridge.configure(dict(CONFIG, node_ids=ids, control_node_ids=ids))
        await until(lambda: len(self.client.frames) == 4)
        self.client.frames.clear()
        self.rgb, self.white = [self.bridge.discovery(key)["subscribed_topics"][0] for key in ids]

    async def test_rgb_dim_waits_for_actual_hue_level_and_preserves_colour(self):
        initial = json.loads(self.bridge.discovery(self.candle)["state_json"])
        self.client.send(b'{"brightness":128,"state":"ON"}', self.rgb)
        await until(lambda: self.request.await_count)
        self.request.assert_awaited_once_with("PUT", "/clip/v2/resource/light/rgb", {"dimming": {"brightness": 50.1961}})
        self.assertEqual(self.hue.resources["rgb"]["dimming"]["brightness"], 100)
        self.assertFalse(self.client.frames)
        command, = self.db.command_audit(event_kind="command")
        self.assertEqual((command["attribute_name"], command["status"], command["source"], command["metadata"]),
                         ("Helligkeit", "sent", "mqtt", {"topic": self.rgb}))
        # The lamp reports a rounded value different from the requested one.
        await self.hue._consume_sse_data('[{"type":"update","data":[{"id":"rgb","dimming":{"brightness":49}}]}]')
        await until(lambda: self.client.frames)
        self.assertEqual(self.client.frames[0][1], dict(initial, brightness=125))
        command, = self.db.command_audit(event_kind="command")
        self.assertEqual((command["status"], command["observed_value"]), ("confirmed", "49"))

    async def test_switch_on_dimming_and_white_are_one_request(self):
        self.client.send(b'{"state":"ON","brightness":64,"color_temp":333}', self.white)
        await until(lambda: self.request.await_count)
        self.request.assert_awaited_once_with("PUT", "/clip/v2/resource/light/white", {
            "dimming": {"brightness": 25.098}, "on": {"on": True}, "color_temperature": {"mirek": 333}})
        self.assertEqual({row["attribute_name"] for row in self.db.command_audit(status="sent")},
                         {"Helligkeit", "An/Aus", "Farbtemperatur"})
        self.assertFalse(self.client.frames)

    async def test_direct_shb_dim_does_not_overwrite_early_bridge_feedback(self):
        async def feedback(*args):
            await self.hue._consume_sse_data('[{"type":"update","data":[{"id":"rgb",'
                                             '"dimming":{"brightness":49.8}}]}]')

        self.request.side_effect = feedback
        attrs = {a["type"]: a for a in self.db.node(self.candle)["attributes"]}
        await self.runtime.set_value(self.candle, attrs[2]["id"], 50, source="ios_app")
        self.request.assert_awaited_once_with("PUT", "/clip/v2/resource/light/rgb", {"dimming": {"brightness": 50}})
        await until(lambda: self.client.frames)
        node = self.db.node(self.candle)
        result = {a["type"]: a["current_value"] for a in node["attributes"]}
        self.assertFalse(node.get("state_estimated"))
        self.assertEqual(result[2], 49.8)
        self.assertEqual(result[23], attrs[23]["current_value"])
        self.assertEqual(self.client.frames[0][1]["brightness"], 127)

    async def test_turn_off_then_immediate_dim_keeps_on_before_hue_feedback(self):
        self.client.send(b'{"brightness":0}', self.rgb)
        self.client.send(b'{"brightness":204}', self.rgb)
        await until(lambda: self.request.await_count >= 2)
        self.assertEqual(self.request.await_args_list, [
            call("PUT", "/clip/v2/resource/light/rgb", {"on": {"on": False}}),
            call("PUT", "/clip/v2/resource/light/rgb", {"on": {"on": True}, "dimming": {"brightness": 80}}),
        ])

    async def test_fast_slider_moves_preserve_order_and_never_resend_colour(self):
        for level in (204, 128, 64, 1, 0):
            self.client.send(json.dumps({"state": "ON", "brightness": level}).encode(), self.rgb)
        await until(lambda: self.request.await_count >= 5)
        path = "/clip/v2/resource/light/rgb"
        self.assertEqual(self.request.await_args_list, [
            call("PUT", path, {"dimming": {"brightness": percent}})
            for percent in (80, 50.1961, 25.098, 0.3922)
        ] + [call("PUT", path, {"on": {"on": False}})])
        self.assertFalse(self.client.frames)

    async def test_failed_rgb_and_dim_command_does_not_retry_individual_fields(self):
        self.request.side_effect = ValueError("Bridge refused update")
        with self.assertLogs("smarthomeboard.mqtt", level="WARNING"):
            self.client.send(b'{"brightness":51,"color":{"r":0,"g":255,"b":0},"state":"ON"}', self.rgb)
            await until(lambda: self.bridge.error)
        self.request.assert_awaited_once_with("PUT", "/clip/v2/resource/light/rgb", {
            "dimming": {"brightness": 20}, "color": {"xy": {"x": 0.172416, "y": 0.746797}}})
        self.assertEqual({row["attribute_name"] for row in self.db.command_audit(status="failed")},
                         {"Helligkeit", "Farbe"})
        self.assertFalse(self.runtime.pending_commands)
        self.assertFalse(self.client.frames)
