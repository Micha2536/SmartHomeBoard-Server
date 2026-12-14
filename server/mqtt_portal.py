"""MQTT settings for the setup process. Only the API process runs the bridge."""

from html import escape
from urllib.parse import parse_qs

import httpx
from fastapi import Request
from fastapi.responses import JSONResponse

from .setup_portal import display_html, notice, shell, token_field

_PATH = "/setup/mqtt"
_API = "api/v1/mqtt"


def _configuration(values):
    shared, controlled = [], []
    for key, modes in values.items():
        if not key.startswith("device_"):
            continue
        if len(modes) != 1 or modes[0] not in ("off", "read", "control"):
            raise ValueError("Ungültige Gerätefreigabe.")
        if modes[0] != "off":
            shared.append(int(key[7:]))
        if modes[0] == "control":
            controlled.append(int(key[7:]))
    config = {
        "enabled": values.get("enabled") == ["1"],
        "host": values["host"][0].strip(),
        "port": int(values["port"][0]),
        "publisher_id": values["publisher_id"][0].strip(),
        "node_ids": shared,
        "control_node_ids": controlled,
    }
    # A form opened before the server update has no attribute controls. Leave
    # the field out in that case so the API preserves existing restrictions.
    if "attribute_selection" in values:
        filters = {}
        for node_id in shared:
            count = int(values[f"attribute_count_{node_id}"][0])
            selected = [int(value) for value in values.get(f"attribute_ids_{node_id}", [])]
            if values.get(f"all_attributes_{node_id}") == ["1"] and len(selected) == count:
                continue
            if not selected:
                raise ValueError("Für jedes freigegebene Gerät mindestens ein Attribut auswählen.")
            filters[str(node_id)] = selected
        config["attribute_ids"] = filters
    return config


def _attribute_picker(device, selection):
    node_id = int(device["id"])
    attributes = {int(item["id"]): item for item in device.get("attributes", ())}
    unrestricted = selection is None
    selected = set(attributes) if unrestricted else set(selection)
    for attr_id in sorted(selected.difference(attributes)):
        attributes[attr_id] = {"name": "Derzeit nicht verfügbar"}
    count = len(attributes)
    total = f'<input type="hidden" name="attribute_count_{node_id}" value="{count}">'
    if not count:
        return total + f'<input type="hidden" name="all_attributes_{node_id}" value="1">'
    drives = {attr_id for attr_id, item in attributes.items() if item.get("drive") is True}
    shortcuts = []
    hint = ('<small>Bei Rollläden und Jalousien sendet SHB die Batteriespannung nicht über MQTT. '
            'Zum Fahren wähle „Anzeigen und steuern“.</small>') if drives else ""
    if drives and len(drives) < count:
        shortcuts.append('<button type="button" data-preset="drive">Nur Antrieb</button>')
        hint += '<small>Hat homee das falsche Profil gewählt? „Nur Antrieb“ lässt Zusatzwerte weg.</small>'
    roles = {item.get("light_role") for item in attributes.values()}
    if {"state", "brightness", "rgb"} <= roles <= {"state", "brightness", "rgb", "color_temp"} and device.get("controllable"):
        shortcuts.append('<button type="button" data-preset="rgb">RGB-Licht steuern</button>')
        if "color_temp" in roles:
            shortcuts.append('<button type="button" data-preset="rgb-ct">RGB-Licht mit Farbtemperatur steuern</button>')
        hint += ('<small>Das RGB-Profil umfasst An/Aus, Dimmen und Farbe. '
                 'Es stellt auf „Anzeigen und steuern“ um und gilt nach dem Speichern.</small>')
    if count > 5:
        shortcuts.append('<button type="button" data-preset="clear" class="secondary">Auswahl leeren</button>')
    actions = f'<div class="actions">{"".join(shortcuts)}</div>' if shortcuts else ""
    rows = []
    for attr_id, item in attributes.items():
        name = display_html(item.get("name") or "Attribut")
        info = [display_html(item.get("unit")), f"ID {attr_id}"]
        if item.get("controllable"):
            info.append("steuerbar")
        description = " · ".join(part for part in info if part)
        flags = " data-drive" if attr_id in drives else ""
        if item.get("light_role") in ("state", "brightness", "rgb", "color_temp"):
            flags += f' data-light="{item["light_role"]}"'
        rows.append(f'''<label class="check"><input type="checkbox"{flags} name="attribute_ids_{node_id}" value="{attr_id}"{" checked" if attr_id in selected else ""}>
<span>{name}<small>{description}</small></span></label>''')
    hue_light = device.get("module_id") == "philips_hue" and "state" in roles
    light_info = '<small class="mqtt-light" aria-live="polite" hidden></small>' if hue_light else ""
    return f'''{total}{light_info}<details class="mqtt-attributes">
<summary>Attribute auswählen · <span class="mqtt-count">{len(selected)} von {count}</span></summary>
<label class="check"><input type="checkbox" name="all_attributes_{node_id}" value="1"{" checked" if unrestricted else ""}>Alle auswählen, auch künftige Attribute</label>
{actions}{hint}
<div class="mqtt-options">{"".join(rows)}</div>
<small class="mqtt-warning" role="alert" hidden>Wähle mindestens ein Attribut oder „Nicht freigeben“.</small>
</details>'''


def _publication_status(data, saved):
    # Older API processes only report the total number of publications.
    # Don't infer per-device delivery from the order of the device list.
    entries = data.get("publication") or {}
    publication = {}
    for node_id in saved:
        key = str(node_id)
        item = entries.get(key)
        if item:
            publication[key] = {"published": item.get("published") is True,
                                "online": item.get("online") is True,
                                "message": str(item.get("message") or "")}
    reachable = sum(d["online"] and d["published"] for d in publication.values())
    if len(publication) != len(saved) and data["published_count"]:
        reachable = None
    return {"shared_count": len(saved), "reachable_count": reachable, "publication": publication}


def _device_row(device, shared, controlled, filters, saved, publication):
    node_id = int(device["id"])
    missing = "name" not in device
    name = display_html(device.get("name") or f"Gerät {node_id}")
    if missing:
        detail = "Zurzeit nicht in der Geräteliste. Die Freigabe bleibt gespeichert."
    else:
        source = display_html(device["integration_name"] or device["module_id"])
        detail = f'{source} · ID {node_id}'
        if node_id not in saved or str(node_id) not in publication:
            detail += " · Online" if device["online"] else " · Offline"
    components = " · ".join(display_html(label) for label in device.get("components", ()))
    if components:
        components = "In SHB verfügbar · " + components
    choices = [("off", "Nicht freigeben"), ("read", "Nur anzeigen")]
    selected = "read" if node_id in shared else "off"
    if device.get("controllable") or node_id in controlled:
        choices.append(("control", "Anzeigen und steuern"))
        if node_id in controlled:
            selected = "control"
    options = "".join(
        f'<option value="{value}"{" selected" if selected == value else ""}>{text}</option>'
        for value, text in choices
    )
    picker = _attribute_picker(device, filters.get(str(node_id)))
    discovery = ""
    status = ""
    if node_id in saved:
        item = publication.get(str(node_id), {})
        message = item.get("message") or "Freigegeben · Einzelstatus nicht verfügbar"
        status = f'<small data-publication="{node_id}">{escape(message)}</small>'
        discovery = f'''<details class="mqtt-discovery" data-url="{_PATH}/devices/{node_id}/discovery">
<summary>Discovery-JSON</summary></details>'''
    return f'''<div class="row" id="mqtt-device-{node_id}"><label class="mqtt-device"><span><b>{name}</b><small>{detail}</small>{status}<small class="mqtt-preview">{components}</small></span>
<select name="device_{node_id}">{options}</select></label>{picker}{discovery}</div>'''


# Only saved grants have a discovery URL. Build the heavier part of the detail
# view lazily so hundreds of devices don't mean hundreds of payloads on load.
_DISCOVERY_TEMPLATE = """
<template id="mqtt-discovery-panel">
  <div class="actions">
    <button type="button" class="mqtt-send" disabled>Discovery erneut senden</button>
    <button type="button" class="secondary mqtt-reload">Aktualisieren</button>
  </div>
  <small class="mqtt-draft" hidden>Hier gilt die gespeicherte Freigabe. Bitte Änderungen vor dem erneuten Senden speichern.</small>
  <p class="mqtt-result" role="status"></p>
  <div class="mqtt-payloads" hidden>
    <div class="actions"><strong class="mqtt-source"></strong><small class="mqtt-control"></small></div>
    <div class="mqtt-messages"></div>
    <b>Abonnierte Steuer-Topics</b>
    <pre class="mqtt-subscriptions"></pre>
    <small>Der Versand durch SHB bestätigt noch keine Profilzuordnung in homee.</small>
  </div>
</template>
<template id="mqtt-discovery-message">
  <section class="protocol-message">
    <div class="actions"><b></b><small></small>
      <button type="button" class="secondary">JSON kopieren</button>
    </div>
    <code></code>
    <pre tabindex="0"></pre>
  </section>
</template>
"""

_DISCOVERY_SCRIPT = """
async function copyMQTT(raw, pre, result) {
  try {
    await navigator.clipboard.writeText(raw);
  } catch {
    // The setup page often runs over plain HTTP, where the Clipboard API
    // is unavailable. Leave the JSON selected for manual copy as a fallback.
    const range = document.createRange();
    range.selectNodeContents(pre);
    const selection = window.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
    let copied = false;
    try { copied = document.execCommand('copy'); } catch {}
    if (!copied) {
      result.textContent = 'JSON markiert. Bitte über das Menü kopieren.';
      return;
    }
    selection.removeAllRanges();
  }
  result.textContent = 'JSON kopiert.';
}
function mqttMessage(title, topic, raw, sent, retained, qos, result) {
  const fragment = document.getElementById('mqtt-discovery-message').content.cloneNode(true);
  const when = sent ? ' · ' + new Date(sent).toLocaleString('de-DE') : '';
  fragment.querySelector('b').textContent = title;
  fragment.querySelector('small').textContent = 'QoS ' + qos + (retained ? ' · Retain' : ' · ohne Retain') + when;
  fragment.querySelector('code').textContent = topic || '';
  const pre = fragment.querySelector('pre');
  pre.textContent = raw ? JSON.stringify(JSON.parse(raw), null, 2) : 'Keine Nachricht verfügbar.';
  const copy = fragment.querySelector('button');
  copy.hidden = !raw;
  copy.onclick = () => copyMQTT(raw, pre, result);
  return fragment;
}
function initDiscovery(panel) {
  panel.append(document.getElementById('mqtt-discovery-panel').content.cloneNode(true));
  const row = panel.closest('.row');
  const form = panel.closest('form');
  const mode = row.querySelector('select');
  const send = panel.querySelector('.mqtt-send');
  const reload = panel.querySelector('.mqtt-reload');
  const draft = panel.querySelector('.mqtt-draft');
  const result = panel.querySelector('.mqtt-result');
  const payloads = panel.querySelector('.mqtt-payloads');
  const broker = Array.from(form.querySelectorAll('input[name=enabled],input[name=host],input[name=port],input[name=publisher_id]'));
  const fields = broker.concat(Array.from(row.querySelectorAll('input[type=checkbox]')));
  let busy = false, allowed = false;
  function update() {
    const dirty = form.hasAttribute('data-save-error') || !mode.selectedOptions[0].defaultSelected ||
      fields.some(el => el.type === 'checkbox' ? el.checked !== el.defaultChecked : el.value !== el.defaultValue);
    draft.hidden = !dirty;
    send.disabled = dirty || busy || !allowed;
    reload.disabled = busy;
  }
  async function load(method) {
    update();
    if (busy || (method === 'POST' && send.disabled)) return;
    busy = true;
    update();
    result.textContent = method === 'POST' ? 'Discovery wird gesendet …' : 'Discovery wird geladen …';
    result.classList.remove('mqtt-warning');
    try {
      const response = await fetch(panel.dataset.url, {method, cache:'no-store'});
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || 'Discovery ist nicht verfügbar.');
      const sent = data.source === 'published';
      panel.querySelector('.mqtt-source').textContent = sent ? 'Zuletzt von SHB gesendet' : 'Vorschau der gespeicherten Freigabe';
      panel.querySelector('.mqtt-control').textContent = data.control_denied ? 'Steuerung vom Broker abgelehnt' :
        data.control_requested ? 'Steuerung freigegeben' : 'Nur anzeigen';
      panel.querySelector('.mqtt-messages').replaceChildren(
        mqttMessage('Discovery', data.config_topic, data.config_json, data.sent_at, data.config_retain, data.qos, result),
        mqttMessage('Zustand', data.state_topic, data.state_json, data.state_sent_at, data.state_retain, data.qos, result)
      );
      panel.querySelector('.mqtt-subscriptions').textContent = data.subscribed_topics.join('\\n') || 'Keine';
      result.textContent = data.message;
      payloads.hidden = false;
      allowed = data.can_republish === true;
      if (method === 'POST') refreshMQTT();
    } catch (error) {
      payloads.hidden = true;
      allowed = false;
      result.classList.add('mqtt-warning');
      result.textContent = error.message || 'Discovery nicht verfügbar. Bitte Anmeldung und Verbindung prüfen.';
    } finally {
      busy = false;
      update();
    }
  }
  broker.forEach(el => el.addEventListener('input', update));
  row.addEventListener('change', update);
  row.addEventListener('click', event => { if (event.target.closest('[data-preset]')) update(); });
  send.onclick = () => load('POST');
  reload.onclick = () => load('GET');
  panel.ontoggle = () => { if (panel.open) load('GET'); };
  load('GET');
}
document.querySelectorAll('.mqtt-discovery').forEach(panel => {
  panel.ontoggle = () => { if (panel.open) initDiscovery(panel); };
});
function showLinkedDevice() {
  if (!/^#mqtt-device-[0-9]+$/.test(location.hash)) return;
  const row = document.getElementById(location.hash.slice(1));
  if (!row) return;
  if (row.hidden) { search.value = ''; search.oninput(); }
  const panel = row.querySelector('.mqtt-discovery');
  if (panel) panel.open = true;
  row.scrollIntoView({block: 'start'});
}
window.addEventListener('hashchange', showLinkedDevice);
showLinkedDevice();
"""


def mqtt_page(version, data, message="", error="", saved=None):
    config = data["configuration"]
    shared, controlled = set(config["node_ids"]), set(config["control_node_ids"])
    devices = list(data["devices"])
    missing = shared.difference(d["id"] for d in devices)
    devices.extend({"id": node_id} for node_id in sorted(missing))
    filters = config.get("attribute_ids", {})
    if saved is None:
        saved = shared
    stats = _publication_status(data, saved)
    reachable = stats["reachable_count"]
    rows = "".join(_device_row(device, shared, controlled, filters, saved, stats["publication"])
                   for device in devices)
    if not rows:
        rows = '<p>Keine passenden Geräte vorhanden. Richte zuerst eine Serverintegration ein.</p>'
    status_class = "ok" if data["connected"] else "bad" if data.get("error") else ""
    return shell("homee MQTT", "Geräte aus Serverintegrationen über MQTT Discovery an homee übertragen",
        f'''{notice(message, error)}<style>
.mqtt .row{{display:block;overflow-wrap:anywhere}}.mqtt .row[hidden]{{display:none}}
.mqtt .row:has(option[value="off"]:checked) details,.mqtt .row:has(details[open]) .mqtt-preview{{display:none}}
.mqtt-device{{display:flex;flex-wrap:wrap;align-items:center;gap:12px}}.mqtt-device span{{flex:1 1 17rem}}
.mqtt .row select{{flex:1 0 13rem;max-width:100%}}.mqtt .row small{{font-weight:400}}
.mqtt .row small[data-publication]{{font-weight:600;color:var(--text);margin-top:7px}}
.mqtt .panel{{margin:0}}.mqtt .broker{{display:grid;grid-template-columns:minmax(0,1fr) 6rem;gap:12px}}
.mqtt details{{margin-top:10px;border-top:1px solid var(--line)}}.mqtt summary{{padding:13px 0 8px;color:var(--blue);min-height:44px}}
.mqtt-attributes .check{{min-height:44px;cursor:pointer}}.mqtt-attributes input{{width:18px;height:18px;flex-shrink:0;accent-color:var(--blue)}}
.mqtt-attributes .actions,.mqtt-attributes .actions + small{{margin-bottom:9px}}.mqtt-attributes button{{min-height:44px}}
.mqtt-options{{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,15rem),1fr));gap:7px}}
.mqtt-options .check{{background:var(--bg);border-radius:8px;padding:8px}}.mqtt-warning{{color:var(--bad)}}
.mqtt .row [hidden]{{display:none}}
.mqtt .row,.mqtt .panel,.mqtt .mqtt-messages{{min-width:0}}
.mqtt-discovery .actions{{align-items:center}}.mqtt-discovery button{{min-height:44px}}
.mqtt-discovery button:disabled{{opacity:.55;cursor:not-allowed}}.mqtt-discovery .protocol-message button{{margin-left:auto}}
.mqtt-discovery code{{display:block;margin:6px 0 9px}}.mqtt-discovery pre{{max-height:22rem;overflow:auto}}
.mqtt-discovery .protocol-message{{margin:10px 0}}.mqtt-subscriptions{{margin:6px 0}}
</style>
<section class="panel" aria-live="polite"><div class="actions" style="align-items:center">
<span id="mqtt-state" class="badge {status_class}">{escape(data["status"])}</span>
<b>Freigegeben · <span id="mqtt-shared">{stats["shared_count"]}</span></b>
<b>Discovery gesendet · <span id="mqtt-count">{int(data["published_count"])}</span></b>
<b>Erreichbar · <span id="mqtt-online">{reachable if reachable is not None else "–"}</span></b>
<button type="button" class="secondary" id="mqtt-refresh">Status aktualisieren</button></div>
<div id="mqtt-error" style="color:var(--bad)">{escape(data.get("error") or "")}</div></section>
<form class="mqtt" method="post" action="{_PATH}"{" data-save-error" if error else ""}>
<input type="hidden" name="action" value="save">
<input type="hidden" name="attribute_selection" value="1">
<section class="panel list"><label class="check"><input type="checkbox" name="enabled" value="1"{" checked" if config["enabled"] else ""}>MQTT Discovery aktivieren</label>
<div class="broker"><label>homee-Adresse<input name="host" placeholder="IP-Adresse oder Hostname" value="{escape(config["host"])}"></label>
<label>Port<input type="number" min="1" max="65535" required name="port" value="{int(config["port"])}"></label></div>
<label>Publisher-ID<input required maxlength="32" title="Buchstaben A–Z, Ziffern, Bindestrich oder Unterstrich" name="publisher_id" value="{escape(config["publisher_id"])}"></label>
<small>Die ID sollte gleich bleiben. Eine neue ID kann in homee doppelte Geräte erzeugen.</small>
<small>Nur im vertrauenswürdigen Heimnetz verwenden. Die MQTT-Verbindung ist unverschlüsselt und ohne Anmeldung. Jeder mit Brokerzugriff kann freigegebene Steuerbefehle senden.</small>
<div class="actions"><button>Speichern</button></div></section>
<section class="panel"><h2>Gerätefreigabe</h2>
<p>Gib ein Gerät frei und wähle darunter die Attribute für homee. Bei Lampen mit „An/Aus“ brauchst du dieses Attribut auch zum Dimmen und für die Farbsteuerung. Bei Rollläden kannst du Richtung und Position getrennt auswählen.</p>
<p class="muted">Geräte aus homee sind ausgeschlossen. Das Deaktivieren beendet die Übertragung und Steuerung. Vorhandene Geräte bleiben in homee erhalten.</p>
<div class="list"><input id="mqtt-search" type="search" placeholder="Gerät, Integration, Attribut oder ID suchen" aria-label="Gerät, Integration, Attribut oder ID suchen">
{rows}</div></section>
<button>Speichern</button></form>
{_DISCOVERY_TEMPLATE}
<script>const search = document.getElementById('mqtt-search');
const index = Array.from(document.querySelectorAll('.mqtt .row'), row => [
  row, Array.from(row.querySelectorAll('.mqtt-device > span, .mqtt-options span'),
                  item => item.textContent).join(' ').toLowerCase()
]);
search.oninput = function () {{
  const term = this.value.trim().toLowerCase();
  index.forEach(([row, text]) => row.hidden = !text.includes(term));
}};
document.querySelectorAll('.mqtt-attributes').forEach(panel => {{
  const row = panel.closest('.row');
  const mode = row.querySelector('select');
  const all = panel.querySelector('input');
  const boxes = Array.from(panel.querySelectorAll('.mqtt-options input'));
  const warning = panel.querySelector('.mqtt-warning');
  const light = row.querySelector('.mqtt-light');
  function update() {{
    const active = mode.value !== 'off';
    panel.hidden = !active;
    all.disabled = !active;
    boxes.forEach(box => box.disabled = !active);
    const count = boxes.filter(box => box.checked).length;
    panel.querySelector('.mqtt-count').textContent = count + ' von ' + boxes.length;
    warning.hidden = !active || count > 0;
    mode.setCustomValidity(warning.hidden ? '' : warning.textContent);
    if (light) {{
      light.hidden = !active || !count;
      const selected = new Set(boxes.filter(box => box.checked).map(box => box.dataset.light));
      if (!selected.has('state')) {{
        light.textContent = 'Für ein Licht in homee bitte auch „An/Aus“ auswählen.';
      }} else {{
        const functions = ['An/Aus'];
        if (selected.has('brightness')) functions.push('Dimmen');
        if (selected.has('rgb')) functions.push('RGB');
        if (selected.has('color_temp')) functions.push('Farbtemperatur');
        const permission = mode.value === 'read' ? 'Nur Anzeige' : 'Steuerung ausgewählt';
        light.textContent = 'Licht · ' + functions.join(' · ') + ' · ' + permission;
      }}
    }}
  }}
  mode.onchange = () => {{ update(); panel.open = !panel.hidden; }};
  mode.oninvalid = () => {{ search.value = ''; search.oninput(); panel.open = true; }};
  panel.onchange = event => {{
    if (event.target !== all) all.checked = false;
    else if (all.checked) boxes.forEach(box => box.checked = true);
    update();
  }};
  panel.querySelectorAll('button[data-preset]').forEach(button => {{
    button.onclick = () => {{
      all.checked = false;
      const preset = button.dataset.preset;
      if (preset === 'rgb' || preset === 'rgb-ct') {{
        mode.value = 'control';
        boxes.forEach(box => {{
          if (box.dataset.light) box.checked = box.dataset.light !== 'color_temp' || preset === 'rgb-ct';
        }});
      }} else {{
        boxes.forEach(box => box.checked = preset === 'drive' && box.hasAttribute('data-drive'));
      }}
      mode.dispatchEvent(new Event('change', {{bubbles:true}}));
    }};
  }});
  update();
}});
const refreshButton = document.getElementById('mqtt-refresh');
let refreshTimer;
async function refreshMQTT(attempt = 0) {{
  if (refreshButton.disabled) return;
  clearTimeout(refreshTimer);
  const error = document.getElementById('mqtt-error');
  refreshButton.disabled = true;
  try {{
    const response = await fetch('{_PATH}?status=1', {{cache:'no-store'}});
    if (!response.ok) throw new Error();
    const data = await response.json();
    const badge = document.getElementById('mqtt-state');
    badge.className = 'badge ' + (data.connected ? 'ok' : data.error ? 'bad' : '');
    badge.textContent = data.status;
    document.getElementById('mqtt-count').textContent = data.published_count;
    document.getElementById('mqtt-shared').textContent = data.shared_count;
    document.getElementById('mqtt-online').textContent = data.reachable_count ?? '–';
    document.querySelectorAll('[data-publication]').forEach(label => {{
      const item = data.publication[label.dataset.publication];
      if (item) label.textContent = item.message;
    }});
    error.textContent = data.error || '';
    if (attempt > 0 && attempt < 4 && data.published_count < data.shared_count) {{
      refreshTimer = setTimeout(() => refreshMQTT(attempt + 1), 1000 * attempt);
    }}
  }} catch {{
    error.textContent = 'Status nicht verfügbar. Prüfe Verbindung und Anmeldung.';
  }} finally {{
    refreshButton.disabled = false;
  }}
}}
refreshButton.onclick = () => refreshMQTT();
{"refreshTimer = setTimeout(() => refreshMQTT(1), 650);" if message and config["enabled"] and saved else ""}
{_DISCOVERY_SCRIPT}
</script>''', version, "mqtt")


def install_mqtt_portal(setup_app, call_local_api, setup_credentials_valid, setup_response):
    def foreign_post(request):
        # Protect write access even on installations without an API token.
        origin = request.headers.get("origin")
        return request.method == "POST" and origin and origin.lower() != f"{request.url.scheme}://{request.url.netloc}".lower()

    def page(body, code):
        html = shell("homee MQTT", "MQTT Discovery", body, setup_app.version, "mqtt")
        return setup_response(html, status_code=code)

    def redirect(saved=False):
        response = setup_response("", status_code=303, authenticate=True)
        response.headers["Location"] = _PATH + ("?saved=1" if saved else "")
        return response

    @setup_app.api_route(_PATH + "/devices/{node_id}/discovery", methods=["GET", "POST"], include_in_schema=False)
    async def mqtt_discovery(request: Request, node_id: int):
        def result(data, code=200):
            return JSONResponse(data, status_code=code, headers={"Cache-Control": "no-store"})

        if foreign_post(request) or not setup_credentials_valid(request, ""):
            return result({"detail": "Bitte direkt im SHB-Server anmelden."}, 403)
        if not 0 < node_id < 2**63:
            return result({"detail": "Ungültige Geräte-ID."}, 400)
        # Only the API builds the MQTT message, using the existing grant.
        # Never pass browser-supplied topics, payloads or credentials through.
        try:
            data = await call_local_api(f"{_API}/devices/{node_id}/discovery", method=request.method)
        except ValueError as exc:
            return result({"detail": str(exc)}, 400)
        except httpx.HTTPError:
            return result({"detail": "Keine Antwort vom SHB-Server. Bitte den Status aktualisieren."}, 502)
        return result(data)

    @setup_app.api_route(_PATH, methods=["GET", "POST"], include_in_schema=False)
    async def mqtt_settings(request: Request):
        post = request.method == "POST"
        if foreign_post(request):
            return page(notice(error="Öffne die MQTT-Einstellungen direkt über den SHB-Server."), 403)
        values = parse_qs((await request.body()).decode("utf-8", "replace"), keep_blank_values=True) if post else {}
        if not setup_credentials_valid(request, values.get("current_token", [""])[0]):
            error = notice(error="Bitte prüfe deinen API-Schlüssel.") if post else ""
            return page(f'''{error}<form class="panel" method="post" action="{_PATH}">
                {token_field(True, False)}<button>Anmelden</button></form>''', 403 if post else 200)
        if post and values.get("action") != ["save"]:
            return redirect()
        if post:
            try:
                config = _configuration(values)
            except (KeyError, ValueError):
                return page(notice(error="Prüfe den Port und wähle für jedes freigegebene Gerät mindestens ein Attribut.") +
                            f'<a href="{_PATH}">Einstellungen laden</a>', 400)
        error = ""
        try:
            if post:
                try:
                    await call_local_api(_API, config, method="PUT")
                    return redirect(saved=True)
                except ValueError as exc:
                    error = str(exc)
            data = await call_local_api(_API, method="GET")
        except (ValueError, httpx.HTTPError):
            return page(notice(error="Die MQTT-Einstellungen sind nicht erreichbar. Prüfe den SHB-Server.") +
                        f'<a href="{_PATH}">Erneut versuchen</a>', 502)
        if not post and request.query_params.get("status") == "1":
            stats = _publication_status(data, set(data["configuration"]["node_ids"]))
            stats.update({key: data.get(key) for key in ("connected", "status", "published_count", "error")})
            return JSONResponse(stats, headers={"Cache-Control": "no-store"})
        saved = set(data["configuration"]["node_ids"])
        if post:
            # Keep the draft on errors, including any selection a legacy form
            # did not carry when the page was opened before an update.
            data["configuration"] = {**data["configuration"], **config}
        message = "Die MQTT-Einstellungen wurden übernommen." if not post and request.query_params.get("saved") else ""
        html = mqtt_page(setup_app.version, data, message=message, error=error, saved=saved)
        return setup_response(html, status_code=400 if post else 200)
