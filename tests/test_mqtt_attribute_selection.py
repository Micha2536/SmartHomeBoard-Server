"""MQTT attribute grants at the runtime boundary, with an in-memory client."""
import tempfile
import unittest
from unittest.mock import AsyncMock

from server.database import Database
from server.runtime import Runtime
from tests.test_mqtt_bridge import COMMAND, CONFIG, Client, relay, until


def dual_relay(*, power=12, extra_channel=False):
    attrs = [
        {"id": 101, "type": 1, "name": "Kanal A", "editable": True, "current_value": 0},
        {"id": 102, "type": 1, "name": "Kanal B", "editable": True, "current_value": 1},
        {"id": 103, "type": 3, "name": "Leistung", "unit": "W", "current_value": power},
        {"id": 199, "type": 40, "name": "Taster", "unit": "text", "current_value": 1},
    ]
    if extra_channel:
        attrs.append({"id": 104, "type": 1, "name": "Kanal C", "editable": True, "current_value": 0})
    return relay(attributes=attrs)


class AttributeSelectionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Database(folder.name)
        self.addCleanup(self.db._connection.close)
        self.db.save_integration({"id": "s", "module_id": "shelly", "name": "Shelly"})
        self.runtime = self.new_runtime()
        await self.runtime.publish_node("s", dual_relay())
        self.bridge = self.runtime.mqtt

    def new_runtime(self):
        runtime = Runtime(self.db, None)
        runtime.adapters["s"] = AsyncMock()
        runtime.mqtt.client_factory = lambda _: self.client
        self.addAsyncCleanup(runtime.mqtt.stop)
        return runtime

    async def connect(self, payload):
        self.client = Client()
        status = await self.bridge.configure(payload)
        await until(lambda: any(t.endswith("/state") for t, *_ in self.client.frames))
        return status

    async def test_only_selected_attributes_have_discovery_values_and_command_routes(self):
        status = await self.connect(dict(CONFIG, attribute_ids={"10": [101, 103]}))
        # Hidden but supported attributes must stay available for re-selection.
        attrs = status["devices"][0]["attributes"]
        self.assertCountEqual([(a["id"], a["name"], a["unit"], a["controllable"]) for a in attrs],
                              [(101, "Kanal A", "", True), (102, "Kanal B", "", True),
                               (103, "Leistung", "W", False)])
        discovery, state = self.client.frames
        self.assertEqual(discovery[0], "homeassistant/device/shb_test_10/config")
        self.assertTrue(discovery[3])
        self.assertEqual(set(discovery[1]["components"]), {"a101", "a103"})
        self.assertEqual(state[1], {"a101": "OFF", "a103": 12})
        self.assertEqual(self.client.topics, {COMMAND})
        self.client.send(topic="shb/test/10/a102/set", payload=b"OFF")
        self.client.send(topic=COMMAND, payload=b"ON")
        adapter = self.runtime.adapters["s"]
        await until(lambda: adapter.set_value.await_count)
        adapter.set_value.assert_awaited_once_with(10, 101, 1)

        await self.runtime.publish_node("s", dual_relay(power=17, extra_channel=True))
        await until(lambda: self.client.frames[-1][1].get("a103") == 17)
        self.assertEqual(self.client.frames[-1][1], {"a101": "OFF", "a103": 17})
        self.assertEqual(self.client.topics, {COMMAND})
        self.assertEqual([frame for frame in self.client.frames if frame[0].endswith("/config")], [discovery])

    async def test_restart_and_legacy_save_preserve_filter_until_explicit_reset(self):
        filters = {"10": [102]}
        await self.connect(dict(CONFIG, attribute_ids=filters))
        await self.bridge.stop()
        self.runtime = self.new_runtime()
        self.bridge = self.runtime.mqtt
        self.client = Client()
        self.bridge.start()
        self.assertEqual(self.bridge.snapshot()["configuration"]["attribute_ids"], filters)
        await self.runtime.publish_node("s", dual_relay(extra_channel=True))
        await until(lambda: any(t.endswith("/state") for t, *_ in self.client.frames))
        self.assertEqual(self.client.frames[-1][1], {"a102": "ON"})
        self.assertEqual(self.client.topics, {"shb/test/10/a102/set"})
        legacy = {key: value for key, value in CONFIG.items() if key != "attribute_ids"}
        status = await self.connect(legacy)
        self.assertEqual(status["configuration"]["attribute_ids"], filters)
        self.assertEqual(self.client.frames[-1][1], {"a102": "ON"})
        self.assertEqual(self.client.topics, {"shb/test/10/a102/set"})

        status = await self.connect(dict(CONFIG, attribute_ids={}))
        self.assertEqual(status["configuration"]["attribute_ids"], {})
        self.assertEqual(self.client.frames[-1][1], {"a101": "OFF", "a102": "ON", "a103": 12, "a104": "OFF"})
        self.assertEqual(self.client.topics, {COMMAND, "shb/test/10/a102/set", "shb/test/10/a104/set"})

    async def test_read_only_filter_does_not_affect_another_device(self):
        await self.runtime.publish_node("s", relay(20))
        await self.connect(dict(CONFIG, node_ids=[10, 20], control_node_ids=[20], attribute_ids={"10": [103]}))
        await until(lambda: sum(t.endswith("/state") for t, *_ in self.client.frames) == 2)
        states = {t: body for t, body, *_ in self.client.frames if t.endswith("/state")}
        self.assertEqual(states, {"shb/test/10/state": {"a103": 12}, "shb/test/20/state": {"a201": "OFF"}})
        self.assertEqual(self.client.topics, {"shb/test/20/a201/set"})

    async def test_invalid_selection_rejected_without_overwriting_saved_grants(self):
        await self.runtime.publish_node("s", relay(20))
        saved = dict(CONFIG, enabled=False, attribute_ids={"10": [101]})
        await self.bridge.configure(saved)
        for invalid in (None, [], {"10": []}, {"10": [True]}, {"10": ["101"]}, {"10": [0]},
                        {"10": [101, 999]}, {"10": [199]}, {"10": [201]}, {"20": [201]}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                await self.bridge.configure(dict(saved, attribute_ids=invalid))
        self.assertEqual(self.bridge.snapshot()["configuration"], saved)
        self.assertEqual(self.new_runtime().mqtt.snapshot()["configuration"], saved)

    async def test_temporarily_missing_attribute_can_be_preserved_but_not_replaced_by_unknown_id(self):
        saved = dict(CONFIG, enabled=False, attribute_ids={"10": [101, 103]})
        await self.bridge.configure(saved)
        await self.runtime.publish_node("s", relay())
        status = await self.bridge.configure(saved)
        self.assertEqual(status["configuration"]["attribute_ids"], saved["attribute_ids"])
        with self.assertRaises(ValueError):
            await self.bridge.configure(dict(saved, attribute_ids={"10": [101, 999]}))

    async def test_legacy_cover_selection_never_exports_motor_voltage_or_widens_access(self):
        self.db.save_integration({"id": "m", "module_id": "motionblinds", "name": "Motor"})
        await self.runtime.publish_node("m", {
            "id": 43, "name": "Roller", "state": 1,
            "attributes": [
                {"id": 11, "name": "Position", "type": 15, "unit": "%", "editable": True,
                 "current_value": 50, "minimum": 0, "maximum": 100},
                {"id": 12, "name": "Richtung", "type": 135, "editable": True, "current_value": 2},
                {"id": 13, "name": "Batteriespannung", "type": 195, "unit": "V", "current_value": 12.59},
            ]})
        for selected in ([11, 12, 13], [11, 13], [13]):
            legacy = dict(CONFIG, node_ids=[43], control_node_ids=[43], attribute_ids={"43": selected})
            self.db.set_setting("homee_mqtt", {"configuration": legacy, "owners": {"43": ["m", "motionblinds"]}})
            fresh = self.new_runtime().mqtt
            status = fresh.snapshot()
            row = next(d for d in status["devices"] if d["id"] == 43)
            self.assertEqual([11, 12], [a["id"] for a in row["attributes"]])
            self.assertEqual(12.59, self.db.node(43)["attributes"][2]["current_value"])
            if selected == [13]:
                with self.assertRaises(ValueError):
                    fresh.discovery(43)
            else:
                self.assertEqual(selected[:-1], status["configuration"]["attribute_ids"]["43"])
                preview = fresh.discovery(43)["config_json"]
                self.assertNotIn("voltage", preview)
                self.assertEqual(12 in selected, '"command_topic"' in preview)
