# SELVE Home Server 2 für Home Assistant

<img src="custom_components/selve_home_server/brand/icon.png" alt="Symbol der Integration" width="96">

[English](README.md) | Deutsch

Bindet den SELVE Home Server 2 lokal in Home Assistant ein, ohne Cloud und ohne MQTT. Grundlage ist die [API-Dokumentation von SELVE](https://www.selve.de/service-downloads/software/).

> **Beta:** iveo läuft mit einem echten Home Server (Firmware 1.13.6). commeo-Rollläden und ihre Gruppen hat ein Nutzer mit Firmware 1.14.1 bestätigt. Alle anderen commeo-Geräte sind bisher nur gegen eine Simulation nach der SELVE-Dokumentation getestet. Rückmeldungen sind willkommen.

Dies ist ein privates Projekt und kein offizielles Produkt von SELVE.

Benötigt Home Assistant 2026.8 oder neuer.

## Installation

### Über den Marketplace (ab Home Assistant 2026.11)

[![In Home Assistant öffnen](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=Dennis1402&repository=selve-home-server-2&category=integration)

1. Klicke auf die Schaltfläche und füge das Repository hinzu.
2. Installiere **SELVE Home Server 2** und starte Home Assistant neu.

Vor Home Assistant 2026.11 fügst du das Repository in HACS als benutzerdefiniertes Repository vom Typ „Integration“ hinzu.

### Von Hand

Kopiere den Ordner `custom_components/selve_home_server` nach `/config/custom_components/` und starte Home Assistant neu.

### Einrichten

1. Öffne **Einstellungen > Geräte & Dienste > Integration hinzufügen** und wähle **SELVE Home Server 2**.
2. Wähle den gefundenen Server oder trage seine IP-Adresse ein. Das Passwort ist das Server-Passwort aus der App „SELVE Home“. Ohne Passwort bleibt das Feld leer.

## Was automatisch erkannt wird

| Gerät | In Home Assistant |
| --- | --- |
| commeo-Rollladen, -Faltladen, -Fenster | Antrieb mit Position |
| commeo-Jalousie | Jalousie mit Position, Lamellen schrittweise |
| commeo-Markise | Markise, „offen“ heißt ausgefahren |
| commeo-Zwischenstecker | Steckdose |
| commeo-Schaltaktor (Licht, Heizung, Kühlung, Schalter) | Schalter |
| commeo-Sensor | Temperatur, Wind, Helligkeit, Sonne, Regen, Batterie; nur vorhandene Werte |
| iveo-Gerät | Antrieb ohne Rückmeldung, umstellbar auf Zwischenstecker |
| Gruppen | Eigene Antriebe oder Schalter |

Bei commeo und Gruppen kommen die Namen aus dem Home Server. Neu eingelernte Geräte erscheinen von selbst. Benennst du eine Gruppe oder den Home Server um, übernimmt Home Assistant den Namen von selbst. Bei umbenannten commeo-Geräten musst du die Integration neu laden. Der neue Name erscheint dann nach etwa einer Minute.

Zu jedem commeo-Antrieb gibt es Meldungen für Funkverbindung, Hindernis und Überlastung, Schaltflächen für Position 1 und 2 und den Automatikbetrieb. Selten gebrauchte Entitäten sind zunächst deaktiviert.

## iveo: Antrieb oder Zwischenstecker

Der Home Server verrät bei iveo nicht, was angeschlossen ist. Deshalb erscheint jedes iveo-Gerät zunächst als Antrieb. Öffne bei einem Zwischenstecker die Geräteseite und stelle unter **Konfiguration** den **Gerätetyp** auf „Zwischenstecker oder Schalter“. Die Integration lädt danach kurz neu.

iveo-Zwischenstecker melden ihren Zustand nicht selbst. Angezeigt wird der letzte Zustand, den der Home Server kennt, oder der letzte Befehl aus Home Assistant. Wird anders geschaltet, ohne dass der Home Server es merkt, stimmt die Anzeige erst nach dem nächsten Schalten wieder.

Auch Namen liefert der Home Server bei iveo nicht. Benenne die Geräte über den Stift auf der Geräteseite um.

## Antriebe ohne Positionsmeldung

iveo-Antriebe melden keine Position. Die Integration kann sie aus der Laufzeit berechnen und den Antrieb zur passenden Zeit stoppen. Dafür braucht sie bei jedem Antrieb **Laufzeit auf** und **Laufzeit zu**. Miss sie mit der Lernfahrt oder trage sie auf der Geräteseite ein. Danach erscheint der Positionsregler. Mit 0 schaltest du die Berechnung wieder ab.

Auch eine iveo-Gruppe bekommt einen Positionsregler, sobald die Laufzeiten aller ihrer Antriebe bekannt sind. Jeder Antrieb wird dann einzeln gestartet und gestoppt. Deshalb fahren sie nicht ganz gleichzeitig.

### Lernfahrt

Damit misst du die Laufzeiten selbst. Du musst den Rollladen, die Markise oder das Fenster dabei sehen können.

1. Fahre den Antrieb in Home Assistant ganz auf oder ganz zu. Du kannst an beiden Enden beginnen.
2. Drücke auf der Geräteseite unter **Konfiguration** auf **Lernfahrt starten**. Der Antrieb fährt zum anderen Ende.
3. Drücke **Endlage erreicht**, sobald er am anderen Ende ist. Je nach Richtung wird **Laufzeit auf** oder **Laufzeit zu** gespeichert.
4. Wiederhole die Schritte 2 und 3. Jetzt fährt er zurück, und die andere Laufzeit wird gespeichert.

Stopp oder jeder andere Fahrbefehl bricht die Lernfahrt ab, ohne etwas zu speichern. Eine vollautomatische Messung ist bei iveo nicht möglich, weil die Antriebe nicht melden, wann sie angekommen sind.

Stimmt die Position nicht, fahre den Antrieb einmal ganz auf oder zu.

Meldet der Server auch bei commeo keine brauchbare Position, schalte in den Optionen **Position berechnen** ein. Sind für einen commeo-Antrieb schon Laufzeiten gespeichert und die Option ist aus, weist dich eine Meldung unter **Einstellungen > Reparaturen** darauf hin. Meldet der Server die richtigen Positionen, kannst du diese Meldung ignorieren.

Fahrten mit dem Handsender sieht der Home Server bei iveo nicht. Die berechnete Position stimmt dann erst nach der nächsten vollen Fahrt wieder.

### Position 1 und 2

Sobald die Laufzeiten bekannt sind, merkt sich Home Assistant bei iveo zwei eigene Positionen:

1. Fahre den Antrieb an die gewünschte Stelle.
2. Drücke auf der Geräteseite **Als Position 1 speichern**.
3. **Position 1 anfahren** fährt ihn ab jetzt dorthin.

Unter **Konfiguration** zeigt **Position 1**, wohin die Schaltfläche fährt. Dort kannst du den Wert auch direkt eintragen oder ändern, ohne den Antrieb zu bewegen. Zum Löschen gibt es die Aktion **Gespeicherte Position löschen** (`selve_home_server.clear_saved_position`) unter **Entwicklerwerkzeuge > Aktionen** oder in einer Automation. Wähle als Ziel die Entität **Position 1** oder **Position 2**. Solange nichts gespeichert ist, ist **Position 1 anfahren** nicht verfügbar.

Diese Positionen gelten nur in Home Assistant, nicht für Handsender. Ohne Laufzeiten nutzen die Schaltflächen stattdessen die Zwischen- und Lüftungsposition im Antrieb, beim Speichern und beim Anfahren. Wo der Antrieb stehen bleibt, meldet iveo nicht.

Bei commeo speichert der Antrieb die Positionen selbst, und sie gelten auch für Handsender. Ob und wo eine gespeichert ist, verrät der Home Server nicht. Deshalb bleiben die Schaltflächen dort immer verfügbar. Die Sensoren **Position 1** und **Position 2** zeigen, was zuletzt über Home Assistant gespeichert wurde, sonst „Unbekannt“. Diese Sensoren sind zunächst deaktiviert. Aktiviere sie bei Bedarf auf der Geräteseite. Die Schaltflächen **Als Position 1 speichern** und **Als Position 2 speichern** sind immer da. Speicherst du danach mit dem Handsender eine andere Position, erfährt Home Assistant das nicht. Mit **Position berechnen** und Laufzeiten verhält sich ein commeo-Antrieb hier wie einer von iveo.

Wird die Position gemeldet oder berechnet, geht das Speichern nur, wenn der Antrieb steht und seine Position bekannt ist. Sonst erscheint eine Fehlermeldung, und die alte Position bleibt.

## Optionen

| Option | Wirkung |
| --- | --- |
| Abfrageintervall | 5 bis 300 Sekunden, Standard 15. Bei Bewegung wird alle 2 Sekunden abgefragt, oder alle 10 Sekunden, wenn der Server langsam antwortet. |
| Gruppen übernehmen | Zeigt SELVE-Gruppen als eigene Geräte. |
| Position berechnen | Nur für commeo: nutzt die Laufzeit statt der gemeldeten Position. |
| Position umkehren | Falls 0 % und 100 % vertauscht sind. |
| Schaltzustand umkehren | Falls commeo-Zwischenstecker „an“ statt „aus“ zeigen. |

## Bekannte Grenzen

- Homematic-IP-Geräte am Home Server beschreibt die API nicht. Sie werden übersprungen.
- Netzwerksuche und Änderungsmeldungen per UDP (Ports 1901 und 1902) stehen nicht in der SELVE-Dokumentation. Klappen sie nicht, reichen IP-Adresse und Abfrage. Sind die Ports beim Start belegt, versucht die Integration es von selbst noch einmal.
- Antwortet der Home Server nicht, behalten die Geräte 60 Sekunden lang ihren letzten Zustand, und ein Befehl, der nicht ankommt, führt zu einer Fehlermeldung. Danach sind die Geräte nicht verfügbar, und die Integration fragt immer seltener nach, im Abstand von höchstens 60 Sekunden. So lange kann es dauern, bis sie wieder da sind.
- Fahren viele Antriebe, kann der Home Server überlastet sein und Befehle ablehnen. Einen abgelehnten commeo-Befehl schickt die Integration nach 2 Sekunden noch einmal, außer bei einzelnen Schritten. Antwortet der Server nicht rechtzeitig, bekommt ein commeo-Antrieb oder eine commeo-Gruppe die Bewegung oder den Stopp noch einmal.

## Sicherheit

- **Passwort:** Die API des Home Servers kennt keine Verschlüsselung. Das Passwort wird bei jeder Anfrage im Klartext übertragen, und wer den Verkehr in deinem Netz mitlesen kann, kann es lesen. Das lässt sich in der Integration nicht ändern. Verwende ein Passwort, das du sonst nirgends benutzt.
- **Netzwerk:** Mach den Home Server nicht aus dem Internet erreichbar, zum Beispiel über eine Portfreigabe. Wenn du ein eigenes Netz für Smart-Home-Geräte hast, gehört er dorthin, zusammen mit einer Regel, die Home Assistant den Zugriff erlaubt.
- **Speicherung:** Wie jede Integration legt auch diese das Passwort in der Konfiguration von Home Assistant ab, und damit in den Backups. Verschlüssele deine Backups.
- **UDP:** Home Assistant lauscht auf den Ports 1901 und 1902 auf Änderungsmeldungen. Eine Meldung löst nur eine frühere Abfrage aus, und nur eine begrenzte Zahl davon zählt.
- Die Integration schreibt weder das Passwort noch Funkadressen ins Protokoll oder in die Diagnosedatei. Es gibt keine Verbindung zu einer Cloud und keine Telemetrie.

## Fehlersuche

- **Gerät fehlt oder ist falsch erkannt:** Lade unter **Geräte & Dienste > SELVE Home Server 2 > Diagnose herunterladen** die Diagnosedatei und hänge sie an eine [Fehlermeldung](https://github.com/Dennis1402/selve-home-server-2/issues). Sie enthält die Rohdaten aller Geräte. Passwort, Netzwerkdaten und Gruppennamen sind geschwärzt, die Funkadressen durch Nummern ersetzt. Home Assistant selbst ergänzt allgemeine Angaben wie seine Version, die Zeitzone und die Liste deiner benutzerdefinierten Integrationen.
- **Neue IP-Adresse:** Die Integration übernimmt sie, sobald Home Assistant sie per DHCP sieht, die alte Adresse nicht mehr antwortet und sich der Server an der neuen ohne Passwort ausweist. Sonst hilft **Neu konfigurieren**.
- **Passwort geändert oder entfernt:** Lehnt der Home Server das gespeicherte Passwort ab, fragt Home Assistant nach dem neuen. Verlangt er keines mehr, entfernst du es über **Neu konfigurieren**.

## Entfernen

Lösche den Eintrag unter **Geräte & Dienste** und entferne die Integration im Marketplace, oder lösche den Ordner `custom_components/selve_home_server`. Starte Home Assistant danach neu.

## Entwicklung

Die Tests laufen gegen einen simulierten Home Server (`tests/gateway.py`), der sich an die SELVE-Dokumentation hält.

| Befehl | Was er prüft | Braucht |
| --- | --- | --- |
| `python -m pytest` | Auswertung, Adressen und UDP | `homeassistant` |
| `python -m pytest` | Zusätzlich alle Geräte, Positionen und Ausfälle in Home Assistant (`tests/ha`) | `pytest-homeassistant-custom-component` |
| `python -m tests.smoke` | Startet ein vollständiges Home Assistant mit der Integration | `homeassistant` in einer virtuellen Umgebung |

GitHub führt alles bei jedem Push und Pull Request aus, zusammen mit hassfest, Ruff, mypy, Bandit und pip-audit.

## Lizenz

[MIT](LICENSE)
