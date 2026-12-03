# SliceMate – Druckassistent für Bambu Studio

Desktop-App (Windows) und MCP-Server, die Druckdateien prüfen und Bambu-Studio-Profile passend einrichten.
Ziel: maximale Effizienz und Stabilität bei minimalem Materialverbrauch, ohne Spaghetti.

> **English:** SliceMate is a Windows companion app for Bambu Studio. It checks 3MF/STL files (tipping, thin walls,
> overhangs, honeycombs), suggests settings and strength-optimized infill, really slices with Bambu Studio in the
> background (exact time/grams, best orientation, plate filling) and keeps a rated print history.
> The interface can be switched to English (Settings → Design). Claude features are optional.

## Download

Fertige `SliceMate.exe` unter **[Releases](../../releases)** herunterladen und starten – keine Installation nötig.

**Voraussetzungen:** Windows 10/11 · [Bambu Studio](https://bambulab.com/de/download/studio) (für Profile, Echt-Slicen, Ausrichtung, Platte füllen)
· Microsoft Edge WebView2 (bei Windows 11 schon dabei). Claude ist optional (Claude Desktop mit Abo oder eigener API-Schlüssel).

Windows SmartScreen kann beim ersten Start warnen, weil die Datei nicht signiert ist („Weitere Informationen → Trotzdem ausführen“).

## Inhalt

| Ordner | Was |
|---|---|
| `app/` | Quellcode der App (Oberfläche in `app/ui/index.html`) |
| `bambu-mcp/` | Kern: Analyse, Stabilitäts-Profile, Preset-Werkzeuge, Echt-Slicen; auch als MCP-Server für Claude nutzbar |
| `.github/workflows/` | Baut die `SliceMate.exe` automatisch auf GitHub, sobald ein Versions-Tag (z.B. `v1.1.0`) hochgeladen wird |
| `docs/GITHUB.md` | Anleitung: Projekt mit GitHub verbinden, hochladen, Releases veröffentlichen |

## Die App

- **Übersicht** – erkennt Drucker, Düse und Hotend aus Bambu Studio; manuell änderbar (alle Bambu-Modelle, 0.2–0.8 mm, Standard/High Flow …)
- **Druckdatei prüfen** – oben Drucker/Düse/Hotend und Filament wählen oder aus Bambu Studio übernehmen. Die AMS-Belegung
  (Stand der letzten Synchronisierung in Bambu Studio) wird als Slots angezeigt, pro Slot mit passenden System- und eigenen Profilen.
  Die Filament-Slots der Datei werden automatisch dem passenden AMS-Filament zugeordnet und können beim Speichern übernommen werden.
  Alternativ „Manuell belegen“: Slots selbst füllen (Farbe + Profil aus Bibliothek, Filamentart oder eigenem Filament) – wird pro Drucker gespeichert.
  „Eigenes Filament“ legt ein eigenes Profil an (Basis = Filamentart, nur Abweichungen werden gespeichert); eigene Profile lassen sich auf der Filament-Seite bearbeiten.
  Geprüft wird: Kippgefahr, Waben/dünne Wände, Zellen, frei hängende Flächen, Schichtzeit.
  Pro Objekt Stabilität (Deko/Normal/Stabil/Maximal) und Belastung wählen. Ergebnis per Klick als Kopie `…_Claude.3mf` speichern.
- **Filament** – Hersteller → Filament wählen (eingebaute Liste gängiger Hersteller mit Temperatur, Bett, Dichte; Bambu Lab = offizielle Profile),
  Werte prüfen und als eigenes Profil speichern; oder „Komplett eigenes anlegen“. Die Liste steht in `app/filament_db.json` und lässt sich erweitern.
- **Prozess-Profil speichern** – die angehakten Empfehlungen (+ Stabilität) als eigenes Prozess-Profil, Werte vorher anpassbar.
  Speicherart (wird gemerkt, gilt auch für eigene Filamente und Claude-Aufträge): **direkt in Bambu Studio**, **als JSON-Datei**
  (Dokumente\SliceMate Profile – in Bambu Studio über Datei → Importieren → Konfigurationen importieren; sicher bei Cloud-Sync) oder **beides**.
- **Mit Claude weitermachen** – jede Claude-Aktion (z.B. „Prozess-Profil mit Claude anlegen“) öffnet einen Dialog mit dem fertigen Auftrag.
  Wahl: **Claude Desktop** (Abo, keine API-Kosten – Auftrag wird kopiert, Claude Desktop öffnet sich, Strg+V) oder **SliceMate-Chat** (API-Schlüssel).
  Der Dialog prüft, ob die bambu-studio-Anbindung in Claude Desktop eingetragen ist, und trägt sie auf Wunsch ein (benötigt Python).
- **Claude fragen** – Chat, der deinen Drucker und die geöffnete Datei kennt. Schreibende Aktionen nur nach Klick auf „Erlauben“.
- **Material & Kosten** – in der Analyse Gramm und Euro aktuell vs. mit Empfehlungen/Stabilität (bei geslicten Dateien mit echtem Slicer-Gewicht).
  Klick auf den Preis: eigenen €/kg-Preis eintragen (statt Listenpreis aus dem Profil) – pro Filament oder als Standard für alle; nur in SliceMate gespeichert.
- **Fehlerhilfe** – Fehlerbild wählen (Spaghetti, Verzug, Fäden, Lagentrennung, Überhänge, Blobs, Lücken, erste Schicht, Wellen) →
  Ursachen, Tipps und konkrete Änderungen auf Basis deiner Profile; als neue Profile speicherbar (Originale bleiben).
- **Datei hineinziehen** – 3MF/STL/G-Code einfach ins Fenster ziehen, oder wie gewohnt „Datei auswählen …“.
- **Sicherungen** (Einstellungen) – automatisch gesicherte Profile ansehen und wiederherstellen.
- **Mit Bambu Studio nachrechnen** (in der Analyse; braucht installiertes Bambu Studio, läuft unsichtbar im Hintergrund):
  - **Echt slicen** – exakte Druckzeit, Gramm und Kosten: so wie die Datei ist vs. mit den angehakten Empfehlungen.
  - **Beste Lage** – dreht das Modell in alle sinnvollen Lagen, bewertet Stützfläche, Auflage, Höhe, Kippgefahr und Festigkeit (je Lastart)
    und slict die besten echt (immer mit Stützen, fairer Vergleich). Bei einem Objekt: „Gedreht speichern“ → `…_gedreht.3mf`.
  - **Platte füllen** – wie viele Kopien passen drauf und wie viel Zeit spart das pro Teil; als Projekt `…_xN.3mf` speicherbar.
- **Verlauf** – jede gespeicherte Kopie landet automatisch hier (oder „Im Verlauf merken“). Nach dem Druck „Gut“ oder „Problem“ + Fehlerbild.
  In der Analyse zeigt **Deine Erfahrung** bewährte Werte und Fehler, die sich bei Drucker + Filament wiederholen – ohne KI, nur lokal.
- **Sprache** (Einstellungen → Design) – Deutsch oder English.
- **Auto-Update** (Einstellungen → Updates) – SliceMate fragt bei GitHub nach neuen Versionen und installiert sie auf Knopfdruck
  (Download wird geprüft, die .exe ausgetauscht, SliceMate startet neu; Einstellungen und Verlauf bleiben).
- **Hilfe** – kleine **?** an den wichtigsten Stellen: Drüberfahren zeigt die Erklärung, Klick hält sie offen (Esc schließt).
- **Design** (Einstellungen) – Dunkel / Hell / wie Windows und Akzentfarbe (Vorlagen oder eigene Farbe).
- **Einstellungen** – eigenen Anthropic-API-Schlüssel eintragen (wird mit Windows verschlüsselt), Modell und Gründlichkeit wählen

### Weitergeben

Die `SliceMate.exe` kann einfach kopiert werden. Jede Person trägt unter *Einstellungen* bei Bedarf ihren eigenen
API-Schlüssel ein (console.anthropic.com → API Keys). Gespeichert wird pro Windows-Benutzer in `%APPDATA%\SliceMate`
(Einstellungen, Preise, Verlauf). Bei Startproblemen steht der Grund in `%APPDATA%\SliceMate\error.log`.

### Selbst bauen

Python 3.12 (Windows):

```
pip install -r requirements.txt
app\build.bat
```

Das Ergebnis liegt in `dist\SliceMate.exe`. Hinweis: Der Ordnerpfad darf nicht zu lang sein (Windows-Grenze 260 Zeichen),
sonst schlägt `pip install` in einer venv fehl.

Für die Entwicklung im Browser: `python app\devserver.py 8765` und `http://localhost:8765` öffnen.

### Datenschutz

SliceMate arbeitet lokal. Daten gehen nur an Anthropic, wenn du eine Claude-Funktion benutzt.
Die Update-Suche fragt nur bei GitHub nach der neuesten Version (abschaltbar) und sendet nichts über dich.
Zugangsdaten deines Druckers liest SliceMate nicht aus.

## MCP-Server (für Claude Desktop / Claude Code)

Siehe `bambu-mcp/README.md`.

## Lizenz und Hinweis

Copyright © 2026 ssssonnyyyy

SliceMate ist freie Software unter der **GNU General Public License v3.0** (siehe `LICENSE`): Du darfst es nutzen,
verändern und weitergeben. Wer eine veränderte Version weitergibt, muss deren Quellcode ebenfalls unter der GPL-3.0
offenlegen. Es gibt keine Gewährleistung.

SliceMate ist ein unabhängiges Projekt und steht in keiner Verbindung zu Bambu Lab
oder Anthropic. „Bambu Lab“ und „Bambu Studio“ sind Marken ihrer Inhaber. Nutzung auf eigene Gefahr – Einstellungen
vor dem Druck in der Bambu-Studio-Vorschau prüfen.
