# SmartHomeBoard Server

Der Server hält Geräteverbindungen, Zustände und Automationen dauerhaft auf einem Raspberry Pi oder Linux-Rechner. iOS-App und Webportal dienen zur gemeinsamen Konfiguration und Anzeige.

Externe KI-Anwendungen anbinden: [MCP einrichten, Homeegramme und Serverautomationen verwalten](MCP.md).

## Updates

- **0.20.31** schaltet Hue-Lampen bei 0 % aus und hält den Farbwert beim Dimmen in SHB und homee stabil. Pro MQTT-Lichtbefehl sendet SHB die gewählten Einstellungen gemeinsam an die Hue Bridge. Beim Update die Verzeichnisse `server` und `modules/philips_hue` übernehmen und den Server neu bauen.
- **0.20.30** fasst Hue-Lampen und Lightstrips mit ausgewähltem An/Aus-Kanal auch im Anzeigemodus als ein Licht zusammen. Das Portal bietet RGB mit Dimmen und optionaler Farbtemperatur an. Die MQTT-Rückmeldung trennt RGB von der Helligkeit.
- **0.20.29** sendet die Gerätebeschreibung auch für momentan unerreichbare Geräte, sobald der Adapter sie gemeldet hat. Das Portal zeigt je Gerät das Discovery-JSON und den letzten MQTT-Zustand an. Die Nachricht lässt sich gezielt wiederholen. Die Batteriespannung von Rollläden und Jalousien bleibt in SHB.
- **0.20.28** ergänzt die Attributauswahl pro MQTT-Gerät. SHB fasst die Fahrfunktionen eines Rollladens oder einer Jalousie als Antrieb zusammen. Die Auswahl **Nur Antrieb** blendet zusätzliche Messwerte aus.
- **0.20.27** bringt MQTT Discovery für homee mit Geräteauswahl, getrennter Steuerfreigabe und Rückmeldung über die Serveradapter.
- **0.20.x:** Erweiterte Automationspfade und Auslöser, Sonos-Steuerung und Sprachausgabe, lesbare Push-Werte und Schaltprotokoll. MCP-Anbindung für Gerätezugriff, grafische Homeegramm-Entwürfe, HG-Verwaltung und modulübergreifende Serverautomationen. Getrennte Freigaben, deaktivierte Anlage, lokale HG-Sicherungen und Wiederholungsschutz; bestätigte Einzel- und Mehrfachlöschung.
- **0.19.x:** Laufzeitstatus für Automationen und bidirektionale EnOcean-Rollläden.
- **0.18.x:** Philips Hue und erweitertes EnOcean-Anlernen.
- **0.17.x:** Shelly Gen2–4, Plus Add-on und BLU/BTHome.
- **0.16.x:** homee-History, Synchronisierung, Push-IDs und Z-Wave-Sollwerte.
- **0.15.x:** Z-Wave, Push-Empfänger und Automationserstellung.
- **0.10–0.14:** Webportal, Roborock, Bosch, VELUX, MotionBlinds und E-Paper.

## Installation

Voraussetzung sind Docker und Docker Compose:

```bash
git clone https://github.com/Micha2536/SmartHomeBoard-Server.git
cd SmartHomeBoard-Server
docker compose up -d --build
```

Alternativ das Repository über **Code → Download ZIP** laden, entpacken und im Ordner mit `docker compose up -d --build` starten.

1. `http://SERVER-IP:8400/setup` öffnen.
2. Kommunikationsport (Standard `8787`) und API-Schlüssel festlegen.
3. In der App unter **Einstellungen → Lokaler Server** Adresse und API-Schlüssel eintragen und den Servermodus aktivieren.

Die Setup-Seite bleibt auf Port `8400`; die App verwendet den eingestellten Kommunikationsport.

## Server aktualisieren

Vorher den Ordner `data` sichern, danach:

```bash
git pull
docker compose up -d --build
```

## Servergeräte per MQTT Discovery an homee übergeben

Ab **0.20.27** verbindet sich SHB direkt mit dem MQTT-Broker eines homee-Cores mit Home Assistant MQTT Discovery. Eine Home-Assistant-Installation ist dafür überflüssig. Die Verbindung läuft auf dem Server weiter, wenn die App geschlossen ist.

### Einrichtung

1. Im Webportal **homee MQTT** unter `http://SERVER-IP:8400/setup/mqtt` öffnen. Alternativ in der iOS-App ab Build **321** unter **Einstellungen → Lokaler Server → MQTT Discovery für homee** einrichten. Beide Oberflächen verwenden dieselben Einstellungen.
2. Die IP-Adresse oder den Hostnamen des homee ohne Protokoll eintragen und den Port prüfen. Voreingestellt ist `1883`. Die Publisher-ID bleibt für diesen Server gleich. Eine Änderung kann in homee Duplikate erzeugen.
3. **MQTT Discovery aktivieren** und pro Gerät **Nur anzeigen** oder **Anzeigen und steuern** auswählen. Für einen ersten Test eignet sich eine einzelne Lampe oder Steckdose. In der App gibt es dafür den zusätzlichen Schalter **Steuerung erlauben**.
4. Ab **0.20.28** im Portal **Attribute auswählen** aufklappen. Mit **Alle auswählen, auch künftige Attribute** bleiben bisherige Freigaben unverändert. Wenn du einzelne Attribute abwählst, veröffentlicht SHB nur die verbleibende Auswahl. Neue Attribute musst du dann ausdrücklich hinzufügen. Wähle mindestens ein Attribut pro freigegebenem Gerät. In der App gibt es diese Auswahl ab Build **322**.
5. **Speichern**. Das Portal aktualisiert den Status anschließend automatisch. **Freigegeben** zählt gespeicherte Freigaben, **Discovery gesendet** die in der aktuellen MQTT-Verbindung veröffentlichten Geräte und **Erreichbar** die davon aktuell erreichbaren Geräte. Mit **Status aktualisieren** kannst du die Anzeige jederzeit auffrischen.
6. In homee das Gerät schalten und die Rückmeldung prüfen. Im SHB-Schaltprotokoll kannst du nach **homee MQTT** filtern.

**Zugriff im Heimnetz** — Der Export ist anfangs ausgeschaltet. Die Verbindung verwendet MQTT 3.1.1 über TCP ohne TLS und ohne Anmeldung. Wer den Broker erreicht, kann veröffentlichte Daten lesen und freigegebene Aktoren steuern. Den Broker nur in einem vertrauenswürdigen Netz betreiben und Port 1883 nicht ins Internet freigeben.

### Geräte und Funktionen

Zur Auswahl stehen sichtbare Geräte aktivierter Serverintegrationen mit passenden Attributen. Geräte aus homee und reine App-Geräte sind ausgeschlossen. Werte eines Gerätes erscheinen zusammen in einer Discovery-Nachricht. Die Profilwahl übernimmt homee.

- Messwerte umfassen beispielsweise Temperatur, Feuchte, Helligkeit, Bewegung, Kontakt, Batterie, Leistung, Strom, Spannung und Energie. Unterstützte Kanäle bleiben einzeln benannt.
- Bei erlaubter Steuerung werden je nach Adapter Schalter, dimmbare Leuchten, Hue-Farbe und Farbtemperatur sowie Rollläden mit Fahrbefehlen oder Position angeboten. Ein Gerät kann mehrere Schalter enthalten. Die Position läuft von 0 % geschlossen bis 100 % offen. Stopp setzt einen entsprechenden Befehl im Adapter voraus.
- SHB veröffentlicht nur zugeordnete Funktionen. Zum Beispiel werden Identifikation, Schlossöffnung, Szenen, Lamellen und Thermostatbefehle nicht als Schalter angeboten. Die Darstellung von Textwerten, Farbmodi und Rollläden hängt auch vom homee-Core ab.

### Hue-Lampen und Lightstrips

Beim Dimmen auf **0 %** sendet SHB über die Hue-API v2 `{"on":{"on":false}}`. So bleiben Farbe und letzte Dimmstufe zum Wiedereinschalten erhalten. Bei einer ausgeschalteten Lampe zeigt die Helligkeit die gespeicherte Stufe an. Der Schalter zeigt den tatsächlichen Ein-/Aus-Zustand.

Für positive MQTT-Werte rechnet SHB die Stufen 1 bis 255 in Prozent mit Nachkommastellen um. Bei eingeschalteter Lampe ändert ein reiner Dimmbefehl nur `dimming.brightness`. Beim Einschalten mit gewünschter Helligkeit gehen beide Felder gemeinsam an die Bridge. Als Rückmeldung an homee dient der von Hue gemeldete Wert.

Unter **homee MQTT → Attribute auswählen** stehen für geeignete Farblampen zwei Profile zur Verfügung. **RGB-Licht steuern** wählt An/Aus, Helligkeit und Farbe aus. **RGB-Licht mit Farbtemperatur steuern** ergänzt den Weißlichtmodus. Beide stellen die Auswahl auf **Anzeigen und steuern** um. Erst **Speichern** übernimmt die Freigabe. Für die manuelle Auswahl muss **An/Aus** angehakt bleiben, damit SHB die Lichtfunktionen zusammenfasst.

Mit **Nur anzeigen** bleibt das Licht sichtbar. Das [MQTT-JSON-Schema für Leuchten](https://www.home-assistant.io/integrations/light.mqtt/#json-schema) verlangt ein `command_topic`. SHB verwendet dafür im Anzeigemodus ein separates Topic mit der Endung `/readonly`, das SHB nie abonniert. Eventuell sichtbare Bedienelemente in homee haben dann keine Wirkung. Das gilt auch, wenn der Broker das Steuerabonnement ablehnt. Mit freigegebener Steuerung verwendet SHB das bisherige Topic mit der Endung `/set`.

In **Discovery-JSON** steht unter `components.licht` die Plattform `light` mit `schema: "json"`, `state_topic` und `command_topic`. Bei einem bisherigen Sensorprofil aktualisiere den Server und wähle bei Bedarf **Discovery erneut senden**. Gerätekennung und die bisherige Kennung des An/Aus-Kanals bleiben erhalten. Ob das vorhandene Profil aktualisiert wurde, siehst du in homee.

Die Zustandsmeldung enthält nur den aktiven Farbmodus. Bei Grün mit etwa 50 % Helligkeit sendet SHB beispielsweise `{"state":"ON","brightness":128,"color_mode":"rgb","color":{"r":0,"g":255,"b":0}}`. Die Helligkeit und jeder RGB-Kanal haben einen Wertebereich von 0 bis 255. Bei Weißlicht sendet SHB beispielsweise `{"state":"ON","brightness":128,"color_mode":"color_temp","color_temp":333}`. Die Farbtemperatur ist in Mired angegeben, 333 Mired entsprechen etwa 3003 Kelvin.

### Rollläden und Jalousien

SHB veröffentlicht den Antrieb als MQTT-Komponente `cover`. Bei einem einzelnen Antrieb heißt die Komponente `antrieb`. Geräte mit „Jalousie“, „Raffstore“ oder „Venetian Blind“ im Namen erhalten die Geräteklasse `blind`, andere Rollläden `shutter`. Die Fahrbefehle und die Zielposition verwenden eigene Topics. Bei VELUX liest SHB für Stopp die aktuelle Position aus der Cloud und setzt sie als Ziel. Die Reaktion hängt daher von der Aktualität des Messwerts und der Cloud-Verbindung ab.

Ab **0.20.29** bleibt die Batteriespannung des Antriebs selbst bei „Alle auswählen“ in SHB. Bei MotionBlinds unter **Anzeigen und steuern** die Attribute **Position** und **Richtung** auswählen und speichern. Bei weiteren Messwerten gibt es die Auswahl **Nur Antrieb**. SHB behält die Gerätekennung bei. Ein früher in homee angelegtes Spannungsattribut kann dort weiterhin sichtbar sein.

### Discovery prüfen und erneut senden

1. Im Webportal unter **homee MQTT** das freigegebene Gerät suchen und **Discovery-JSON** öffnen. Unter **Zuletzt von SHB gesendet** stehen die Beschreibung und die letzte Zustandsmeldung der aktuellen MQTT-Verbindung mit Topic, Sendezeit, QoS und Retain. **JSON kopieren** kopiert die jeweilige Nachricht. Ohne Versand zeigt SHB eine ausdrücklich gekennzeichnete Vorschau der gespeicherten Freigabe.
2. Bei einem steuerbaren MotionBlinds-Rollo muss unter `components.antrieb` die Plattform `cover` stehen. Prüfe, ob die unter `command_topic` und `set_position_topic` genannten Topics auch unter **Abonnierte Steuer-Topics** erscheinen. Eine vom Broker abgelehnte Steuerung wird gesondert angezeigt.
3. Mit **Discovery erneut senden** wiederholt SHB die Beschreibung für dieses eine Gerät und sendet den verfügbaren bestätigten Zustand. Bei erreichbaren Rollläden und Jalousien folgt nach etwa zwei Sekunden ein weiterer aktueller Zustand. SHB sendet dabei keinen Fahrbefehl. Die Sendezeit belegt den Versand durch SHB. Ob homee das Profil übernommen hat, lässt sich direkt in homee prüfen.

Der Abruf über `GET /api/v1/mqtt/devices/{node_id}/discovery` und das erneute Senden per `POST` auf denselben Pfad verwenden die SHB-Geräte-ID und die API-Berechtigung des Servers. Der Server erzeugt das JSON aus der gespeicherten Auswahl. Ein eigener Nachrichteninhalt ist nicht erforderlich.

### Betrieb und Fehlerdiagnose

SHB sendet pro Gerät eine gespeicherte Discovery-Nachricht auf `homeassistant/device/shb_<Publisher-ID>_<Geräte-ID>/config`. Änderungen kommen als gemeinsames JSON auf `shb/<Publisher-ID>/<Geräte-ID>/state` ohne Retain. Alle Nachrichten verwenden QoS 0. Für die Steuerung abonniert SHB nur die explizit freigegebenen Befehls-Topics, etwa `shb/<Publisher-ID>/<Geräte-ID>/a<Attribut-ID>/set`. Schalter verwenden `ON` und `OFF`, binäre Sensoren die Zahlen `1` und `0`, Leuchten JSON. Zustandsmeldungen stammen aus den Adapterdaten. Beim Abonnieren nachgelieferte Retain-Befehle werden verworfen.

Nach einem SHB-Neustart wartet der Server auf aktuelle Gerätedaten aus der Integration. Meldet eine Hue-Bridge eine Lampe als unerreichbar, sendet SHB trotzdem deren Beschreibung. Die Lampe kann in homee bis zur ersten Wertmeldung ausgegraut sein. Sobald die Lampe wieder erreichbar ist, sendet SHB die Beschreibung und den Zustand erneut und abonniert die freigegebenen Befehle. Während der Offline-Zeit werden keine Befehle für später gespeichert.

Wenn du nur weitere Geräte freigibst, bleibt die MQTT-Verbindung bestehen und SHB sendet die neuen Gerätebeschreibungen. Bei einem Verbindungsverlust verbindet sich SHB automatisch neu und wiederholt die Übertragung.

Es gibt kein separates Availability-Topic. Ein Gerät kann bis zur ersten Wertmeldung in homee ausgegraut sein. Bei Ausfall des Adapters oder Entzug der Freigabe endet die Steuerung durch SHB. Das Gerät, die gespeicherte Beschreibung und der zuletzt gemeldete Wert können in homee erhalten bleiben. SHB löscht sie nicht automatisch.

## KI-Anbindung mit MCP

MCP verbindet eine externe KI-Anwendung mit dem SHB-Server. Die KI erhält Werkzeuge für freigegebene Serverdaten und Aktionen; ein eigenes KI-Modell wird nicht auf dem SHB-Server betrieben.

### Einrichten

1. Server und iOS-App aktualisieren und die App unter **Lokaler Server** verbinden. Der vollständige hier beschriebene Umfang benötigt mindestens Server **0.20.26** und App-Build **318**.
2. In der App **Lokaler Server → KI-Anbindung → MCP-Zugang und HG-Entwürfe** öffnen. **MCP-Zugang aktivieren** einschalten, gewünschte Rechte auswählen und **Berechtigungen speichern** drücken.
3. Einen **MCP-Schlüssel** erstellen und sofort sicher kopieren. Er wird nur einmal angezeigt und ist vom administrativen Server-API-Schlüssel getrennt.
4. Im KI-Client eine Verbindung mit **Streamable HTTP** anlegen:

   - Adresse: die in der App angezeigte MCP-Adresse, normalerweise `http://SERVER-IP:8787/mcp/`.
   - HTTP-Header: `Authorization: Bearer <MCP-Schlüssel>`.
5. Die Werkzeugliste neu laden oder einen neuen Chat starten. Zum Testen zunächst „Zeige meine Geräte“ anfragen.

Der KI-Client muss eigene Bearer-Header unterstützen; OAuth-Anmeldung ist derzeit nicht implementiert. Den Schlüssel nicht als Chatnachricht versenden oder in GitHub ablegen.

### Was ist möglich?

- Geräte und Zustände lesen sowie Homeegramme mit aufgelösten Geräte- und Gruppennamen erklären.
- Homeegramme grafisch ansehen und Entwürfe gemeinsam mit der KI bearbeiten; dafür muss der Client **MCP Apps** unterstützen. Reine Text-MCP-Clients zeigen keine interaktive Oberfläche.
- Neue Homeegramme deaktiviert auf homee anlegen; vorhandene HGs gezielt bearbeiten, aktivieren/deaktivieren oder einzeln bzw. mehrere ausdrücklich ausgewählte HGs löschen.
- Freigegebene An/Aus-Geräte einschalten, ausschalten oder umschalten.
- Echte SHB-Serverautomationen mit den nativ unterstützten Auslösern, Bedingungen, Pfaden und Aktionen deaktiviert anlegen sowie separat aktivieren/deaktivieren. Sie laufen auf dem Server und können Geräte verschiedener Servermodule verbinden; Homeegramme laufen dagegen auf homee.

Schreibrechte sind einzeln freizugeben und standardmäßig aus. Neue Homeegramme und Serverautomationen werden **deaktiviert** gespeichert; bearbeitete HGs bleiben ebenfalls deaktiviert. Aktivieren ist ein eigener bewusster Auftrag und kein Play-Befehl. Nicht jede Möglichkeit des regulären App-Editors steht auch als MCP-Werkzeug bereit; die genauen Grenzen stehen in der [MCP-Anleitung](MCP.md).

### Beispielaufträge an die KI

- „Erkläre mir die Auslöser, Bedingungen und Aktionen von Homeegramm 503.“
- „Erstelle ein deaktiviertes Homeegramm: Bei Bewegung im Flur den ausgewählten Flurspot einschalten. Zeige mir vorher die Geräte und den Ablauf.“
- „Öffne den Homeegramm-Entwurf grafisch, damit wir ihn gemeinsam bearbeiten können.“
- „Lege eine deaktivierte Serverautomation an: Wenn der ausgewählte Sensor Bewegung meldet, schalte die ausgewählte Shelly-Lampe ein.“

Nur serverseitig vorhandene Daten werden bereitgestellt. Messwerte können Cachewerte sein; HomeKit-/Matter-Daten, die nur in der iOS-App vorliegen, werden nicht automatisch geteilt. Cloud-KI-Anbieter erhalten die angefragten Hausdaten. Der Client muss den Server erreichen können; eine private LAN-Adresse ist aus einer Cloud-KI nicht direkt erreichbar. Für entfernten Zugriff HTTPS über einen abgesicherten Zugang verwenden, keine ungeschützte Portfreigabe.

Zugriff und einzelne Rechte lassen sich in der App wieder entziehen; ein neuer Schlüssel widerruft den bisherigen. Details zu Werkzeugen, Freigaben, gemeinsamer Grafikansicht und Sicherheit: [MCP.md](MCP.md).

## Integrationen einrichten

Integrationen werden im Webportal unter **Integrationen** oder in der iOS-App unter **Lokaler Server** angelegt. Nicht benötigte Geräte können dort deaktiviert werden; ihre Werte bleiben erhalten.

### Shelly Gen2+, Plus Add-on und BLU

- Integration speichern; Geräte werden normalerweise automatisch gefunden.
- Falls die Suche nicht funktioniert, feste Shelly-IP-Adressen kommagetrennt eintragen.
- Bei aktivierter Shelly-Anmeldung das Gerätepasswort hinterlegen.
- Für BLU-Geräte eine Vorlage wählen, den 30-Sekunden-Lernmodus starten und den Sensor betätigen. Bei verschlüsseltem BTHome zusätzlich den 32-stelligen AES-Schlüssel eintragen.

### Philips Hue

- Bridge automatisch suchen lassen oder ihre IP-Adresse eintragen.
- Runde Taste auf der Bridge drücken.
- **Bridge-Taste drücken und verbinden** auswählen.

Die Kopplung bleibt im persistenten `data`-Ordner gespeichert.

### Bosch Smart Home

- IP-Adresse und einmalig das Systempasswort des Controllers eintragen.
- Controller in den Kopplungsmodus versetzen.
- **Controller koppeln** auswählen.

Controller II: Fronttaste kurz drücken. Controller I: Taste halten, bis die LEDs blinken. Die lokale API ist für private, nicht gewinnorientierte Nutzung vorgesehen.

### Bosch Home Connect

- Im Home Connect Developer Portal eine Anwendung mit Device Flow und den Scopes `IdentifyAppliance Monitor` anlegen.
- Client-ID und optional Client-Secret speichern.
- **Home Connect koppeln** wählen, den Code auf der Home-Connect-Seite eingeben und dort mit SingleKey ID anmelden.

Die SingleKey-ID-Zugangsdaten bleiben ausschließlich bei Home Connect; der SHB-Server speichert nur die erteilten OAuth-Tokens. Geräte und Livewerte werden anschließend serverseitig über den Home-Connect-SSE-Strom aktualisiert. Die erste Version dient ausschließlich der Anzeige und startet keine Programme.

### Sonos (lokal)

- Das Sonos-Modul benötigt kein Cloudkonto und findet Lautsprecher per SSDP im lokalen Netz.
- Wenn Docker oder ein VLAN Multicast blockiert, die IP-Adressen der Lautsprecher im Modul hinterlegen.
- Wiedergabe/Pause, Lautstärke, Stumm, Stop, Titel vor/zurück, Gruppenlautstärke, Bass, Höhen und Loudness stehen als schreibbare Attribute für Serverautomationen bereit.

Für Sprachausgabe wird die Audiodatei über gTTS erzeugt. Dafür ist Internet erforderlich und der Sprachtext wird extern verarbeitet; die Gerätesteuerung erfolgt lokal.

### Roborock

- E-Mail-Adresse des Roborock-Kontos speichern.
- Anmeldecode anfordern.
- Code aus der E-Mail eintragen und erneut speichern.

Die Anmeldung benötigt Internetzugriff zur Roborock-Cloud.

### homee

- IP-Adresse, Benutzername und Passwort eintragen.
- Empfohlen wird ein eigener homee-Benutzer für den Server.
- Bei aktivem Servermodus keine zweite direkte homee-Verbindung in der App verwenden.

### VELUX ACTIVE und MotionBlinds

- **VELUX ACTIVE:** E-Mail, Passwort und Abfrageintervall eintragen; Internetzugriff ist erforderlich.
- **MotionBlinds:** feste Gateway-IP und Secret Key eintragen. Docker muss mit `network_mode: host` laufen.

### go-e Charger

- IP-Adresse oder lokalen Hostnamen des Chargers eintragen.
- Falls abweichend, den HTTP-Port anpassen.

### Modbus TCP

- IP-Adresse, Port, Unit-ID und passendes Geräteprofil auswählen.
- Eigene Profile unter **Modbus-Templates verwalten** im Webportal oder im Template-Editor der App anlegen.
- Eigene Serverprofile werden persistent in `data/modbus-profiles` gespeichert.

Enthalten sind Profile für Victron GX/MPPT, SMA Sunny Boy, b-control/TQ EM300 und MENNEKES AMTRON.

## EnOcean USB300

Den stabilen USB-Pfad ermitteln:

```bash
ls -l /dev/serial/by-id/
```

Im Projektordner die vorhandene `.env` ergänzen oder eine neue anlegen. Auf dem Pi aktiviert `COMPOSE_FILE` die mitgelieferte EnOcean-Ergänzung auch für spätere Compose-Aufrufe:

```dotenv
COMPOSE_FILE=docker-compose.yml:docker-compose.enocean.yml
ENOCEAN_DEVICE=/dev/serial/by-id/usb-EnOcean_GmbH_EnOcean_USB_300_DB_SERIENNUMMER-if00-port0
```

Wenn `COMPOSE_FILE` bereits gesetzt ist, `docker-compose.enocean.yml` an die Liste anhängen. Bei eigenen Compose-Dateien auch die bisher verwendeten Dateien in der Liste behalten. Eine alte feste Zuordnung auf `/dev/enocean` aus eigenen Compose-Dateien entfernen.

Nach dem Wechsel den SHB-Container neu erstellen:

```bash
docker compose up -d --build --no-deps --force-recreate smarthomeboard-server
```

Die Ergänzung bindet das Linux-Geräteverzeichnis schreibgeschützt ein und erlaubt dem Container den Zugriff auf serielle USB-Geräte der Klasse `ttyUSB`. Der USB300 wird weiterhin anhand des konfigurierten Pfads ausgewählt. Dadurch startet Docker auch ohne Stick. Nach erneutem Einstecken den SHB-Container mit `docker compose restart smarthomeboard-server` neu starten, damit die Integration den Port öffnet.

In der EnOcean-Integration bleibt die Einstellung für die serielle Schnittstelle `/dev/enocean`. Bestehende Geräte und Einstellungen liegen weiter in `data`. Für neue Sensoren das EEP-Profil auswählen, den Lernmodus starten und den Sensor beziehungsweise Taster betätigen. Geräte können im Webportal unter `/setup/enocean` umbenannt, neu zugeordnet oder gelöscht werden.

## Z-Wave

Den stabilen Stick-Pfad mit `ls -l /dev/serial/by-id/` ermitteln. Danach `.env.example` kopieren und anpassen:

```bash
cp .env.example .env
nano .env
```

```dotenv
ZWAVE_DEVICE=/dev/serial/by-id/usb-Silicon_Labs_CP2102N_USB_to_UART_Bridge_Controller_SERIENNUMMER-if00-port0
ZWAVE_SESSION_SECRET=eine-lange-zufaellige-zeichenfolge
```

Z-Wave JS UI und SmartHomeBoard starten:

```bash
docker compose --profile zwave up -d --build
```

Einmalig `http://SERVER-IP:8091` öffnen und in Z-Wave JS UI:

1. Seriellen Port `/dev/zwave` kontrollieren.
2. S0- und S2-Sicherheitsschlüssel erzeugen und dauerhaft sichern.
3. Z-Wave-JS-WebSocket auf Port `3000` aktivieren.

Danach im SmartHomeBoard-Webportal eine Z-Wave-Integration mit `ws://127.0.0.1:3000` anlegen. Port `3000` und die Oberfläche auf Port `8091` nicht öffentlich freigeben. Den Ordner `zwave-store` regelmäßig sichern und niemals veröffentlichen.

Für spätere Updates weiterhin das Profil angeben:

```bash
git pull
docker compose --profile zwave up -d --build
```

## M5Paper

Die Firmware liegt unter [`m5paper-firmware`](m5paper-firmware) und enthält keine privaten Zugangsdaten.

1. Firmware aufspielen und WLAN am Display einrichten.
2. Den angezeigten Kopplungscode unter `http://SERVER-IP:8400/setup/displays` eingeben.
3. Name, Ansicht, Werte und Aktualisierungstakt konfigurieren.

## Push-Nachrichten

Für Push bei geschlossener App die Apple-APNs-Datei als `secrets/AuthKey.p8` ablegen und `.env` ergänzen:

```dotenv
SHB_APNS_TEAM_ID=DEINE_APPLE_TEAM_ID
SHB_APNS_KEY_ID=DEINE_APNS_KEY_ID
SHB_APNS_BUNDLE_ID=Michael.SmartHomeBoard
SHB_APNS_KEY_PATH=/run/secrets/AuthKey.p8
```

Danach `docker compose up -d --build` ausführen. iOS-Geräte registrieren sich nach erteilter Mitteilungserlaubnis automatisch. In Push-Texten stehen `{name}`, `{attribute}`, `{value}` und `{unit}` als Platzhalter zur Verfügung.

## Automationen

Automationen können im Webportal oder in der App erstellt werden. Serverfähige Auslöser, Bedingungen und Aktionen laufen auch ohne verbundenes iPad. iPad-spezifische Aktionen bleiben als lokale Automation gekennzeichnet.

## Sicherheit und Datensicherung

- `data`, `zwave-store`, `secrets` und `.env` regelmäßig sichern.
- Diese Ordner und Dateien niemals bei GitHub veröffentlichen.
- Serverports nicht direkt ins Internet freigeben; für externen Zugriff VPN oder TLS-Reverse-Proxy verwenden.
- API-Schlüssel, Zugangsdaten und APNs-Schlüssel nur im lokalen Server hinterlegen.

## Lizenz und Drittanbieter

Der eigene Projektcode und die eigene Dokumentation von Michael Mann stehen unter der [MIT-Lizenz](LICENSE), Copyright © 2026 Michael Mann. MIT erlaubt auch kommerzielle Weiterverwendung dieses eigenen Codes.

Abhängigkeiten, übernommene homee-Kataloginhalte und andere Fremdbestandteile behalten ihre eigenen Bedingungen. Insbesondere wird **Mutagen unter GPL-2.0-or-later** verwendet; das kombinierte Serverpaket ist daher nicht pauschal ausschließlich MIT-lizenziert. Die in der zugehörigen App verwendeten **homee-Grafiken sind mit Genehmigung der homee GmbH integriert** und werden durch die MIT-Lizenz nicht allgemein freigegeben.

Siehe [Lizenzumfang und Drittanbieterhinweise](THIRD_PARTY_NOTICES.md), einschließlich Python-Bibliotheken und M5Paper-Frameworks.
