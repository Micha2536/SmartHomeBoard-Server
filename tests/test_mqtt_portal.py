import unittest
from unittest.mock import AsyncMock

import httpx
from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from fastapi.testclient import TestClient

from server.mqtt_portal import install_mqtt_portal
from server.setup_portal import command_audit_page


class MQTTPortalTests(unittest.TestCase):
    def setUp(self):
        def authenticated(request, token):
            return token == "secret" or request.cookies.get("session") == "verified"

        def response(content, status_code=200, authenticate=False):
            result = HTMLResponse(content, status_code=status_code)
            if authenticate:
                result.set_cookie("session", "verified", path="/setup")
            return result

        self.status = {
            "configuration": {"enabled": True, "host": "homee.local", "port": 1883,
                              "publisher_id": "test", "node_ids": [11, 33], "control_node_ids": [33]},
            "connected": True, "status": "Verbunden", "error": None, "published_count": 1,
            "devices": [
                {"id": 11, "name": 'Licht<script>', "module_id": "hue", "integration_name": "Hue",
                 "online": True, "components": ["An/Aus", "Helligkeit"], "controllable": True,
                 "attributes": [
                     {"id": 1101, "name": 'An/Aus<script>', "unit": "", "controllable": True},
                     {"id": 1102, "name": "Helligkeit", "unit": "%", "controllable": True},
                 ]},
                {"id": 22, "name": "Sensor", "module_id": "shelly", "integration_name": "<Keller>",
                 "online": False, "components": ["Temperatur"], "controllable": False,
                 "attributes": [{"id": 170000001244, "name": "Temperatur", "unit": "°C<", "controllable": False}]},
            ],
        }
        self.form = {"action": "save", "host": "homee.local", "port": "1883", "publisher_id": "test",
                     "device_11": "control", "device_22": "read", "device_33": "off"}
        self.api = AsyncMock(return_value=self.status)
        app = FastAPI()
        install_mqtt_portal(app, self.api, authenticated, response)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def login(self):
        result = self.client.post("/setup/mqtt", data={"current_token": "secret"}, follow_redirects=False)
        self.assertEqual(303, result.status_code)
        self.assertEqual("/setup/mqtt", result.headers["location"])
        self.assertNotIn("secret", result.text)

    def test_authentication_and_origin_checked_before_accessing_api(self):
        login = self.client.get("/setup/mqtt")
        self.assertIn('type="password"', login.text)
        self.assertNotIn("homee.local", login.text)
        result = self.client.post("/setup/mqtt", data=dict(self.form, current_token="wrong"))
        self.assertEqual(403, result.status_code)
        self.login()
        result = self.client.post("/setup/mqtt", data=self.form, headers={"Origin": "http://foreign.local"})
        self.assertEqual(403, result.status_code)
        self.api.assert_not_awaited()

    def test_get_includes_missing_selection_and_escapes_labels(self):
        self.login()
        result = self.client.get("/setup/mqtt")
        self.assertEqual(200, result.status_code)
        self.api.assert_awaited_once_with("api/v1/mqtt", method="GET")
        self.assertIn('class="active" href="/setup/mqtt"', result.text)
        self.assertIn("Licht&lt;script&gt;", result.text)
        self.assertIn("&lt;Keller&gt;", result.text)
        self.assertIn('value="read" selected', result.text)
        sensor = result.text.split('name="device_22"')[1].split('</select>')[0]
        self.assertNotIn("control", sensor)
        missing = result.text.split('name="device_33"')[1].split('</select>')[0]
        self.assertIn('value="control" selected', missing)
        self.assertIn('value="off"', missing)

    def test_update_only_passes_configuration_and_honors_opt_in(self):
        self.login()
        result = self.client.post("/setup/mqtt", data=self.form, headers={"Origin": "http://testserver"},
                                  follow_redirects=False)
        self.assertEqual(303, result.status_code)
        self.api.assert_awaited_once_with("api/v1/mqtt", {
            "enabled": False, "host": "homee.local", "port": 1883, "publisher_id": "test",
            "node_ids": [11, 22], "control_node_ids": [11],
        }, method="PUT")
        self.assertIn('value="mqtt"', command_audit_page("test", []))

    def test_attribute_picker_includes_missing_ids_and_escapes_text(self):
        self.login()
        self.status["configuration"]["attribute_ids"] = {"11": [1101, 1199], "33": [3399]}
        result = self.client.get("/setup/mqtt")
        self.assertIn('name="attribute_selection" value="1"', result.text)
        self.assertIn("An/Aus&lt;script&gt;", result.text)
        self.assertIn("°C&lt; · ID 170000001244", result.text)
        self.assertIn('name="attribute_ids_11" value="1101" checked', result.text)
        self.assertIn('name="attribute_ids_11" value="1102">', result.text)
        self.assertIn('name="attribute_ids_11" value="1199" checked', result.text)
        self.assertIn('name="attribute_ids_33" value="3399" checked', result.text)
        self.assertIn('name="all_attributes_11" value="1">', result.text)
        self.assertIn('name="all_attributes_22" value="1" checked', result.text)
        self.assertIn('class="mqtt-count">2 von 3', result.text)
        self.assertIn("Derzeit nicht verfügbar", result.text)

    def test_attribute_filters_preserve_offline_choices_and_drop_unshared_devices(self):
        self.login()
        form = dict(self.form, attribute_selection="1", device_33="control", device_22="off",
                    attribute_count_11="3", attribute_ids_11=["1101", "1199"],
                    attribute_count_33="1", attribute_ids_33="3399",
                    attribute_ids_22="170000001244")
        result = self.client.post("/setup/mqtt", data=form, follow_redirects=False)
        self.assertEqual(303, result.status_code)
        self.assertEqual({"11": [1101, 1199], "33": [3399]}, self.api.await_args.args[1]["attribute_ids"])

    def test_drive_preset_only_for_covers_with_extra_attributes_and_preserves_grant(self):
        self.login()
        attrs = [{"id": 1101, "name": "Position", "unit": "%", "drive": True},
                 {"id": 1102, "name": "Richtung", "drive": True}]
        self.status["devices"][0].update(name="Rollo", attributes=attrs, components=["Rollladen"])
        page = self.client.get("/setup/mqtt").text
        self.assertNotIn("Nur Antrieb", page)
        self.assertIn("Batteriespannung nicht über MQTT", page)
        attrs.append({"id": 1103, "name": "Leistung", "unit": "W", "drive": False})
        page = self.client.get("/setup/mqtt").text
        self.assertEqual(page.count('data-preset="drive">Nur Antrieb'), 1)
        self.assertIn("falsche Profil", page)
        self.assertIn('data-drive name="attribute_ids_11" value="1101"', page)
        self.assertIn('data-drive name="attribute_ids_11" value="1102"', page)
        self.assertNotIn('data-drive name="attribute_ids_11" value="1103"', page)
        self.assertIn("Attribut oder ID suchen", page)
        self.assertIn("details[open]", page)
        for mode, control in (("read", []), ("control", [11])):
            form = dict(self.form, attribute_selection="1", device_11=mode, device_22="off",
                        attribute_count_11="3", attribute_ids_11=["1101", "1102"])
            result = self.client.post("/setup/mqtt", data=form, follow_redirects=False)
            self.assertEqual(303, result.status_code)
            self.assertEqual({"11": [1101, 1102]}, self.api.await_args.args[1]["attribute_ids"])
            self.assertEqual(control, self.api.await_args.args[1]["control_node_ids"])

    def test_rgb_profiles_require_a_dedicated_light_and_explicit_control(self):
        self.login()
        lamp = self.status["devices"][0]
        lamp.update(module_id="philips_hue", components=["Licht"], attributes=[
            {"id": 1101, "name": "An/Aus", "light_role": "state"},
            {"id": 1102, "name": "Helligkeit", "light_role": "brightness"},
            {"id": 1103, "name": "Farbe", "light_role": "rgb"},
        ])
        page = self.client.get("/setup/mqtt").text
        self.assertIn('data-preset="rgb">RGB-Licht steuern', page)
        self.assertNotIn('data-preset="rgb-ct"', page)
        self.assertIn('value="read" selected', page)
        self.assertIn('class="mqtt-light" aria-live="polite"', page)
        lamp["attributes"].append({"id": 1104, "name": "Farbtemperatur", "light_role": "color_temp"})
        page = self.client.get("/setup/mqtt").text
        self.assertIn('data-preset="rgb-ct">RGB-Licht mit Farbtemperatur steuern', page)
        self.assertIn('data-light="color_temp" name="attribute_ids_11" value="1104"', page)
        for mode, control in (("read", []), ("control", [11])):
            form = dict(self.form, attribute_selection="1", device_11=mode, device_22="off",
                        attribute_count_11="4", attribute_ids_11=["1101", "1102", "1103"])
            result = self.client.post("/setup/mqtt", data=form, follow_redirects=False)
            self.assertEqual(303, result.status_code)
            self.assertEqual({"11": [1101, 1102, 1103]}, self.api.await_args.args[1]["attribute_ids"])
            self.assertEqual(control, self.api.await_args.args[1]["control_node_ids"])
        lamp["attributes"].append({"id": 1105, "name": "Relais", "controllable": True})
        self.assertNotIn('data-preset="rgb"', self.client.get("/setup/mqtt").text)

    def test_clear_preset_is_available_only_for_large_attribute_lists(self):
        self.login()
        attrs = [{"id": 1100 + i, "name": f"Wert {i}"} for i in range(5)]
        self.status["devices"][0]["attributes"] = attrs
        self.assertNotIn("Auswahl leeren", self.client.get("/setup/mqtt").text)
        attrs.append({"id": 1105, "name": "Wert 6"})
        page = self.client.get("/setup/mqtt").text
        self.assertEqual(page.count("Auswahl leeren"), 1)
        self.assertNotIn("Nur Antrieb", page)

    def test_all_current_attributes_can_be_distinct_from_all_future_attributes(self):
        self.login()
        form = dict(self.form, attribute_selection="1",
                    attribute_count_11="2", attribute_ids_11=["1101", "1102"], all_attributes_11="1",
                    attribute_count_22="1", attribute_ids_22="170000001244")
        result = self.client.post("/setup/mqtt", data=form, follow_redirects=False)
        self.assertEqual(303, result.status_code)
        self.assertEqual({"22": [170000001244]}, self.api.await_args.args[1]["attribute_ids"])
        # Without JavaScript a partial selection must still take precedence over "all".
        result = self.client.post("/setup/mqtt", data=dict(form, attribute_ids_11="1101", all_attributes_22="1"),
                                  follow_redirects=False)
        self.assertEqual(303, result.status_code)
        self.assertEqual({"11": [1101]}, self.api.await_args.args[1]["attribute_ids"])

    def test_empty_selection_fails_closed_and_api_error_preserves_filter(self):
        self.login()
        form = dict(self.form, attribute_selection="1", device_22="off", attribute_count_11="2")
        result = self.client.post("/setup/mqtt", data=form)
        self.assertEqual(400, result.status_code)
        self.api.assert_not_awaited()
        self.api.side_effect = [ValueError("Ungültige Adresse"), self.status]
        result = self.client.post("/setup/mqtt", data=dict(form, attribute_ids_11="1102"))
        self.assertEqual(400, result.status_code)
        self.assertIn('name="attribute_ids_11" value="1101">', result.text)
        self.assertIn('name="attribute_ids_11" value="1102" checked', result.text)
        self.assertIn('name="all_attributes_11" value="1">', result.text)

    def test_status_refresh_does_not_replace_the_form_or_expose_configuration(self):
        self.login()
        result = self.client.get("/setup/mqtt?status=1")
        self.assertEqual({"connected": True, "status": "Verbunden", "error": None, "published_count": 1,
                          "shared_count": 2, "reachable_count": None, "publication": {}},
                         result.json())
        self.api.assert_awaited_once_with("api/v1/mqtt", method="GET")
        page = self.client.get("/setup/mqtt").text
        self.assertIn('id="mqtt-online">–</span>', page)
        self.assertIn("Einzelstatus nicht verfügbar", page)

    def test_sent_offline_lamp_is_counted_separately_and_status_never_exposes_payloads(self):
        self.login()
        self.status["configuration"]["node_ids"] = [11, 22, 33]
        self.status["published_count"] = 3
        self.status["publication"] = {
            "11": {"online": True, "published": True, "message": "Discovery gesendet · Online"},
            "22": {"online": False, "published": True,
                   "message": "Discovery gesendet · Hue meldet nicht erreichbar <script>",
                   "config_json": "private-data"},
            "33": {"online": True, "published": True, "message": "Discovery gesendet · Online"},
            "99": {"online": True, "published": True, "message": "private-data"},
        }
        html = self.client.get("/setup/mqtt?saved=1").text
        self.assertIn('Freigegeben · <span id="mqtt-shared">3</span>', html)
        self.assertIn('Discovery gesendet · <span id="mqtt-count">3</span>', html)
        self.assertIn('Erreichbar · <span id="mqtt-online">2</span>', html)
        self.assertIn('data-publication="22">Discovery gesendet · Hue meldet nicht erreichbar &lt;script&gt;', html)
        self.assertIn("setTimeout(() => refreshMQTT(1)", html)
        self.assertIn("attempt < 4", html)
        self.assertNotIn("setTimeout(() => refreshMQTT(1)", self.client.get("/setup/mqtt").text)
        self.status["publication"]["11"]["published"] = False
        self.status["published_count"] = 2
        response = self.client.get("/setup/mqtt?status=1")
        self.assertEqual("no-store", response.headers["cache-control"])
        stats = response.json()
        self.assertEqual(1, stats["reachable_count"])
        self.assertEqual({"11", "22", "33"}, set(stats["publication"]))
        self.assertNotIn("private-data", response.text)
        self.assertNotIn("configuration", stats)
        self.assertNotIn("devices", stats)

    def test_discovery_only_for_saved_devices_and_loaded_on_demand(self):
        self.login()
        html = self.client.get("/setup/mqtt").text
        self.api.assert_awaited_once_with("api/v1/mqtt", method="GET")
        for node_id in (11, 33):  # also keep a currently missing device visible
            self.assertIn(f'data-url="/setup/mqtt/devices/{node_id}/discovery"', html)
            self.assertIn(f'id="mqtt-device-{node_id}"', html)
        self.assertNotIn("/setup/mqtt/devices/22/discovery", html)
        self.assertEqual(2, html.count("<summary>Discovery-JSON</summary>"))
        self.assertIn('type="button" class="mqtt-send" disabled>Discovery erneut senden', html)
        self.assertIn("Vorschau der gespeicherten Freigabe", html)
        self.assertIn("Zuletzt von SHB gesendet", html)
        self.assertIn("JSON kopieren", html)
        self.assertNotIn(".innerHTML", html)
        self.api.side_effect = [ValueError("Ungültige Adresse"), self.status]
        draft = self.client.post("/setup/mqtt", data=self.form)
        self.assertEqual(400, draft.status_code)
        self.assertIn("data-save-error>", draft.text)
        self.assertNotIn("/setup/mqtt/devices/22/discovery", draft.text)

    def test_discovery_requires_session_and_republish_checks_origin(self):
        path = "/setup/mqtt/devices/11/discovery"
        self.assertEqual(403, self.client.get(path).status_code)
        self.assertEqual(403, self.client.post(path).status_code)
        self.login()
        self.assertEqual(403, self.client.post(path, headers={"Origin": "http://other.local"}).status_code)
        self.assertEqual(400, self.client.post("/setup/mqtt/devices/0/discovery").status_code)
        self.assertEqual(422, self.client.get("/setup/mqtt/devices/abc/discovery").status_code)
        self.api.assert_not_awaited()

    def test_discovery_fetch_and_resend_forward_only_method_and_device(self):
        self.login()
        path = "/setup/mqtt/devices/1758788804/discovery"
        local = "api/v1/mqtt/devices/1758788804/discovery"
        payload = {"config_json": '{"name":"</pre><script>"}', "state_json": None, "source": "preview"}
        self.api.return_value = payload
        response = self.client.get(path)
        self.assertEqual(200, response.status_code)
        self.assertEqual("no-store", response.headers["cache-control"])
        self.assertEqual(payload, response.json())
        self.api.assert_awaited_once_with(local, method="GET")
        self.api.reset_mock()
        self.api.return_value = dict(payload, source="published")
        response = self.client.post(path, headers={"Origin": "http://testserver"},
                                    json={"device": 22, "topic": "unexpected", "payload": "ON"})
        self.assertEqual(200, response.status_code)
        self.assertEqual("published", response.json()["source"])
        self.api.assert_awaited_once_with(local, method="POST")

    def test_discovery_failures_return_json_without_submitting_settings(self):
        self.login()
        path = "/setup/mqtt/devices/11/discovery"
        self.api.side_effect = [ValueError("Gerät ist offline."), httpx.ConnectError("unavailable")]
        denied = self.client.post(path)
        self.assertEqual(400, denied.status_code)
        self.assertEqual("Gerät ist offline.", denied.json()["detail"])
        failed = self.client.get(path)
        self.assertEqual(502, failed.status_code)
        self.assertIn("SHB-Server", failed.json()["detail"])
        self.assertNotIn("unavailable", failed.text)

    def test_invalid_selection_rejected_and_server_failure_keeps_draft(self):
        self.login()
        result = self.client.post("/setup/mqtt", data=dict(self.form, device_11="other"))
        self.assertEqual(400, result.status_code)
        self.api.assert_not_awaited()
        self.status["configuration"]["attribute_ids"] = {"11": [1101]}
        self.api.side_effect = [ValueError("Ungültige Adresse"), self.status, httpx.ConnectError("unavailable")]
        result = self.client.post("/setup/mqtt", data=dict(self.form, host="bad<host>"))
        self.assertEqual(400, result.status_code)
        self.assertIn("Ungültige Adresse", result.text)
        self.assertIn("bad&lt;host&gt;", result.text)
        self.assertIn('value="control" selected', result.text)
        self.assertIn('name="attribute_ids_11" value="1102">', result.text)
        self.assertEqual(502, self.client.get("/setup/mqtt").status_code)
