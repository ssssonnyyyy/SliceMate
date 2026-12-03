"""
Stabilitäts-Profile: maximale Festigkeit bei minimalem Materialverbrauch.

Markieren:
  - im Objektnamen, Plattennamen oder Dateinamen ein Tag:  #deko  #normal  #stabil  #max
    optional mit Lastart:  #stabil-druck  #max-biegung  #stabil-zug  #stabil-schlag
  - oder per Parameter (strength / object_strength) beim Analysieren.

Grundsaetze (FDM):
  - Wände und Deckschichten bringen pro Gramm am meisten Festigkeit -> zuerst Wände erhöhen.
  - Infill über ~40 % bringt kaum mehr; dann lieber mehr Wände.
  - Dünne Bereiche komplett aus Wänden drucken (massiv) ist stärker und billiger als dichtes Infill.
  - Muster nach Last: Gyroid = in alle Richtungen gleich stark, zäh, keine Düsenkollision;
    Cubic/Adaptive Cubic = sehr gut auf Druck, Adaptive spart im Kern Material;
    Lightning = nur Stuetze fuer Deckflaechen (Deko).
"""
import math
import re

TAG_RE = re.compile(r"#\s*(deko|normal|stabil|stark|max|maximal)(?:[-_ ]?(allround|druck|biegung|zug|schlag))?", re.I)

LEVELS = {
    #          Wände  oben  unten  Infill-%  Muster (allround)
    "deko":   {"walls": 2, "top": 4, "bottom": 3, "density": 8, "pattern": "lightning"},
    "normal": {"walls": 2, "top": 5, "bottom": 3, "density": 15, "pattern": "gyroid"},
    "stabil": {"walls": 4, "top": 5, "bottom": 4, "density": 20, "pattern": "gyroid"},
    "max":    {"walls": 6, "top": 6, "bottom": 5, "density": 35, "pattern": "gyroid"},
}
LEVEL_ALIASES = {"stark": "stabil", "maximal": "max"}

LOAD_TEXT = {
    "allround": "Last aus verschiedenen Richtungen",
    "druck": "Druck (Gewicht/Klemmen von oben)",
    "biegung": "Biegung (Hebel, Haken, Halter)",
    "zug": "Zug",
    "schlag": "Schlag/Stoß",
}


def parse_tag(*names):
    """Erstes Tag aus den Namen (Objekt vor Platte vor Datei)."""
    for n in names:
        if not n:
            continue
        m = TAG_RE.search(n)
        if m:
            lvl = m.group(1).lower()
            return LEVEL_ALIASES.get(lvl, lvl), (m.group(2) or "allround").lower(), n
    return None


def normalize_level(level):
    if not level:
        return None
    l = str(level).lower().strip().lstrip("#")
    l = LEVEL_ALIASES.get(l, l)
    if l not in LEVELS:
        raise ValueError(f"Stufe '{level}' unbekannt. Erlaubt: deko, normal, stabil, max")
    return l


def _num(v, default=None):
    if isinstance(v, list):
        v = next((x for x in v if x not in ("nil", "")), None)
    try:
        return float(str(v).rstrip("%"))
    except (TypeError, ValueError):
        return default


def material_g(obj, walls, top, bottom, density_pct, lw=0.42, lh=0.2, rho=1.24):
    """Grobe Materialschätzung: Wandschale + Deckschichten + Infill im Rest."""
    vol = obj["volume_cm3"] * 1000.0
    surf = obj["surface_cm2"] * 100.0
    horiz = obj.get("_horiz_area", surf * 0.3)
    side = max(0.0, surf - horiz)
    shell = side * walls * lw + horiz / 2 * (top + bottom) * lh
    shell = min(shell, vol)
    infill = (vol - shell) * density_pct / 100.0
    return round((shell + infill) * rho / 1000.0, 1)


def profile(obj, level, load="allround", cfg=None, lw=0.42):
    """Einstellungen für ein Objekt. Rückgabe: settings, reasons, variants (g)."""
    cfg = cfg or {}
    base = dict(LEVELS[level])
    reasons = []
    lh = _num(cfg.get("layer_height"), 0.2) or 0.2
    rho = _num(cfg.get("filament_density"), 1.24) or 1.24
    t = obj["wall_thickness_mm"]["median"] or 99
    big = obj["volume_cm3"] > 60
    walls, top, bottom, dens, pat = base["walls"], base["top"], base["bottom"], base["density"], base["pattern"]

    # Muster nach Lastart
    if level in ("stabil", "max"):
        if load == "druck":
            pat = "adaptivecubic" if big else "cubic"
            reasons.append(("sparse_infill_pattern", f"{'Adaptive Cubic' if big else 'Cubic'}: steif gegen Druck"
                            + (", dünnt im Kern aus -> spart Material bei grossem Teil." if big else ", wenig Material.")))
            top += 1
            bottom += 1
            reasons.append(("top_shell_layers", "Druck wird über Deck-/Bodenschichten eingeleitet -> je +1 Schicht."))
        elif load == "biegung":
            walls += 1
            pat = "gyroid"
            reasons.append(("wall_loops", "Bei Biegung tragen die Außenschichten -> zusätzliche Wand statt mehr Infill."))
            reasons.append(("sparse_infill_pattern", "Gyroid: gleichmäßig in alle Richtungen, kein Schwachpunkt beim Biegen."))
        elif load == "schlag":
            pat = "gyroid"
            reasons.append(("sparse_infill_pattern", "Gyroid ist zäh und verteilt Stöße; Cubic/Grid brechen eher."))
        elif load == "zug":
            pat = "gyroid"
            reasons.append(("sparse_infill_pattern", "Gyroid; bei Zug zählen aber vor allem Wände und Druckrichtung."))
        else:
            pat = "gyroid" if not (big and level == "stabil") else "adaptivecubic"
            reasons.append(("sparse_infill_pattern",
                            "Gyroid: in alle Richtungen gleich stabil, Düse kollidiert nie mit Infill." if pat == "gyroid" else
                            "Adaptive Cubic: grosses Teil -> dicht an den Wänden, im Kern dünn = stabil und sparsam."))
        reasons.append(("wall_loops", f"{walls} Wände: bringen pro Gramm am meisten Festigkeit."))
        reasons.append(("sparse_infill_density", f"{dens} %: darüber steigt die Festigkeit kaum, der Verbrauch stark."))
    elif level == "deko":
        reasons.append(("sparse_infill_pattern", "Lightning: stützt nur die Deckflächen -> minimaler Verbrauch, keine Last."))
    else:
        reasons.append(("sparse_infill_pattern", "Gyroid 15 %: solide Grundstabilität, keine Kollision."))

    # Dünne Bereiche: komplett mit Wänden füllen statt Infill
    solid_walls = math.ceil(t / (2 * lw)) if t < 99 else None
    core = t - 2 * walls * lw
    if solid_walls and (core <= 0 or (core < 4 and solid_walls <= walls + 3)):
        walls = max(1, solid_walls)
        dens = min(dens, 15)
        reasons = [r for r in reasons if r[0] not in ("wall_loops", "sparse_infill_density")]
        reasons.append(("wall_loops", f"Wandstärke ~{t:.1f} mm wird mit {walls} Wand(en) komplett massiv - "
                                      "stärker und sparsamer als Infill."))
        reasons.append(("sparse_infill_density", "Spielt hier kaum eine Rolle (fast kein Innenraum)."))

    settings = {
        "wall_loops": str(walls),
        "top_shell_layers": str(top),
        "bottom_shell_layers": str(bottom),
        "sparse_infill_density": f"{dens}%",
        "sparse_infill_pattern": pat,
    }

    cur_w = int(_num(cfg.get("wall_loops"), 2) or 2)
    cur_t = int(_num(cfg.get("top_shell_layers"), 5) or 5)
    cur_b = int(_num(cfg.get("bottom_shell_layers"), 3) or 3)
    cur_d = _num(cfg.get("sparse_infill_density"), 15) or 15
    m = lambda w, tt, bb, d: material_g(obj, w, tt, bb, d, lw, lh, rho)  # noqa: E731
    variants = {
        "aktuell": {"walls": cur_w, "density": f"{cur_d:.0f}%", "pattern": cfg.get("sparse_infill_pattern"),
                    "g": m(cur_w, cur_t, cur_b, cur_d)},
        "vorschlag": {"walls": walls, "density": f"{dens}%", "pattern": pat, "g": m(walls, top, bottom, dens)},
        "zum_vergleich_nur_infill": {"walls": cur_w, "density": "60%", "g": m(cur_w, cur_t, cur_b, 60),
                                     "note": "So würden viele es machen - schwerer und meist schwächer als mehr Wände."},
    }

    notes = []
    if level in ("stabil", "max"):
        notes.append("Schichthaftung: Düsentemperatur im oberen Herstellerbereich (+5-10 C), Bauteillüfter etwas reduzieren.")
        if load in ("zug", "biegung"):
            notes.append("Teil so drehen, dass die Last entlang der Schichten wirkt, nicht quer dazu - "
                         "quer zu den Schichten hält ein Druck nur ca. 30-50 % davon.")
        if level == "max":
            notes.append("Für echte Höchstlast: PETG/PA/PC-CF statt PLA erwaegen; Wanddicke zählt mehr als Infill.")
    return {"settings": settings, "reasons": dict(reasons), "material_estimate_g": variants, "notes": notes}


def strength_for_objects(objects, cfg, global_level=None, global_load=None, object_levels=None,
                         plate_name=None, file_name=None, lw=0.42):
    """objects: Liste dicts mit name, object_id, object_overrides und Analysewerten."""
    object_levels = object_levels or {}
    out = []
    obj_settings = {}
    for o in objects:
        src = None
        lvl = load = None
        spec = object_levels.get(o.get("name")) or object_levels.get(str(o.get("object_id")))
        if spec and str(spec).lower().startswith(("standard", "none", "aus")):
            continue  # im Chat/GUI ausdrücklich ohne Stabilitätsprofil
        if spec:
            parts = str(spec).lower().replace("_", "-").split("-")
            lvl, load, src = normalize_level(parts[0]), (parts[1] if len(parts) > 1 else "allround"), "Chat"
        else:
            tag = parse_tag(o.get("name"), plate_name, file_name)
            if tag:
                lvl, load, src = tag[0], tag[1], f"Tag in '{tag[2]}'"
            elif global_level:
                lvl, load, src = normalize_level(global_level), "allround", "Chat"
        if global_load and src == "Chat":
            load = global_load
        if not lvl:
            continue
        if load not in LOAD_TEXT:
            load = "allround"
        ocfg = dict(cfg)
        ocfg.update(o.get("object_overrides") or {})
        p = profile(o, lvl, load, ocfg, lw)
        changed = {k: v for k, v in p["settings"].items() if str(ocfg.get(k)) != v}
        if o.get("object_id"):
            obj_settings[str(o["object_id"])] = changed
        out.append({"object": o.get("name"), "object_id": o.get("object_id"), "level": lvl,
                    "load": f"{load} - {LOAD_TEXT[load]}", "marked_by": src, "settings": changed, **{k: p[k] for k in ("reasons", "material_estimate_g", "notes")}})
    if not out:
        return None
    return {"objects": out,
            "apply_with": {"tool": "apply_settings_to_3mf", "object_settings": {k: v for k, v in obj_settings.items() if v}},
            "how_to_mark": "In Bambu Studio Objekt umbenennen, z.B. 'Halter #stabil-biegung' oder 'Fuss #max-druck'."}
