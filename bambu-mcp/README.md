# Bambu Studio ↔ Claude (MCP-Server)

Claude kann damit Filament- und Prozess-Presets von Bambu Studio lesen und anlegen und Druckdateien prüfen.
Ziel: maximale Effizienz ohne Spaghetti und andere Druckfehler.
Nur Python 3.10+ nötig, keine weiteren Pakete.

## Werkzeuge

| Tool | Zweck |
|---|---|
| `bambu_status` | Drucker/Düse, gewählte Presets, eigene Presets, läuft Bambu Studio? |
| `search_presets` / `get_preset` | Filament- (`kind=filament`) oder Prozess-Presets (`kind=process`) suchen und effektiv lesen |
| `create_preset` / `delete_preset` | Eigenes Preset anlegen/ersetzen (mit Backup) bzw. ins Backup verschieben |
| `list_print_files` | Zuletzt in Bambu Studio geöffnete Projekte + neueste .3mf/.stl/.gcode |
| `analyze_print_file` | Geometrie-Prüfung pro Platte/Objekt + Vorschläge + Slicer-Warnungen + G-Code-Statistik |
| `apply_settings_to_3mf` | Schreibt **eine Kopie** `<name>_Claude.3mf` mit neuen Projekt-/Objekt-Einstellungen |
| `slice_print_file` | Slict wirklich mit Bambu Studio (im Hintergrund): exakte Zeit + Gramm, vorher/nachher |
| `suggest_orientation` / `apply_orientation` | Beste Lage (Stützen, Auflage, Höhe, Kippen, Festigkeit), echt geprüft; gedrehte Kopie `<name>_gedreht.3mf` |
| `plate_fill` / `export_plate_fill` | Wie viele Kopien passen auf die Platte, Zeit pro Teil; Projekt `<name>_xN.3mf` speichern |

## Was die Analyse erkennt

- **Waben / dünne Wände**: Wandstärke je Schicht (2·Fläche/Umfang), Gleichmäßigkeit → Arachne, passende Wandanzahl, exakte Linienbreite
- **Kippen/Ablösen** (häufigste Spaghetti-Ursache): Schlankheit des Teils und einzeln stehender Säulen, Kontaktfläche, Schwerpunkt → Brim, sanftere Beschleunigung, Z-Hop
- **Viele Zellen/Inseln**: Leerfahrten → Wände nicht queren, Z-Hop, Naht ausrichten
- **Überhänge**: unterscheidet Brücken/kurze Auskragungen von frei hängenden Flächen → Support nur wenn nötig (Tree)
- **Schichtzeit**: grobe Schätzung → Kühlung bzw. mehrere Teile pro Platte
- **Objekt-Overrides** in der Datei, **Slicer-Warnungen**, bei geslicten Dateien Retractions/Leerfahrten aus dem G-Code

## Stabilität markieren

Im Objektnamen in Bambu Studio (oder im Platten- bzw. Dateinamen) ein Tag ergänzen, oder Claude im Chat sagen, welches Teil halten muss:

| Tag | Wirkung |
|---|---|
| `#deko` | 2 Wände, Lightning 8 % – minimaler Verbrauch |
| `#normal` | 2 Wände, Gyroid 15 % |
| `#stabil` | 4 Wände, 5/4 Deck-/Bodenschichten, Gyroid 20 % (große Teile: Adaptive Cubic) |
| `#max` | 6 Wände, 6/5 Schichten, Gyroid 35 % |

Lastart anhängen: `-druck` (Cubic/Adaptive Cubic, +1 Deck/Boden), `-biegung` (+1 Wand, Gyroid), `-zug`, `-schlag` (Gyroid).
Beispiel: `Wandhalter #stabil-biegung`.

Grundsätze: Wände vor Infill, Infill selten über 35–40 %, dünne Bereiche massiv aus Wänden.
Pro Objekt gibt es eine Materialschätzung (aktuell / Vorschlag / „einfach 60 % Infill“).
Die Werte landen per `apply_settings_to_3mf` nur bei den markierten Objekten.

## Einrichten

Claude Code:

```bash
claude mcp add -s user bambu-studio -- python "<Pfad>\bambu_mcp.py"
```

Claude Desktop (Chat), in `claude_desktop_config.json`:

```json
{ "mcpServers": { "bambu-studio": { "command": "python", "args": ["<Pfad>\\bambu_mcp.py"] } } }
```

## Hinweise

- Neue Presets erscheinen erst nach einem Neustart von Bambu Studio.
- Die Originaldatei wird nie verändert; Backups ersetzter/gelöschter Presets liegen in `%APPDATA%\BambuStudio\claude_backups`.
- Die Vorschläge sind Regeln, keine Garantie. Nach dem Slicen immer die Vorschau prüfen.
- Echt-Slicen, Ausrichtung und Platte füllen brauchen eine installierte Bambu-Studio-Version (Kommandozeile `bambu-studio.exe`). Gerechnet wird immer mit Kopien in einem Temp-Ordner.
