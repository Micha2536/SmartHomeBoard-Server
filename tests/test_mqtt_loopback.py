"""Optional transport regression: SHB_TEST_MQTT_LOOPBACK=1 and amqtt==0.11.3."""
import asyncio
import json
import os
import tempfile
import unittest
from unittest.mock import AsyncMock, call

from server.database import Database
from server.runtime import Runtime


@unittest.skipUnless(os.getenv("SHB_TEST_MQTT_LOOPBACK") == "1", "requires temporary local broker")
class MQTTTransportTests(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    async def broker(port):
        from amqtt.broker import Broker

        instance = Broker({
            "listeners": {"default": {"type": "tcp", "bind": f"127.0.0.1:{port}"}},
            "plugins": {"amqtt.plugins.authentication.AnonymousAuthPlugin": {"allow_anonymous": True}},
        })
        await instance.start()
        return instance

    async def receive(self, client, topic, *, previous_config=None):
        message = await asyncio.wait_for(anext(client.messages), timeout=5)
        # amqtt 0.11.3 can replay a previous observer's retained config
        # at connect. Never ignore live traffic or an unexpected state.
        if previous_config and message.retain and str(message.topic) == previous_config:
            message = await asyncio.wait_for(anext(client.messages), timeout=5)
        self.assertEqual(topic, str(message.topic))
        self.assertEqual(0, message.qos)
        return message

    async def test_hue_rgb_candle_dims_once_and_reports_only_hue_feedback(self):
        import aiomqtt
        from modules.philips_hue.module import HueAdapter
        from server.modules import ModuleContext

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        db = Database(folder.name)
        self.addCleanup(db._connection.close)
        runtime = Runtime(db, None)
        db.save_integration({"id": "hue", "module_id": "philips_hue", "name": "Hue"})
        context = ModuleContext(runtime, "hue", "Hue")
        adapter = runtime.adapters["hue"] = HueAdapter({}, context)
        self.addAsyncCleanup(adapter.client.aclose)
        requested = asyncio.Event()

        async def acknowledge(*args):
            requested.set()
            return {"errors": [], "data": [{"rid": "bulb", "rtype": "light"}]}

        adapter._request = AsyncMock(side_effect=acknowledge)
        adapter.resources = {
            "candle": {"id": "candle", "type": "device", "metadata": {"name": "LED Kerzen"}},
            "bulb": {"id": "bulb", "type": "light", "owner": {"rid": "candle", "rtype": "device"},
                     "on": {"on": True}, "dimming": {"brightness": 100}, "color": {"xy": {"x": 0.5, "y": 0.4}}},
        }
        adapter._rebuild_index()
        await adapter._publish_all()
        key = context.stable_node_id("hue:candle")
        instance = await self.broker(0)
        self.addAsyncCleanup(instance.shutdown)
        self.addAsyncCleanup(runtime.mqtt.stop)
        port = instance._servers["default"].instance.sockets[0].getsockname()[1]
        discovery = f"homeassistant/device/shb_local_{key}/config"
        state = f"shb/local/{key}/state"
        async with aiomqtt.Client("127.0.0.1", port) as observer:
            await observer.subscribe(discovery)
            await observer.subscribe(state)
            await runtime.mqtt.configure({"enabled": True, "host": "127.0.0.1", "port": port,
                                          "publisher_id": "local", "node_ids": [key], "control_node_ids": [key]})
            light = json.loads((await self.receive(observer, discovery)).payload)["components"]["licht"]
            self.assertEqual(["rgb"], light["supported_color_modes"])
            before = json.loads((await self.receive(observer, state)).payload)
            self.assertEqual(("ON", 255, "rgb"), (before["state"], before["brightness"], before["color_mode"]))
            await observer.publish(light["command_topic"], b'{"brightness":128,"state":"ON"}', retain=False)
            await asyncio.wait_for(requested.wait(), timeout=5)
            self.assertEqual(100, adapter.resources["bulb"]["dimming"]["brightness"])
            self.assertEqual(before, json.loads(runtime.mqtt.discovery(key)["state_json"]))
            self.assertEqual(0, len(observer.messages))
            # The lamp's measured level, rather than the command's requested
            # value, must appear in the first MQTT response. RGB stays fixed.
            await adapter._consume_sse_data('[{"type":"update","data":[{"id":"bulb","type":"light",'
                                            '"dimming":{"brightness":49.8}}]}]')
            self.assertEqual(dict(before, brightness=127), json.loads((await self.receive(observer, state)).payload))
            adapter._request.assert_awaited_once_with("PUT", "/clip/v2/resource/light/bulb",
                                                      {"dimming": {"brightness": 50.1961}})
            requested.clear()
            adapter._request.reset_mock()
            await observer.publish(light["command_topic"], b'{"brightness":0,"state":"ON"}', retain=False)
            await asyncio.wait_for(requested.wait(), timeout=5)
            adapter._request.assert_awaited_once_with("PUT", "/clip/v2/resource/light/bulb", {"on": {"on": False}})
            await adapter._consume_sse_data('[{"type":"update","data":[{"id":"bulb","type":"light",'
                                            '"on":{"on":false}}]}]')
            off = json.loads((await self.receive(observer, state)).payload)
            self.assertEqual(dict(before, state="OFF", brightness=127), off)

    async def test_real_broker_restart_and_command_feedback(self):
        import aiomqtt

        broker, receive = self.broker, self.receive

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        db = Database(folder.name)
        self.addCleanup(db._connection.close)
        runtime = Runtime(db, None)
        db.save_integration({"id": "test", "module_id": "shelly", "name": "Test"})
        runtime.adapters["test"] = AsyncMock()
        async def sensor(value):
            await runtime.publish_node("test", {"id": 42, "name": "Schalter", "state": 1,
                "attributes": [{"id": 7, "name": "Relais", "current_value": value, "type": 1, "editable": True},
                               {"id": 8, "name": "Gesperrt", "current_value": 0, "type": 1, "editable": True}]})
        await sensor(0)
        instance = await broker(0)
        port = instance._servers["default"].instance.sockets[0].getsockname()[1]
        config = {"enabled": True, "host": "127.0.0.1", "port": port, "publisher_id": "local",
                  "node_ids": [42], "control_node_ids": [42], "attribute_ids": {"42": [7]}}
        discovery = "homeassistant/device/shb_local_42/config"
        state = "shb/local/42/state"
        command = "shb/local/42/a7/set"
        try:
            for iteration in range(2):
                async with aiomqtt.Client("127.0.0.1", port) as observer:
                    await observer.subscribe(discovery)
                    await observer.subscribe(state)
                    if iteration == 0:
                        # Simulate a stale message present before SHB subscribes.
                        await observer.publish(command, b"ON", retain=True)
                        await runtime.mqtt.configure(config)
                    config_msg = await receive(observer, discovery)
                    self.assertEqual({"a7"}, set(json.loads(config_msg.payload)["components"]))
                    self.assertEqual(command, json.loads(config_msg.payload)["components"]["a7"]["command_topic"])
                    msg = await receive(observer, state)
                    self.assertFalse(msg.retain)
                    self.assertEqual({"a7": ("ON" if iteration else "OFF")}, json.loads(msg.payload))
                    self.assertEqual(iteration, runtime.adapters["test"].set_value.await_count)
                    async with aiomqtt.Client("127.0.0.1", port) as late:
                        await late.subscribe(discovery)
                        self.assertTrue((await receive(late, discovery)).retain)
                    await observer.publish("shb/local/42/a8/set", b"ON", retain=False)
                    await observer.publish(command, b"OFF" if iteration else b"ON", retain=False)
                    for _ in range(100):
                        if runtime.adapters["test"].set_value.await_count > iteration:
                            break
                        await asyncio.sleep(.01)
                    runtime.adapters["test"].set_value.assert_awaited_with(42, 7, 1 - iteration)
                    await asyncio.sleep(.05)
                    self.assertEqual(iteration + 1, runtime.adapters["test"].set_value.await_count)
                    self.assertEqual(0, len(observer.messages))
                    await sensor(1 - iteration)
                    reply = await receive(observer, state)
                    self.assertEqual({"a7": ("OFF" if iteration else "ON")}, json.loads(reply.payload))
                if not iteration:
                    await instance.shutdown()
                    instance = await broker(port)
            self.assertTrue(runtime.mqtt.connected)

            # Switch to an unrestricted blind. Battery voltage stays local.
            db.save_integration({"id": "blinds", "module_id": "motionblinds", "name": "MotionBlinds"})
            runtime.adapters["blinds"] = AsyncMock()

            async def motor(percent):
                await runtime.publish_node("blinds", {"id": 43, "name": "Rollo", "state": 1,
                    "attributes": [
                        {"id": 11, "name": "Position", "type": 15, "unit": "%", "editable": True,
                         "current_value": percent, "minimum": 0, "maximum": 100},
                        {"id": 12, "name": "Richtung", "type": 135, "editable": True,
                         "current_value": 2, "minimum": 0, "maximum": 2},
                        {"id": 13, "name": "Batteriespannung", "type": 195, "unit": "V",
                         "current_value": 12.59},
                    ]})

            await motor(0)
            row = next(d for d in runtime.mqtt.snapshot()["devices"] if d["id"] == 43)
            drive_ids = [a["id"] for a in row["attributes"] if a["drive"]]
            self.assertCountEqual([11, 12], drive_ids)
            self.assertEqual(len(row["attributes"]), 2)
            previous_config = discovery
            discovery = "homeassistant/device/shb_local_43/config"
            state = "shb/local/43/state"
            async with aiomqtt.Client("127.0.0.1", port) as observer:
                await observer.subscribe(discovery)
                await observer.subscribe(state)
                await runtime.mqtt.configure(dict(config, node_ids=[43], control_node_ids=[43], attribute_ids={}))
                cfg = json.loads((await receive(observer, discovery, previous_config=previous_config)).payload)
                self.assertEqual(["antrieb"], list(cfg["components"]))
                drive = cfg["components"]["antrieb"]
                self.assertEqual(("cover", "shutter"), (drive["platform"], drive["device_class"]))
                self.assertEqual({"state": "open", "position": 100},
                                 json.loads((await receive(observer, state)).payload))
                await observer.publish(drive["set_position_topic"], b"30.0", retain=False)
                setter = runtime.adapters["blinds"].set_value
                for _ in range(100):
                    if setter.await_count:
                        break
                    await asyncio.sleep(.01)
                setter.assert_awaited_once_with(43, 11, 70)
                self.assertEqual(0, len(observer.messages))
                await motor(70)
                self.assertEqual({"state": "stopped", "position": 30},
                                 json.loads((await receive(observer, state)).payload))
                info = await runtime.mqtt.republish(43)
                self.assertEqual("published", info["source"])
                self.assertEqual(discovery, info["config_topic"])
                self.assertEqual(info["config_json"].encode(), (await receive(observer, discovery)).payload)
                self.assertEqual(info["state_json"].encode(), (await receive(observer, state)).payload)
                self.assertEqual(cfg, json.loads(info["config_json"]))
                self.assertCountEqual([drive["command_topic"], drive["set_position_topic"]], info["subscribed_topics"])
                # The delayed state must reflect a newer report, never a cached
                # snapshot taken when the user requested the resend.
                await motor(80)
                for _ in range(2):
                    report = await receive(observer, state)
                    self.assertFalse(report.retain)
                    self.assertEqual({"state": "stopped", "position": 20}, json.loads(report.payload))
                setter.assert_awaited_once_with(43, 11, 70)

                db.save_integration({"id": "hue", "module_id": "philips_hue", "name": "Hue"})
                runtime.adapters["hue"] = AsyncMock()

                async def stripe(reachable, *, on=0, brightness=50, rgb=0xFF8040, kelvin=None):
                    await runtime.publish_node("hue", {
                        "id": 44, "name": "Stripe", "state": 1, "attributes": [
                            {"id": 21, "name": "An/Aus", "type": 1, "editable": True, "current_value": on},
                            {"id": 23, "name": "Helligkeit", "type": 2, "unit": "%", "editable": True,
                             "current_value": brightness, "minimum": 0, "maximum": 100},
                            {"id": 24, "name": "Farbtemperatur", "type": 42, "unit": "K", "editable": True,
                             "current_value": kelvin, "color_active": kelvin is not None, "minimum": 2000, "maximum": 6536},
                            {"id": 25, "name": "Farbe", "type": 23, "editable": True, "current_value": rgb},
                            {"id": 22, "name": "Verbindung", "type": 222, "unit": "text",
                             "current_value": int(reachable)}]})

                await stripe(False)
                await runtime.mqtt.configure(dict(config, node_ids=[42, 43], control_node_ids=[42, 43]))
                light_config = "homeassistant/device/shb_local_44/config"
                light_state = "shb/local/44/state"
                await observer.subscribe(light_config)
                await observer.subscribe(light_state)
                await runtime.mqtt.configure(dict(config, node_ids=[42, 43, 44], control_node_ids=[42, 43, 44]))
                discovered = await receive(observer, light_config)
                components = json.loads(discovered.payload)["components"]
                self.assertEqual(["licht"], list(components))
                light = components["licht"]
                self.assertEqual(("light", "json", "shb_local_44_a21"),
                                 (light["platform"], light["schema"], light["unique_id"]))
                self.assertEqual(light_state, light["state_topic"])
                self.assertEqual("shb/local/44/a21/set", light["command_topic"])
                self.assertEqual(["rgb", "color_temp"], light["supported_color_modes"])
                self.assertTrue(light["brightness"])
                self.assertEqual(255, light["brightness_scale"])
                self.assertEqual(3, runtime.mqtt.snapshot()["published_count"])
                self.assertFalse(runtime.mqtt.snapshot()["publication"]["44"]["online"])
                self.assertIsNone(runtime.mqtt.discovery(44)["state_json"])
                await stripe(True)
                self.assertEqual(discovered.payload, (await receive(observer, light_config)).payload)
                self.assertEqual({"state": "OFF", "brightness": 128, "color_mode": "rgb",
                                  "color": {"r": 255, "g": 128, "b": 64}},
                                 json.loads((await receive(observer, light_state)).payload))
                setter = runtime.adapters["hue"].set_value
                setter.assert_not_awaited()

                async def light_command(payload, expected):
                    setter.reset_mock()
                    await observer.publish(light["command_topic"], json.dumps(payload), retain=False)
                    for _ in range(100):
                        if setter.await_count >= len(expected):
                            break
                        await asyncio.sleep(.01)
                    self.assertEqual(expected, setter.await_args_list)
                    self.assertEqual(0, len(observer.messages))

                rgb = {"state": "ON", "brightness": 204, "color_mode": "rgb", "color": {"r": 16, "g": 32, "b": 48}}
                await light_command(rgb, [call(44, 23, 80), call(44, 25, 0x102030), call(44, 21, 1)])
                await stripe(True, on=1, brightness=80, rgb=0x102030)
                self.assertEqual(rgb, json.loads((await receive(observer, light_state)).payload))
                await light_command({"color_temp": 250}, [call(44, 24, 4000), call(44, 21, 1)])
                await stripe(True, on=1, brightness=80, kelvin=4000)
                self.assertEqual({"state": "ON", "brightness": 204, "color_mode": "color_temp", "color_temp": 250},
                                 json.loads((await receive(observer, light_state)).payload))

                # Revoking control keeps the strip a single light. Neither the
                # old /set nor the non-subscribed /readonly may cause writes.
                setter.reset_mock()
                await runtime.mqtt.configure(dict(config, node_ids=[44], control_node_ids=[], attribute_ids={}))
                read = json.loads((await receive(observer, light_config)).payload)
                self.assertEqual({"licht": dict(light, command_topic="shb/local/44/a21/readonly")}, read["components"])
                self.assertEqual(250, json.loads((await receive(observer, light_state)).payload)["color_temp"])
                self.assertEqual([], runtime.mqtt.discovery(44)["subscribed_topics"])
                for topic in (read["components"]["licht"]["command_topic"], light["command_topic"]):
                    await observer.publish(topic, b'{"state":"OFF"}', retain=False)
                await runtime.mqtt.republish(44)
                self.assertEqual(read, json.loads((await receive(observer, light_config)).payload))
                self.assertEqual("ON", json.loads((await receive(observer, light_state)).payload)["state"])
                setter.assert_not_awaited()
        finally:
            await runtime.mqtt.stop()
            await asyncio.wait_for(instance.shutdown(), timeout=5)
