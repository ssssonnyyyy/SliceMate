"""Drucker-, Düsen- und Hotend-Auswahl bzw. -Erkennung aus Bambu Studio."""
import re

import bambu_mcp as core

HOTEND_LABELS = {
    "Direct Drive Standard": "Standard",
    "Direct Drive High Flow": "High Flow",
    "Direct Drive E3D High Flow": "E3D High Flow",
    "Direct Drive TPU High Flow": "TPU High Flow",
    "Bowden Standard": "Standard (Bowden)",
    "Bowden High Flow": "High Flow (Bowden)",
}
NOZZLE_MATERIAL = {"hardened_steel": "Gehärteter Stahl", "stainless_steel": "Edelstahl", "brass": "Messing",
                   "tungsten_carbide": "Wolframcarbid"}


def _machines():
    out = {}
    for name, e in core.preset_index("machine", refresh=True).items():
        if not core.is_selectable(e):
            continue
        out[name] = e
    return out


def catalog():
    """{model: {nozzles: [...], hotends: [...]}} aus den System-Druckerprofilen."""
    cat = {}
    for name, e in _machines().items():
        if e["source"] != "system":
            continue
        try:
            eff = core.resolve(name, "machine")
        except Exception:
            continue
        model = eff.get("printer_model")
        if not model:
            continue
        m = re.search(r"([\d.]+) nozzle", name)
        noz = m.group(1) if m else (eff.get("nozzle_diameter") or ["0.4"])[0]
        c = cat.setdefault(model, {"nozzles": set(), "hotends": [], "presets": {}})
        c["nozzles"].add(noz)
        c["presets"][noz] = name
        evl = eff.get("extruder_variant_list") or []
        variants = (evl[0].split(",") if evl else eff.get("printer_extruder_variant") or ["Direct Drive Standard"])
        for v in variants:
            v = v.strip()
            if v and v not in c["hotends"]:
                c["hotends"].append(v)
    return {k: {"nozzles": sorted(v["nozzles"], key=float), "hotends": v["hotends"], "presets": v["presets"]}
            for k, v in sorted(cat.items())}


def describe(machine_preset: str, hotend: str | None = None, source: str = "manuell"):
    eff = core.resolve(machine_preset, "machine")
    model = eff.get("printer_model", machine_preset)
    m = re.search(r"([\d.]+) nozzle", machine_preset)
    noz = m.group(1) if m else (eff.get("nozzle_diameter") or ["0.4"])[0]
    variants = eff.get("printer_extruder_variant") or ["Direct Drive Standard"]
    hotend = hotend or variants[0]
    ntype = (eff.get("nozzle_type") or [""])[0]
    return {
        "machine_preset": machine_preset,
        "printer_model": model,
        "nozzle": noz,
        "hotend": hotend,
        "hotend_label": HOTEND_LABELS.get(hotend, hotend),
        "nozzle_material": NOZZLE_MATERIAL.get(ntype, ntype),
        "line_width": round(float(noz) * 1.05, 2),
        "short": model.replace("Bambu Lab ", ""),
        "source": source,
    }


def detect():
    """Aktuelle Auswahl aus Bambu Studio (BambuStudio.conf)."""
    conf = core.read_conf()
    presets = conf.get("presets", {})
    machine = presets.get("machine")
    if not machine or machine not in _machines():
        return None
    vol = (conf.get("nozzle_volume_types") or {}).get(machine)
    if not vol:
        base = core.preset_index("machine")[machine]["data"].get("inherits")
        vol = (conf.get("nozzle_volume_types") or {}).get(base or "", "Standard")
    hotend = {"Standard": "Direct Drive Standard", "High Flow": "Direct Drive High Flow"}.get(vol, "Direct Drive Standard")
    d = describe(machine, hotend, "Bambu Studio")
    d["filaments_loaded"] = presets.get("filaments") or []
    d["process"] = presets.get("print")
    d["bed_type"] = (conf.get("user_bed_type_list") or {}).get(machine)
    return d


def from_choice(model: str, nozzle: str, hotend: str):
    cat = catalog()
    if model not in cat or nozzle not in cat[model]["presets"]:
        raise ValueError("Unbekannte Drucker/Düsen-Kombination")
    return describe(cat[model]["presets"][nozzle], hotend, "manuell")


# ---------------------------------------------------------------------------------------------
# Filamente: kompatible Profile, AMS-Belegung aus Bambu Studio
# ---------------------------------------------------------------------------------------------

_compat_cache: dict = {}


def _label(eff: dict, name: str) -> str:
    return name.split(" @")[0]


def compatible_filaments(printer: dict) -> list:
    """Alle auswählbaren Filament-Profile (System + eigene), die zum Drucker/Düse passen."""
    mp = printer["machine_preset"]
    if mp in _compat_cache:
        return _compat_cache[mp]
    machines = {mp}
    me = core.preset_index("machine").get(mp)
    if me and me["source"] != "system" and me["data"].get("inherits"):
        machines.add(me["data"]["inherits"])
    out = []
    for name, e in core.preset_index("filament", refresh=True).items():
        if not core.is_selectable(e):
            continue
        try:
            eff = core.resolve(name, "filament")
        except Exception:
            continue
        comp = eff.get("compatible_printers") or []
        if comp and not machines.intersection(comp):
            continue
        if not comp and e["source"] == "system":
            continue
        ftype = (eff.get("filament_type") or [""])[0]
        out.append({"name": name, "user": e["source"] != "system", "filament_id": eff.get("filament_id"),
                    "type": ftype, "vendor": (eff.get("filament_vendor") or [""])[0], "label": _label(eff, name)})
    out.sort(key=lambda f: (not f["user"], f["vendor"] != "Bambu Lab", f["name"]))
    _compat_cache[mp] = out
    return out


def _slot_label(i: int, total: int) -> str:
    if total == 5 and i == 4:
        return "Externe Spule"
    if total <= 5:
        return f"AMS · Slot {i + 1}"
    return f"AMS {i // 4 + 1} · Slot {i % 4 + 1}"


def filament_state(printer: dict) -> dict:
    """AMS-Belegung (wie zuletzt von Bambu Studio synchronisiert) und in Bambu Studio gewählte Filamente."""
    conf = core.read_conf()
    compat = compatible_filaments(printer)
    by_id: dict = {}
    for f in compat:
        if f["filament_id"]:
            by_id.setdefault(f["filament_id"], []).append(f)
    serials = conf.get("ams_filament_ids") or {}
    serial = (conf.get("app") or {}).get("user_last_selected_machine")
    raw = serials.get(serial) if serial in serials else (next(iter(serials.values()), "") if serials else "")
    ids = raw.split(",") if raw else []
    ams = []
    for i, fid in enumerate(ids):
        fid = fid.strip()
        if not fid:
            ams.append({"slot": i + 1, "label": _slot_label(i, len(ids)), "empty": True})
            continue
        opts = by_id.get(fid, [])
        system = [o for o in opts if not o["user"]]
        default = (system[0] if system else (opts[0] if opts else None))
        ams.append({"slot": i + 1, "label": _slot_label(i, len(ids)), "empty": False, "filament_id": fid,
                    "name": default["label"] if default else fid, "type": default["type"] if default else "",
                    "options": [o["name"] for o in sorted(opts, key=lambda o: (not o["user"],))],
                    "default": default["name"] if default else None})
    presets = conf.get("presets") or {}
    colors = (presets.get("filament_colors") or "").split(",")
    selected = []
    for i, n in enumerate(presets.get("filaments") or []):
        selected.append({"slot": i + 1, "name": n, "color": colors[i] if i < len(colors) else None})
    return {
        "ams": ams,
        "studio_selected": selected,
        "all": compat,
        "types": filament_types(compat),
        "source_note": ("AMS-Belegung, wie Bambu Studio sie zuletzt vom Drucker synchronisiert hat. "
                        "Für den aktuellen Stand in Bambu Studio kurz mit dem Drucker verbinden bzw. AMS synchronisieren."),
    }


def flat_filament_cfg(name: str, hotend: str | None) -> dict:
    """Werte eines Filament-Profils für die Analyse, passend zur Hotend-Variante."""
    eff = core.resolve(name, "filament")
    var = eff.get("filament_extruder_variant") or []
    j = var.index(hotend) if hotend in var else 0
    out = {}
    for k, v in eff.items():
        if isinstance(v, list) and v:
            val = v[j] if j < len(v) and len(v) == len(var) else v[0]
            out[k] = [val]
        else:
            out[k] = v
    return out


def filament_types(compat: list) -> list:
    """Filamentarten aus den Generic-Profilen des Druckers (PLA, PETG, ABS ...)."""
    out = []
    for f in compat:
        if f["vendor"] == "Generic" and f["name"].startswith("Generic ") and not f["user"]:
            label = f["name"][8:].split(" @")[0]
            out.append({"label": label, "preset": f["name"], "type": f["type"]})
    top = ["PLA", "PETG", "ABS", "ASA", "TPU", "PLA Silk", "PLA-CF", "PETG-CF", "PA-CF", "PC"]
    out.sort(key=lambda t: (top.index(t["label"]) if t["label"] in top else 99, t["label"]))
    return out


CUSTOM_FIELDS = {
    # Formularfeld -> Bambu-Schlüssel (mehrere = gleicher Wert)
    "vendor": ["filament_vendor"],
    "temp_initial": ["nozzle_temperature_initial_layer"],
    "temp": ["nozzle_temperature"],
    "temp_low": ["nozzle_temperature_range_low"],
    "temp_high": ["nozzle_temperature_range_high"],
    "bed_textured": ["textured_plate_temp", "textured_plate_temp_initial_layer"],
    "bed_smooth": ["hot_plate_temp", "hot_plate_temp_initial_layer"],
    "bed_cool": ["cool_plate_temp", "cool_plate_temp_initial_layer"],
    "bed_eng": ["eng_plate_temp", "eng_plate_temp_initial_layer"],
    "max_flow": ["filament_max_volumetric_speed"],
    "flow_ratio": ["filament_flow_ratio"],
    "density": ["filament_density"],
    "cost": ["filament_cost"],
    "fan_min": ["fan_min_speed"],
    "fan_max": ["fan_max_speed"],
    "aux_fan": ["additional_cooling_fan_speed"],
    "min_layer_time": ["slow_down_layer_time"],
    "retraction": ["filament_retraction_length"],
}


def filament_form_values(name: str, hotend: str | None) -> dict:
    """Formularwerte aus einem Profil (zum Vorausfüllen bzw. Bearbeiten)."""
    flat = flat_filament_cfg(name, hotend)
    e = core.preset_index("filament").get(name, {})
    out = {"base": name, "type": (flat.get("filament_type") or [""])[0],
           "user": bool(e) and e["source"] != "system",
           "inherits": e.get("data", {}).get("inherits") if e else None}
    for field, keys in CUSTOM_FIELDS.items():
        v = flat.get(keys[0])
        v = v[0] if isinstance(v, list) and v else v
        out[field] = "" if v in (None, "nil") else str(v)
    return out
