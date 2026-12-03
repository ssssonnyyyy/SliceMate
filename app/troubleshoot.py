"""Fehlerbild-Assistent: Symptom -> Ursachen, Tipps und konkrete Profiländerungen (auf Basis der aktuellen Werte)."""
import bambu_mcp as core

HOT_MATERIALS = ("ABS", "ASA", "PC", "PA", "PET-CF", "PPA")


def _first(v, default=None):
    if isinstance(v, list):
        v = next((x for x in v if x not in ("nil", "")), None)
    if v in (None, "nil", ""):
        return default
    return v


def _num(v, default=None):
    try:
        return float(str(_first(v, default)).rstrip("%"))
    except (TypeError, ValueError):
        return default


def _fmt(x):
    return str(int(x)) if float(x).is_integer() else str(round(x, 2))


SYMPTOMS = {
    "spaghetti": {"title": "Spaghetti / Teil hat sich gelöst", "icon": "🍝",
                  "summary": "Das Teil hat sich vom Bett gelöst oder ist umgekippt, danach druckt die Düse in die Luft."},
    "warping": {"title": "Verzug / Ecken heben sich", "icon": "📐",
                "summary": "Ecken oder Kanten biegen sich nach oben, meist bei großen, flachen Teilen."},
    "stringing": {"title": "Fäden zwischen Teilen", "icon": "🕸️",
                  "summary": "Feine Fäden oder Härchen zwischen getrennten Bereichen (z.B. zwischen Waben-Zellen)."},
    "layers": {"title": "Lagentrennung / Risse", "icon": "💥",
               "summary": "Schichten haften schlecht aneinander, das Teil bricht entlang der Schichten."},
    "overhang": {"title": "Überhänge hängen durch / rollen hoch", "icon": "🌉",
                 "summary": "Überhänge oder Brücken hängen durch oder biegen sich hoch - die Düse kann daran hängenbleiben."},
    "blobs": {"title": "Pickel, Blobs, sichtbare Naht", "icon": "🔘",
              "summary": "Kleine Knubbel oder eine deutliche Linie an der Stelle, wo jede Schicht beginnt."},
    "underextrusion": {"title": "Lücken / zu wenig Material", "icon": "🕳️",
                       "summary": "Dünne, lückenhafte Wände oder Löcher in Deckflächen."},
    "firstlayer": {"title": "Erste Schicht haftet nicht / Elefantenfuß", "icon": "🦶",
                   "summary": "Erste Schicht löst sich, ist ungleichmäßig oder unten nach außen gequetscht."},
    "ringing": {"title": "Wellen / Geisterbilder an Kanten", "icon": "〰️",
                "summary": "Wellenmuster neben Ecken oder Schriftzügen (Ringing/Ghosting)."},
}


def list_symptoms():
    return [{"id": k, **v} for k, v in SYMPTOMS.items()]


def diagnose(symptom: str, filament: str | None, process: str | None, machine: str | None, hotend: str | None):
    if symptom not in SYMPTOMS:
        raise ValueError("Unbekanntes Fehlerbild")
    f = core.resolve(filament, "filament") if filament else {}
    p = core.resolve(process, "process") if process else {}
    m = core.resolve(machine, "machine") if machine else {}
    ftype = str(_first(f.get("filament_type"), "PLA")).upper()
    hot = any(x in ftype for x in HOT_MATERIALS)
    var = f.get("filament_extruder_variant") or []
    vi = var.index(hotend) if hotend in var else 0

    def fval(k, default=None):
        v = f.get(k)
        if isinstance(v, list) and len(v) == len(var) and vi < len(v) and v[vi] not in ("nil", ""):
            return _num(v[vi], default)
        return _num(v, default)

    changes, causes, tips = [], [], []

    def ch(kind, key, label, new, why, cur=None):
        if isinstance(new, str):
            src = f if kind == "filament" else p
            cur_s = _first(src.get(key))
            if cur_s == new:
                return
            changes.append({"kind": kind, "key": key, "label": label, "current": cur_s, "new": new, "why": why})
            return
        cur_v = cur if cur is not None else (fval(key) if kind == "filament" else _num(p.get(key)) if kind == "process" else None)
        if cur_v is not None and isinstance(new, (int, float)) and abs(cur_v - new) < 1e-9:
            return
        changes.append({"kind": kind, "key": key, "label": label,
                        "current": None if cur_v is None else _fmt(cur_v),
                        "new": _fmt(new) if isinstance(new, (int, float)) else str(new), "why": why})

    temp = fval("nozzle_temperature", 220)
    tlow, thigh = fval("nozzle_temperature_range_low", temp - 20), fval("nozzle_temperature_range_high", temp + 20)
    bed = fval("textured_plate_temp", 55)
    retract = fval("filament_retraction_length") or _num(m.get("retraction_length"), 0.8)
    fan_max = fval("fan_max_speed", 100)
    fan_min = fval("fan_min_speed", 50)

    if symptom == "spaghetti":
        causes += ["Zu wenig Haftung (Fett/Staub auf der Platte, zu kalt, kleine Auflagefläche)",
                   "Hohe, schmale Teile wackeln und kippen bei schnellen Bewegungen",
                   "Hochgebogene Kanten - die Düse stößt dagegen und reißt das Teil ab"]
        ch("process", "brim_type", "Brim-Art", "outer_only", "Brim vergrößert die Haftfläche.", cur=None)
        ch("process", "brim_width", "Brim-Breite", max(_num(p.get("brim_width"), 5), 8), "Mindestens 8 mm hält auch schmale Teile sicher.")
        ch("filament", "textured_plate_temp", "Bett (Texturiert)", min(bed + 5, 110), "Etwas wärmer = bessere Haftung.")
        ch("filament", "hot_plate_temp", "Bett (Glatt)", min(fval("hot_plate_temp", bed) + 5, 110), "Etwas wärmer = bessere Haftung.")
        ch("process", "initial_layer_speed", "Geschwindigkeit 1. Schicht", min(_num(p.get("initial_layer_speed"), 50), 30), "Langsame erste Schicht drückt sich besser an.")
        ch("process", "outer_wall_acceleration", "Beschleunigung Außenwand", min(_num(p.get("outer_wall_acceleration"), 5000), 2000), "Weniger Ruck auf hohe Teile.")
        tips += ["Platte mit warmem Wasser und Spülmittel reinigen (Fingerabdrücke!)", "Bei kleinen/hohen Teilen Klebestift dünn auftragen",
                 "In SliceMate die Datei prüfen - Kippgefahr wird pro Objekt erkannt", "Z-Hop (Druckerprofil) verhindert Anstoßen an hochgebogenen Kanten"]
    elif symptom == "warping":
        causes += ["Material schrumpft beim Abkühlen (stark bei ABS/ASA/PC/PA, auch bei großem PETG)", "Zu viel Kühlung oder Zugluft", "Zu kaltes Bett"]
        ch("process", "brim_type", "Brim-Art", "outer_only", "Brim hält die Ecken unten.", cur=None)
        ch("process", "brim_width", "Brim-Breite", max(_num(p.get("brim_width"), 5), 10), "Mindestens 10 mm Brim gegen Ecken-Verzug.")
        ch("filament", "textured_plate_temp", "Bett (Texturiert)", min(bed + 5, 110), "Wärmeres Bett reduziert Spannung in den unteren Schichten.")
        if hot:
            ch("filament", "fan_max_speed", "Lüfter max", max(fan_max - 30, 10), f"{ftype} braucht wenig Kühlung.")
            ch("filament", "fan_min_speed", "Lüfter min", max(fan_min - 20, 0), f"{ftype} braucht wenig Kühlung.")
            tips += ["Druckraum geschlossen halten (Tür/Deckel zu), vorher 10 Min aufheizen"]
        ch("filament", "close_fan_the_first_x_layers", "Lüfter aus für erste Schichten", 3, "Untere Schichten bleiben warm und haften.")
        tips += ["Zugluft vermeiden (Fenster, Klimaanlage)", "Große flache Teile: Ecken mit kleinen Scheiben (Mouse Ears) ergänzen"]
    elif symptom == "stringing":
        causes += ["Feuchtes Filament (häufigste Ursache bei PETG, TPU, PA)", "Düse zu heiß", "Zu wenig Rückzug oder Leerfahrten quer über Lücken"]
        ch("filament", "nozzle_temperature", "Düse", max(temp - 5, tlow), "5 °C kühler = dünnflüssiger tropft weniger nach.")
        ch("filament", "filament_retraction_length", "Retraction", round(min(retract + 0.2, 2.0), 2), "Etwas mehr Rückzug zieht das Material zurück.", cur=retract)
        ch("filament", "filament_wipe", "Wischen beim Rückzug", 1, "Düse wischt am Bauteil ab statt Fäden zu ziehen.", cur=_num(f.get("filament_wipe")) if _first(f.get("filament_wipe")) else _num(m.get("wipe"), 0))
        ch("process", "reduce_crossing_wall", "Wände nicht kreuzen", 1, "Leerfahrten bleiben innerhalb des Teils.", cur=_num(p.get("reduce_crossing_wall"), 0))
        tips += ["Filament trocknen (PLA 50 °C/6 h, PETG 65 °C/6 h, TPU 55 °C/8 h)", "Feine Fäden lassen sich mit Heißluft kurz wegföhnen"]
    elif symptom == "layers":
        causes += ["Zu kalt gedruckt", "Zu viel Kühlung", "Zu schnell für den Volumenfluss", "Bei ABS/ASA: Zugluft"]
        ch("filament", "nozzle_temperature", "Düse", min(temp + 10, thigh), "Heißer = Schichten verschmelzen besser.")
        ch("filament", "fan_max_speed", "Lüfter max", max(fan_max - 20, 20 if not hot else 5), "Weniger Kühlung stärkt die Schichthaftung.")
        ch("filament", "filament_max_volumetric_speed", "Max. Volumenfluss", max(round(fval("filament_max_volumetric_speed", 15) * 0.8, 1), 5), "Langsamer = mehr Zeit zum Verschmelzen.")
        tips += ["Teil so drehen, dass die Last entlang der Schichten wirkt", "Für Stabilität in SliceMate „#stabil“ markieren"]
    elif symptom == "overhang":
        causes += ["Zu wenig Kühlung an Überhängen", "Zu schnell an Überhängen", "Überhang zu flach ohne Support"]
        ch("filament", "overhang_fan_speed", "Lüfter bei Überhängen", 100, "Volle Kühlung hält Kanten flach.")
        ch("process", "enable_overhang_speed", "Langsamer an Überhängen", 1, "Bambu bremst automatisch an steilen Überhängen.")
        ch("filament", "nozzle_temperature", "Düse", max(temp - 5, tlow), "Etwas kühler erstarrt schneller.")
        tips += ["In SliceMate prüfen: frei hängende Flächen werden erkannt (Support nur wo nötig)", "Teil drehen, sodass weniger Überhang entsteht"]
    elif symptom == "blobs":
        causes += ["Druck baut sich am Schichtanfang auf (Naht)", "Feuchtes Filament", "Zu heiß"]
        ch("process", "seam_position", "Nahtposition", "back", "Naht auf die Rückseite - unsichtbarer.", cur=None)
        ch("filament", "filament_wipe", "Wischen beim Rückzug", 1, "Wischen reduziert Knubbel an der Naht.", cur=_num(f.get("filament_wipe")) if _first(f.get("filament_wipe")) else _num(m.get("wipe"), 0))
        ch("filament", "nozzle_temperature", "Düse", max(temp - 5, tlow), "Etwas kühler = weniger Nachtropfen.")
        tips += ["Pressure Advance kalibrieren (Bambu Studio → Kalibrierung)", "Filament trocknen"]
    elif symptom == "underextrusion":
        causes += ["Volumenfluss zu hoch für Düse/Temperatur", "Teilweise verstopfte Düse", "Feuchtes oder ungleichmäßiges Filament", "Flow-Ratio zu niedrig"]
        ch("filament", "filament_max_volumetric_speed", "Max. Volumenfluss", max(round(fval("filament_max_volumetric_speed", 15) * 0.8, 1), 5), "Weniger Durchsatz, damit die Düse hinterherkommt.")
        ch("filament", "nozzle_temperature", "Düse", min(temp + 5, thigh), "Heißer = fließt leichter.")
        tips += ["Flow-Ratio kalibrieren (Bambu Studio → Kalibrierung)", "Düse auf Verstopfung prüfen (Cold Pull)", "Filament trocknen, Spule auf Knoten prüfen"]
    elif symptom == "firstlayer":
        causes += ["Verschmutzte Platte", "Falsche Plattentemperatur", "Erste Schicht zu schnell", "Elefantenfuß: zu heiß/zu stark angedrückt"]
        ch("filament", "textured_plate_temp", "Bett (Texturiert)", min(bed + 5, 110), "Haftet die 1. Schicht nicht: 5 °C wärmer.")
        ch("process", "initial_layer_speed", "Geschwindigkeit 1. Schicht", min(_num(p.get("initial_layer_speed"), 50), 30), "Langsamer legt sich die erste Schicht sauber ab.")
        ch("process", "elefant_foot_compensation", "Elefantenfuß-Ausgleich", 0.2, "Gleicht nach außen gequetschte erste Schichten aus.")
        tips += ["Platte reinigen (Spülmittel, kein Isopropanol auf texturiertem PEI nötig)", "Bei Elefantenfuß stattdessen Bett 5 °C kühler",
                 "Auto-Bed-Leveling vor dem Druck aktiviert lassen"]
    elif symptom == "ringing":
        causes += ["Hohe Beschleunigung an Kanten", "Lockere Riemen oder Schrauben", "Wackelige Unterlage"]
        ch("process", "outer_wall_acceleration", "Beschleunigung Außenwand", min(_num(p.get("outer_wall_acceleration"), 5000), 2000), "Sanftere Richtungswechsel = weniger Nachschwingen.")
        ch("process", "outer_wall_speed", "Geschwindigkeit Außenwand", min(_num(p.get("outer_wall_speed"), 200), 150), "Langsamere Außenwand für saubere Oberflächen.")
        tips += ["Drucker auf stabile, schwere Unterlage stellen", "Vibrationskompensation (Bambu-Kalibrierung) erneut laufen lassen"]

    return {"symptom": {"id": symptom, **SYMPTOMS[symptom]}, "filament": filament, "process": process,
            "material": ftype, "causes": causes, "tips": tips, "changes": changes}


def save_fixes(changes: list, filament: str | None, process: str | None, suffix: str, mode: str) -> dict:
    """Ausgewählte Änderungen als neue Profile speichern (je ein Filament- und/oder Prozess-Profil)."""
    out = {}
    suffix = suffix.strip() or "Fix"
    for kind, base in (("filament", filament), ("process", process)):
        sel = {c["key"]: c["new"] for c in changes if c.get("kind") == kind}
        if not sel or not base:
            continue
        name = f"{base} - {suffix}"
        for bad in '<>:"/\\|?*':
            name = name.replace(bad, "-")
        out[kind] = core.tool_create({"kind": kind, "name": name, "inherits": base, "settings": sel, "overwrite": True,
                                      "save_to_bambu": mode in ("bambu", "both"), "export_json": mode in ("json", "both")})
    return out
