#!/usr/bin/env python3
"""
Bambu Studio MCP-Server (ohne externe Abhängigkeiten).

Gibt Claude Zugriff auf Bambu Studio:
  - Filament- und Prozess-Presets suchen, lesen (inkl. Vererbung) und eigene anlegen
  - Druckdateien (.3mf / .stl / .gcode) analysieren: Waben/dünne Wände, Inseln,
    Überhänge, Kippgefahr, Schichtzeit, Slicer-Warnungen
  - Empfehlungen als Kopie der 3MF speichern (Original bleibt unverändert)

Transport: MCP über stdio (JSON-RPC 2.0, eine Nachricht pro Zeile).
"""
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bambu_analyze  # noqa: E402

SERVER_NAME = "bambu-studio"
SERVER_VERSION = "2.0.0"
PROTOCOL_VERSION = "2025-06-18"

APPDATA = Path(os.environ.get("BAMBU_STUDIO_DIR") or Path(os.environ.get("APPDATA", "")) / "BambuStudio")
SYSTEM_ROOT = APPDATA / "system" / "BBL"
USER_ROOT = APPDATA / "user"
KINDS = ("filament", "process")

KIND_META = {
    "filament": {"id_key": "filament_settings_id", "id_is_list": True,
                 "variant_keys": ["filament_extruder_variant"], "info_prefix": "PFUS"},
    "process": {"id_key": "print_settings_id", "id_is_list": False,
                "variant_keys": ["print_extruder_variant", "print_extruder_id"], "info_prefix": "PPUS"},
}

KEY_SETTINGS = {
    "filament": [
        "filament_type", "filament_vendor", "filament_diameter", "filament_density", "filament_cost",
        "nozzle_temperature_initial_layer", "nozzle_temperature",
        "nozzle_temperature_range_low", "nozzle_temperature_range_high",
        "cool_plate_temp_initial_layer", "cool_plate_temp",
        "eng_plate_temp_initial_layer", "eng_plate_temp",
        "hot_plate_temp_initial_layer", "hot_plate_temp",
        "textured_plate_temp_initial_layer", "textured_plate_temp",
        "supertack_plate_temp_initial_layer", "supertack_plate_temp",
        "chamber_temperatures", "temperature_vitrification",
        "filament_max_volumetric_speed", "filament_flow_ratio",
        "enable_pressure_advance", "pressure_advance",
        "fan_min_speed", "fan_max_speed", "fan_cooling_layer_time",
        "close_fan_the_first_x_layers", "full_fan_speed_layer", "first_x_layer_fan_speed",
        "overhang_fan_speed", "overhang_fan_threshold",
        "additional_cooling_fan_speed", "activate_air_filtration",
        "slow_down_for_layer_cooling", "slow_down_layer_time", "slow_down_min_speed",
        "filament_retraction_length", "filament_retraction_speed", "filament_z_hop",
        "required_nozzle_HRC", "filament_soluble", "filament_is_support",
        "compatible_printers",
    ],
    "process": [
        "layer_height", "initial_layer_print_height", "line_width", "outer_wall_line_width",
        "inner_wall_line_width", "wall_loops", "wall_generator", "detect_thin_wall", "wall_sequence",
        "top_shell_layers", "bottom_shell_layers", "sparse_infill_density", "sparse_infill_pattern",
        "outer_wall_speed", "inner_wall_speed", "sparse_infill_speed", "travel_speed",
        "initial_layer_speed", "default_acceleration", "outer_wall_acceleration",
        "travel_acceleration", "initial_layer_acceleration", "enable_support", "support_type",
        "support_threshold_angle", "brim_type", "brim_width", "brim_object_gap",
        "reduce_crossing_wall", "seam_position", "enable_overhang_speed", "z_hop", "z_hop_types",
        "compatible_printers",
    ],
}

INSTRUCTIONS = """\
Werkzeuge für Bambu Studio: Filament-/Prozess-Presets und Prüfung von Druckdateien.
Ziel immer: maximale Effizienz (Zeit, Material) OHNE Spaghetti und andere Druckfehler.
Sicherheit geht vor Tempo.

A) Filament einrichten ("Ich habe Sunlu PETG"):
1. bambu_status (Drucker/Düse).
2. Herstellerdaten recherchieren (Datenblatt, Quellen nennen; sonst Erfahrungswerte, das sagen).
3. search_presets(kind=filament) -> passende Basis für Drucker+Düse ("Generic <Typ> @BBL <Drucker>").
4. get_preset auf die Basis, dann Tabelle "Basis -> Neu" mit Begruendung zeigen.
5. create_preset(kind=filament) erst nach OK. Danach Bambu Studio neu starten.

B) Druckdatei prüfen und optimieren ("prüf meine Waben-Datei"):
1. Datei finden: list_print_files (zuletzt in Bambu Studio geöffnet + Downloads) oder Pfad vom Nutzer.
2. analyze_print_file: Geometrie pro Platte/Objekt + regelbasierte Vorschlaege + Slicer-Warnungen
   + (falls geslict) G-Code-Statistik.
3. Ergebnisse selbst bewerten, nicht blind übernehmen. Wichtige Kennzahlen:
   - wall_thickness_mm.median < ~1.7 mm und uniformity_cv klein -> Waben/dünne Wände:
     Arachne, wall_loops so dass die Wand nur aus Wandlinien besteht, ggf. Linienbreite exakt anpassen.
   - slenderness / separate_column_slenderness > 2.5 -> Kippen/Ablösen = Haupt-Spaghetti-Ursache:
     Brim (outer_only), sanftere Beschleunigung, Z-Hop.
   - first_layer.smallest_island_mm2 klein -> Haftung (Brim, Platte reinigen, ggf. Kleber).
   - per_layer.max_holes / max_islands gross -> viele Leerfahrten: reduce_crossing_wall, Z-Hop, Naht.
   - overhang_area_mm2_by_tilt_deg "<15"/"15-30" -> Support prüfen (können auch Brücken sein).
   - est_layer_time_s.min klein -> Kühlzeit; besser mehrere Teile pro Platte als bremsen.
   - object_overrides: Objekt-Einstellungen in der Datei überschreiben Projektwerte!
   - Filament-Seite mitdenken (Temperatur, Kühlung, Volumenfluss) und ggf. Filament-Preset anpassen.
4. Dem Nutzer eine kurze Tabelle zeigen: Einstellung | aktuell | neu | warum (Sicherheit/Effizienz).
5. Nach OK umsetzen, wahlweise:
   - apply_settings_to_3mf: schreibt eine KOPIE "<name>_Claude.3mf" mit den neuen Werten
     (Projekt- und/oder Objekt-Einstellungen). Original bleibt unverändert. Danach in Bambu Studio
     öffnen, neu slicen, Vorschau prüfen.
   - create_preset(kind=process): wiederverwendbares Prozess-Preset (z.B. "... - Waben").

C) Stabilität ("das Teil muss halten", Tag #stabil / #max im Objektnamen):
1. analyze_print_file mit strength/load bzw. object_strength (oder Tags im Namen werden automatisch erkannt).
   Fragen, wie das Teil belastet wird (Druck, Biegung, Zug, Schlag), wenn es unklar ist.
2. Abschnitt "strength" zeigen: Wände, Deckschichten, Infill-Muster und -Dichte, Materialschätzung
   aktuell vs. Vorschlag. Grundsatz: Wände vor Infill, Infill selten über 35-40 %, dünne Teile massiv aus Wänden.
3. Umsetzen mit apply_settings_to_3mf(object_settings = strength.apply_with.object_settings) - so bekommen
   nur die markierten Objekte die stärkeren Werte, der Rest bleibt sparsam.
4. Hinweise zu Druckrichtung und Schichthaftung (Temperatur/Kühlung) weitergeben.

Speichern von Profilen (create_preset):
- save_to_bambu=true schreibt direkt in den Bambu-Studio-Profilordner (lokal).
- export_json=true speichert zusätzlich eine JSON-Datei (Standard: Dokumente > SliceMate Profile), die man in Bambu Studio
  über Datei → Importieren → Konfigurationen importieren lädt. Für Nutzer mit Bambu-Cloud-Sync ist das der sichere Weg.
- Wünscht der Nutzer nur die Datei: save_to_bambu=false, export_json=true. Am Ende den Dateipfad nennen.

Regeln:
- Konservativ: Volumenfluss/Geschwindigkeit nicht über Hersteller- bzw. Basiswerte ohne Grund.
- Flow-Ratio und Pressure Advance nicht raten - Kalibrierung empfehlen.
- Nach dem Slicen: Vorschau auf rote Überhänge, schwebende Bereiche und Slicer-Warnungen prüfen lassen.
"""

# --------------------------------------------------------------------------------------------
# Preset-Zugriff
# --------------------------------------------------------------------------------------------


def _load_json(path: Path) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def user_dirs() -> list[Path]:
    if not USER_ROOT.exists():
        return []
    dirs = [d for d in USER_ROOT.iterdir() if d.is_dir()]
    dirs.sort(key=lambda d: (d.name == "default", d.name))
    return dirs


def primary_user_dir() -> Path:
    dirs = [d for d in user_dirs() if d.name != "default"]
    if dirs:
        dirs.sort(key=lambda d: d.stat().st_mtime, reverse=True)
        return dirs[0]
    return USER_ROOT / "default"


_index_cache: dict = {}


def preset_index(kind: str = "filament", refresh: bool = False) -> dict[str, dict]:
    """name -> {path, source, data}"""
    if kind not in KINDS + ("machine",):
        raise ValueError(f"kind muss eines von {KINDS} sein")
    if kind in _index_cache and not refresh:
        return _index_cache[kind]
    idx: dict[str, dict] = {}
    sdir = SYSTEM_ROOT / kind
    if sdir.exists():
        for p in sdir.glob("*.json"):
            try:
                d = _load_json(p)
            except Exception:
                continue
            idx[d.get("name") or p.stem] = {"path": p, "source": "system", "data": d}
    for ud in user_dirs():
        fdir = ud / kind
        if not fdir.exists():
            continue
        for p in fdir.glob("*.json"):
            try:
                d = _load_json(p)
            except Exception:
                continue
            idx[d.get("name") or p.stem] = {"path": p, "source": f"user:{ud.name}", "data": d}
    _index_cache[kind] = idx
    for ck in [c for c in _resolve_cache if c[0] == kind]:
        del _resolve_cache[ck]
    return idx


_resolve_cache: dict = {}


def resolve(name: str, kind: str = "filament", _depth: int = 0) -> dict:
    """Effektive Einstellungen: Eltern (inherits) -> includes -> eigene Werte.
    'nil' in einer Liste bedeutet: Wert der Eltern fuer diese Variante behalten."""
    if _depth > 20:
        raise ValueError("Vererbungskette zu tief")
    ck = (kind, name)
    if ck in _resolve_cache:
        return dict(_resolve_cache[ck])
    idx = preset_index(kind)
    if name not in idx:
        raise KeyError(f"{kind}-Preset nicht gefunden: {name}")
    data = idx[name]["data"]
    merged: dict = {}
    parent = data.get("inherits")
    if parent:
        merged.update(resolve(parent, kind, _depth + 1))
    for inc in data.get("include", []) or []:
        if inc in idx:
            merged.update(resolve(inc, kind, _depth + 1))
    for k, v in data.items():
        if k == "include":
            continue
        pv = merged.get(k)
        if isinstance(v, list) and "nil" in v and isinstance(pv, list) and len(pv) == len(v):
            v = [pv[i] if x == "nil" else x for i, x in enumerate(v)]
        merged[k] = v
    _resolve_cache[ck] = merged
    return dict(merged)


def system_root_setting_id(name: str, kind: str) -> str:
    idx = preset_index(kind)
    cur = name
    for _ in range(20):
        e = idx.get(cur)
        if not e:
            break
        if e["source"] == "system" and e["data"].get("setting_id"):
            return e["data"]["setting_id"]
        cur = e["data"].get("inherits")
        if not cur:
            break
    return ""


def is_selectable(entry: dict) -> bool:
    if entry["source"] != "system":
        return True
    return str(entry["data"].get("instantiation", "")).lower() == "true"


def bambu_running() -> bool:
    try:
        out = subprocess.run(["tasklist"], capture_output=True, text=True, timeout=10).stdout.lower()
        return "bambu-studio.exe" in out
    except Exception:
        return False


def read_conf() -> dict:
    conf = APPDATA / "BambuStudio.conf"
    if not conf.exists():
        return {}
    try:
        c, _ = json.JSONDecoder().raw_decode(conf.read_text(encoding="utf-8"))
        return c
    except Exception:
        return {}


def _fmt(v):
    if isinstance(v, list):
        uniq = [x for x in v if x != "nil"]
        if uniq and all(x == uniq[0] for x in uniq):
            return uniq[0] if len(v) == 1 else f"{uniq[0]} (x{len(v)})"
        return v
    return v


def _normalize_value(value, base_value):
    """Wert in das Format der Basis bringen (Liste gleicher Länge oder String)."""
    vals = [str(v) for v in value] if isinstance(value, list) else [str(value)]
    if isinstance(base_value, list):
        n = len(base_value)
        if len(vals) == 1 and n > 1:
            vals = vals * n
        return vals
    if base_value is None:
        return vals
    return vals[0]


# --------------------------------------------------------------------------------------------
# Tools: Status und Presets
# --------------------------------------------------------------------------------------------

def tool_status(_args: dict) -> dict:
    printers = []
    for ud in user_dirs():
        mdir = ud / "machine"
        if mdir.exists():
            for p in mdir.glob("*.json"):
                try:
                    d = _load_json(p)
                    printers.append({"name": d.get("name", p.stem), "inherits": d.get("inherits"), "account": ud.name})
                except Exception:
                    pass
    c = read_conf()
    presets = c.get("presets", {})
    selected = {k: presets.get(k) for k in ("machine", "filament", "print") if k in presets}
    for k, v in presets.items():
        if k.startswith("filament_") and k[9:].isdigit():
            selected[k] = v
    user_presets = {kind: sorted(n for n, e in preset_index(kind, refresh=True).items()
                                 if e["source"].startswith("user")) for kind in KINDS}
    return {
        "bambu_studio_dir": str(APPDATA),
        "bambu_studio_running": bambu_running(),
        "target_user_dir": str(primary_user_dir()),
        "selected_presets": selected,
        "user_printer_presets": printers,
        "user_presets": user_presets,
        "hint": "Neue Presets erscheinen erst nach einem Neustart von Bambu Studio.",
    }


def tool_search(args: dict) -> dict:
    kind = args.get("kind", "filament")
    query = (args.get("query") or "").lower().split()
    printer = (args.get("printer") or "").lower()
    nozzle = str(args.get("nozzle") or "").strip()
    source = args.get("source", "all")
    limit = int(args.get("limit", 40))
    res = []
    for name, e in preset_index(kind, refresh=True).items():
        if not is_selectable(e):
            continue
        if source == "system" and e["source"] != "system":
            continue
        if source == "user" and not e["source"].startswith("user"):
            continue
        lname = name.lower()
        if any(q not in lname for q in query):
            continue
        if printer or nozzle:
            try:
                eff = resolve(name, kind)
            except Exception:
                continue
            comp = [c.lower() for c in eff.get("compatible_printers", [])]
            if printer and not any(printer in c for c in comp) and printer not in lname:
                continue
            if nozzle and comp and not any(f"{nozzle} nozzle" in c for c in comp):
                continue
        res.append({"name": name, "source": e["source"], "inherits": e["data"].get("inherits")})
    res.sort(key=lambda r: (r["source"] != "system", r["name"]))
    return {"kind": kind, "count": len(res), "results": res[:limit], "truncated": len(res) > limit}


def tool_get(args: dict) -> dict:
    kind = args.get("kind", "filament")
    name = args["name"]
    eff = resolve(name, kind)
    if args.get("all"):
        settings = eff
    else:
        keys = args.get("keys") or KEY_SETTINGS[kind]
        settings = {k: _fmt(eff[k]) for k in keys if k in eff}
    e = preset_index(kind)[name]
    skip = {"name", "inherits", "from", "version", "setting_id", "instantiation", "type", "include",
            "description", KIND_META[kind]["id_key"], *KIND_META[kind]["variant_keys"]}
    return {
        "kind": kind,
        "name": name,
        "source": e["source"],
        "file": str(e["path"]),
        "inherits": e["data"].get("inherits"),
        "own_overrides": {k: _fmt(v) for k, v in e["data"].items() if k not in skip},
        "settings": settings,
    }


def tool_create(args: dict) -> dict:
    kind = args.get("kind", "filament")
    meta = KIND_META[kind]
    name = args["name"].strip()
    base = args["inherits"].strip()
    settings: dict = args.get("settings") or {}
    overwrite = bool(args.get("overwrite", False))
    dry_run = bool(args.get("dry_run", False))

    for bad in '<>:"/\\|?*':
        if bad in name:
            raise ValueError(f"Ungültiges Zeichen im Namen: {bad}")
    idx = preset_index(kind, refresh=True)
    if base not in idx:
        raise KeyError(f"Basis-Preset nicht gefunden: {base}")
    if not is_selectable(idx[base]):
        raise ValueError(f"'{base}' ist ein internes Basis-Preset. Bitte ein druckerspezifisches Preset (z.B. '... @BBL P2S') wählen.")
    if name in idx and idx[name]["source"] == "system":
        raise ValueError("Name eines System-Presets darf nicht verwendet werden.")
    save_to_bambu = args.get("save_to_bambu", True) is not False
    export_json = bool(args.get("export_json", False))
    if not save_to_bambu and not export_json and not dry_run:
        raise ValueError("Weder save_to_bambu noch export_json gesetzt - es würde nichts gespeichert.")
    if save_to_bambu and name in idx and not overwrite:
        raise ValueError(f"Preset '{name}' existiert schon. overwrite=true setzen, um es zu ersetzen.")

    # Bambu erlaubt nur System-Presets als Eltern: Nutzer-Basis wird übernommen und flach gemacht
    carried: dict = {}
    base_entry = idx[base]
    if base_entry["source"].startswith("user"):
        carried = {k: v for k, v in base_entry["data"].items()
                   if k not in ("name", "inherits", "from", "version", meta["id_key"])}
        base = base_entry["data"]["inherits"]

    eff = resolve(base, kind)
    target_dir = primary_user_dir() / kind
    json_path = target_dir / f"{name}.json"
    info_path = target_dir / f"{name}.info"

    unknown, changes, out = [], [], dict(carried)
    for k, v in settings.items():
        if k in ("name", "inherits", "from", "version", meta["id_key"], "setting_id", "include"):
            continue
        if k not in eff:
            if kind == "process" and k in PROCESS_EXTRA:
                val = v[0] if isinstance(v, list) and v else v
                out[k] = str(val)
                changes.append({"key": k, "base": "(Standard)", "new": str(val)})
                continue
            unknown.append(k)
            continue
        nv = _normalize_value(v, eff[k])
        if nv != eff[k]:
            changes.append({"key": k, "base": _fmt(eff[k]), "new": _fmt(nv)})
        out[k] = nv
    if unknown and not args.get("allow_unknown_keys"):
        raise ValueError(f"Unbekannte Einstellungen (nicht im Basis-Preset): {unknown}. "
                         f"Schreibweise mit get_preset(all=true) prüfen oder allow_unknown_keys=true setzen.")
    for k in unknown:
        out[k] = settings[k] if isinstance(settings[k], list) else [str(settings[k])]

    version = idx[base]["data"].get("version") or eff.get("version")
    if not version:
        try:
            version = _load_json(SYSTEM_ROOT.parent / "BBL.json").get("version")
        except Exception:
            version = None
    version = version or "2.0.0.0"
    try:
        version = ".".join(str(int(x)) for x in version.split("."))
    except ValueError:
        pass

    preset = {}
    for vk in meta["variant_keys"]:
        if vk in eff:
            preset[vk] = eff[vk]
    preset.update(out)
    preset.update({
        meta["id_key"]: [name] if meta["id_is_list"] else name,
        "from": "User",
        "inherits": base,
        "name": name,
        "version": version,
    })
    preset = dict(sorted(preset.items()))

    result = {"kind": kind, "name": name, "inherits": base, "file": str(json_path),
              "changes": changes, "bambu_studio_running": bambu_running()}
    if dry_run:
        result["dry_run"] = True
        result["preset_json"] = preset
        return result

    if export_json:
        exp_dir = Path(args.get("export_dir") or default_export_dir())
        exp_dir.mkdir(parents=True, exist_ok=True)
        exp_file = exp_dir / f"{name}.json"
        exp = dict(preset)
        exp["type"] = kind
        with open(exp_file, "w", encoding="utf-8", newline="\n") as f:
            json.dump(dict(sorted(exp.items())), f, indent=4, ensure_ascii=False)
            f.write("\n")
        result["export_file"] = str(exp_file)
        result["import_hint"] = ("In Bambu Studio: Datei → Importieren → Konfigurationen importieren … und diese Datei "
                                 "wählen. Danach wird das Profil mit der Bambu-Cloud synchronisiert.")
    if not save_to_bambu:
        result["file"] = None
        result["written"] = False
        result["next_step"] = result.get("import_hint")
        return result

    target_dir.mkdir(parents=True, exist_ok=True)
    if json_path.exists():
        bdir = APPDATA / "claude_backups"
        bdir.mkdir(exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        shutil.copy2(json_path, bdir / f"{kind}-{name}.{stamp}.json")
        if info_path.exists():
            shutil.copy2(info_path, bdir / f"{kind}-{name}.{stamp}.info")
        result["backup_dir"] = str(bdir)

    user_id = primary_user_dir().name
    with open(json_path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(preset, f, indent=4, ensure_ascii=False)
        f.write("\n")
    with open(info_path, "w", encoding="utf-8", newline="\n") as f:
        f.write("sync_info = \n"
                f"user_id = {user_id if user_id != 'default' else ''}\n"
                f"setting_id = {meta['info_prefix']}{secrets.token_hex(7)}\n"
                f"base_id = {system_root_setting_id(base, kind)}\n"
                f"updated_time = {int(time.time())}\n")
    preset_index(kind, refresh=True)
    result["written"] = True
    result["next_step"] = ("Bambu Studio läuft gerade - bitte schliessen und neu starten, damit das Preset erscheint."
                           if result["bambu_studio_running"] else
                           "Bambu Studio starten - das Preset steht unter 'Eigene Presets'.")
    return result


def list_backups() -> list:
    """Gesicherte (ersetzte oder entfernte) Profile aus BambuStudio/claude_backups."""
    bdir = APPDATA / "claude_backups"
    out = []
    if not bdir.exists():
        return out
    for f in sorted(bdir.glob("*.json"), key=lambda x: x.stat().st_mtime, reverse=True):
        stem = f.stem                      # "<kind>-<name>.<stamp>" (ältere: "<name>.<stamp>")
        base, _, stamp = stem.rpartition(".")
        if not base:
            continue
        kind = None
        for k in ("filament", "process"):
            if base.startswith(k + "-"):
                kind, base = k, base[len(k) + 1:]
        try:
            data = _load_json(f)
        except Exception:
            continue
        if not kind:
            kind = "process" if "print_settings_id" in data else "filament"
        name = data.get("name") or base
        try:
            when = time.strftime("%d.%m.%Y %H:%M", time.strptime(stamp, "%Y%m%d-%H%M%S"))
        except ValueError:
            when = stamp
        exists = name in preset_index(kind, refresh=False)
        out.append({"file": str(f), "kind": kind, "name": name, "when": when, "inherits": data.get("inherits"),
                    "currently_exists": exists})
    return out


def restore_backup(file: str) -> dict:
    """Sicherung zurückspielen. Ein vorhandenes Profil gleichen Namens wird vorher selbst gesichert."""
    f = Path(file)
    bdir = (APPDATA / "claude_backups").resolve()
    if f.resolve().parent != bdir or not f.exists():
        raise ValueError("Ungültige Sicherung.")
    item = next((b for b in list_backups() if b["file"] == str(f)), None)
    if not item:
        raise ValueError("Sicherung nicht gefunden.")
    kind, name = item["kind"], item["name"]
    target_dir = primary_user_dir() / kind
    target_dir.mkdir(parents=True, exist_ok=True)
    tj, ti = target_dir / f"{name}.json", target_dir / f"{name}.info"
    stamp = time.strftime("%Y%m%d-%H%M%S")
    if tj.exists():
        shutil.copy2(tj, bdir / f"{kind}-{name}.{stamp}.json")
        if ti.exists():
            shutil.copy2(ti, bdir / f"{kind}-{name}.{stamp}.info")
    shutil.copy2(f, tj)
    info = f.with_suffix(".info")
    if info.exists():
        shutil.copy2(info, ti)
    else:
        data = _load_json(f)
        meta = KIND_META[kind]
        uid = primary_user_dir().name
        with open(ti, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("sync_info = \n"
                     f"user_id = {uid if uid != 'default' else ''}\n"
                     f"setting_id = {meta['info_prefix']}{secrets.token_hex(7)}\n"
                     f"base_id = {system_root_setting_id(data.get('inherits', ''), kind)}\n"
                     f"updated_time = {int(time.time())}\n")
    preset_index(kind, refresh=True)
    return {"restored": name, "kind": kind, "file": str(tj),
            "hint": "Bambu Studio neu starten, damit das Profil erscheint. Bei Cloud-Sync ggf. als JSON importieren."}


def default_export_dir() -> Path:
    docs = Path.home() / "Documents"
    return (docs if docs.exists() else Path.home()) / "SliceMate Profile"


def tool_delete(args: dict) -> dict:
    kind = args.get("kind", "filament")
    name = args["name"]
    e = preset_index(kind, refresh=True).get(name)
    if not e or not e["source"].startswith("user"):
        raise ValueError("Nur eigene (Nutzer-)Presets können gelöscht werden.")
    bdir = APPDATA / "claude_backups"
    bdir.mkdir(exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    p: Path = e["path"]
    info = p.with_suffix(".info")
    shutil.move(str(p), bdir / f"{kind}-{name}.{stamp}.json")
    if info.exists():
        shutil.move(str(info), bdir / f"{kind}-{name}.{stamp}.info")
    preset_index(kind, refresh=True)
    return {"deleted": name, "kind": kind, "backup_dir": str(bdir),
            "hint": "Mit Bambu-Cloud-Sync kann das Preset beim nächsten Start wiederkommen; dann in Bambu Studio löschen."}


# --------------------------------------------------------------------------------------------
# Tools: Druckdateien
# --------------------------------------------------------------------------------------------

def tool_list_files(args: dict) -> dict:
    limit = int(args.get("limit", 20))
    folders = [Path(f) for f in (args.get("folders") or [])]
    home = Path.home()
    if not folders:
        folders = [home / "Downloads", home / "Documents", home / "Desktop", home / "OneDrive" / "Documents"]
    recent = []
    rp = read_conf().get("recent_projects", {})
    for k in sorted(rp):
        p = Path(rp[k])
        if p.exists():
            recent.append({"file": str(p), "modified": time.strftime("%Y-%m-%d %H:%M", time.localtime(p.stat().st_mtime))})
    found = []
    for folder in folders:
        if not folder.exists():
            continue
        for depth_glob in ("*", "*/*"):
            for p in folder.glob(depth_glob):
                if p.is_file() and p.suffix.lower() in (".3mf", ".stl", ".gcode"):
                    found.append(p)
    found = sorted(set(found), key=lambda p: p.stat().st_mtime, reverse=True)[:limit]
    return {
        "recent_in_bambu_studio": recent[:limit],
        "recent_files": [{"file": str(p), "size_kb": p.stat().st_size // 1024,
                          "modified": time.strftime("%Y-%m-%d %H:%M", time.localtime(p.stat().st_mtime))} for p in found],
    }


def tool_analyze(args: dict) -> dict:
    path = args["file"]
    plate = args.get("plate")
    cfg = {}
    proc = args.get("process_preset")
    fil = args.get("filament_preset")
    if proc and path.lower().endswith(".stl"):
        # STL hat keine Einstellungen: Prozess-Preset als Bezug nehmen
        cfg.update(resolve(proc, "process"))
    if fil:
        # gewähltes Filament statt dem in der Datei (Temperatur, Kühlung, Material, Dichte ...)
        eff = resolve(fil, "filament")
        cfg.update({k: v for k, v in eff.items() if k not in ("name", "inherits", "from", "compatible_printers")})
    cfg.update(args.get("_cfg_override") or {})
    cfg = cfg or None
    res = bambu_analyze.analyze_file(path, plate=int(plate) if plate else None, cfg_override=cfg,
                                     strength=args.get("strength"), load=args.get("load"),
                                     object_strength=args.get("object_strength"))
    # Wohin gehoert jede Empfehlung? (Prozess-, Filament- oder Drucker-Preset)
    proc_keys, fil_keys = _category_keys(res.get("settings_in_file") or {})
    recs = [res.get("recommendations")] + [pl.get("recommendations") for pl in res.get("plates", [])]
    for r in recs:
        for k, v in ((r or {}).get("settings") or {}).items():
            v["preset_kind"] = "process" if k in proc_keys else "filament" if k in fil_keys else "printer"
    res["how_to_read"] = ("slenderness = Höhe/kleinste Basisbreite; separate_column_slenderness = dasselbe für "
                          "einzeln stehende Säulen/Röhren. wall_thickness = 2*Fläche/Umfang je Schicht. "
                          "Überhang-Neigung: 0 Grad = waagerecht nach unten. recommendations sind Regelvorschlaege - prüfen!")
    return res


# Prozess-Einstellungen, die Bambu Studio oft nur intern als Standard führt (fehlen in den Profil-Dateien)
PROCESS_EXTRA = {
    "brim_type", "brim_width", "brim_object_gap", "wall_generator", "detect_thin_wall", "reduce_crossing_wall",
    "seam_position", "enable_support", "support_type", "support_threshold_angle", "sparse_infill_pattern",
    "sparse_infill_density", "wall_loops", "top_shell_layers", "bottom_shell_layers", "line_width",
    "outer_wall_line_width", "inner_wall_line_width", "outer_wall_acceleration", "default_acceleration",
    "travel_acceleration", "enable_overhang_speed", "layer_height", "slow_down_layer_time_process",
}
_proc_keys_cache: set = set()


def _category_keys(proj: dict) -> tuple[set, set]:
    """Welche Schlüssel gehoeren zum Prozess bzw. Filament (für different_settings_to_system)."""
    global _proc_keys_cache
    fil_keys = set()
    if not _proc_keys_cache:
        keys = set()
        for n, e in preset_index("process").items():
            if e["source"] == "system":
                keys.update(e["data"].keys())
        _proc_keys_cache = keys | PROCESS_EXTRA
    proc_keys = set(_proc_keys_cache)
    try:
        proc_keys |= set(resolve(proj.get("print_settings_id", ""), "process").keys())
    except Exception:
        pass
    for n, e in preset_index("filament").items():
        if is_selectable(e) and n.startswith("Generic PLA"):
            fil_keys = set(resolve(n, "filament").keys())
            break
    return proc_keys, fil_keys


def _set_object_meta(ms: str, object_id: str, key: str, value: str) -> tuple[str, bool]:
    m = re.search(r'(<object id="%s">)(.*?)(</object>)' % re.escape(object_id), ms, re.S)
    if not m:
        return ms, False
    body = m.group(2)
    line = f'<metadata key="{key}" value="{value}"/>'
    pat = re.compile(r'<metadata key="%s" value="[^"]*"\s*/>' % re.escape(key))
    head, sep, rest = body.partition("<part")
    if pat.search(head):
        head = pat.sub(lambda _m: line, head, count=1)
    else:
        mm = re.search(r'\n([ \t]*)<metadata key="name"[^>]*/>', head)
        if mm:
            head = head[:mm.end()] + "\n" + mm.group(1) + line + head[mm.end():]
        else:
            head = "\n    " + line + head
    body = head + sep + rest
    return ms[:m.start(2)] + body + ms[m.end(2):], True


FIL_SKIP = {"name", "inherits", "from", "version", "setting_id", "instantiation", "type", "include", "description",
            "filament_settings_id", "filament_extruder_variant", "filament_self_index", "filament_colour",
            "filament_multi_colour", "filament_colour_type", "default_filament_colour"}


def apply_filament_profile(proj: dict, slot: int, name: str) -> int:
    """Setzt Filament-Slot (0-basiert) einer Projekt-Konfiguration auf ein Filament-Preset. Rueckgabe: geaenderte Werte."""
    eff = resolve(name, "filament")
    ids = proj.get("filament_settings_id") or []
    n = len(ids)
    if slot < 0 or slot >= n:
        raise ValueError(f"Filament-Slot {slot + 1} gibt es in der Datei nicht (1..{n}).")
    self_idx = proj.get("filament_self_index") or []
    pvar = proj.get("filament_extruder_variant") or []
    evar = eff.get("filament_extruder_variant") or []
    changed = 0
    for k, v in eff.items():
        if k in FIL_SKIP or k.startswith("compatible_") or k not in proj:
            continue
        cur = proj[k]
        if not isinstance(cur, list) or not isinstance(v, list) or not v:
            continue
        first = next((x for x in v if x != "nil"), v[0])
        if len(cur) == n and not (self_idx and len(cur) == len(self_idx) and n != len(self_idx)):
            if cur[slot] != first:
                cur[slot] = first
                changed += 1
        elif self_idx and len(cur) == len(self_idx):
            for i, si in enumerate(self_idx):
                if str(si) != str(slot + 1):
                    continue
                var = pvar[i] if i < len(pvar) else None
                j = evar.index(var) if var in evar else 0
                val = v[j] if j < len(v) and v[j] != "nil" else first
                if cur[i] != val:
                    cur[i] = val
                    changed += 1
    ids[slot] = name
    if isinstance(proj.get("filament_ids"), list) and slot < len(proj["filament_ids"]) and eff.get("filament_id"):
        proj["filament_ids"][slot] = eff["filament_id"]
    diff = proj.get("different_settings_to_system")
    if isinstance(diff, list) and slot + 1 < len(diff) - 1:
        diff[slot + 1] = ""
    return changed


def tool_apply_3mf(args: dict) -> dict:
    src = Path(args["file"])
    if not src.exists() or src.suffix.lower() != ".3mf":
        raise ValueError("Bitte eine vorhandene .3mf-Datei angeben.")
    settings: dict = args.get("settings") or {}
    obj_settings: dict = args.get("object_settings") or {}
    out = Path(args["output"]) if args.get("output") else src.with_name(src.stem + "_Claude.3mf")
    if out.resolve() == src.resolve():
        raise ValueError("Ausgabe darf nicht die Originaldatei sein.")
    if out.exists() and not args.get("overwrite_output"):
        i = 2
        while out.with_name(f"{out.stem}-{i}.3mf").exists():
            i += 1
        out = out.with_name(f"{out.stem}-{i}.3mf")

    zin = zipfile.ZipFile(src)
    names = zin.namelist()
    proj = json.loads(zin.read("Metadata/project_settings.config"))
    ms = zin.read("Metadata/model_settings.config").decode("utf-8") if "Metadata/model_settings.config" in names else ""

    changes, unknown = [], []
    fil_changes = []
    for slot, pname in (args.get("filament_profiles") or {}).items():
        cnt = apply_filament_profile(proj, int(slot) - 1, pname)
        fil_changes.append({"slot": int(slot), "profile": pname, "values_changed": cnt})
    proc_keys, fil_keys = _category_keys(proj)
    diff = proj.get("different_settings_to_system")
    for k, v in settings.items():
        if k not in proj:
            unknown.append(k)
            continue
        nv = _normalize_value(v, proj[k])
        if nv != proj[k]:
            changes.append({"key": k, "old": _fmt(proj[k]), "new": _fmt(nv)})
            proj[k] = nv
            if isinstance(diff, list) and diff:
                if k in proc_keys:
                    slots = [0]
                elif k in fil_keys:
                    slots = list(range(1, max(2, len(diff) - 1)))
                else:
                    slots = [len(diff) - 1]
                for s in slots:
                    if s < len(diff):
                        cur = [x for x in diff[s].split(";") if x]
                        if k not in cur:
                            cur.append(k)
                        diff[s] = ";".join(sorted(cur))
    if unknown and not args.get("allow_unknown_keys"):
        raise ValueError(f"Nicht im Projekt vorhanden: {unknown}. Schreibweise prüfen (analyze_print_file zeigt die Datei-Einstellungen).")

    # Objekt-Einstellungen (nach object_id oder Objektname)
    obj_changes = []
    if obj_settings:
        name_to_ids: dict = {}
        for m in re.finditer(r'<object id="(\d+)">\s*<metadata key="name" value="([^"]*)"', ms):
            name_to_ids.setdefault(m.group(2), []).append(m.group(1))
        for ref, kv in obj_settings.items():
            ref = str(ref)
            oids = [ref] if re.search(r'<object id="%s">' % re.escape(ref), ms) else name_to_ids.get(ref, [])
            if not oids:
                raise ValueError(f"Objekt nicht gefunden: {ref}")
            for oid in oids:
                for k, v in kv.items():
                    val = v[0] if isinstance(v, list) else v
                    ms, ok = _set_object_meta(ms, oid, k, str(val))
                    if ok:
                        obj_changes.append({"object": ref, "object_id": oid, "key": k, "new": str(val)})

    stale = re.compile(r"Metadata/plate_\d+\.(gcode|gcode\.md5|json)$|Metadata/slice_info\.config$")
    tmp = out.with_suffix(".tmp")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            n = info.filename
            if stale.match(n):
                continue
            if n == "Metadata/project_settings.config":
                zout.writestr(info, json.dumps(proj, indent=4, ensure_ascii=False))
            elif n == "Metadata/model_settings.config" and obj_changes:
                zout.writestr(info, ms.encode("utf-8"))
            else:
                zout.writestr(info, zin.read(n))
    zin.close()
    os.replace(tmp, out)
    return {
        "written": str(out),
        "original_unchanged": str(src),
        "project_changes": changes,
        "filament_changes": fil_changes,
        "object_changes": obj_changes,
        "removed_stale_slice_data": True,
        "next_step": "Datei in Bambu Studio öffnen, neu slicen und die Vorschau prüfen.",
    }


# --------------------------------------------------------------------------------------------
# Tool-Definitionen
# --------------------------------------------------------------------------------------------

_KIND = {"type": "string", "enum": list(KINDS), "default": "filament",
         "description": "filament = Filament-Preset, process = Prozess-/Druckeinstellungen"}

# --------------------------------------------------------------------------------------------
# Echt-Slicen, Ausrichtung, Platte füllen (über Bambu Studio im Hintergrund)
# --------------------------------------------------------------------------------------------

def _system_root(name: str, kind: str) -> str | None:
    idx = preset_index(kind)
    cur = name
    for _ in range(20):
        e = idx.get(cur)
        if not e:
            return None
        if e["source"] == "system":
            return cur
        cur = e["data"].get("inherits")
        if not cur:
            return None
    return None


def _cli_preset(kind: str, name: str, overrides: dict | None, workdir: Path, machine: str | None = None) -> Path:
    """Profil-Datei, die Bambu Studio auf der Kommandozeile versteht.
    System-Profile direkt; eigene/angepasste als aufgelöste Datei mit System-Eltern."""
    idx = preset_index(kind)
    if name not in idx:
        raise KeyError(f"{kind}-Profil nicht gefunden: {name}")
    e = idx[name]
    # Drucker-Profile versteht Bambu Studio direkt; Prozess/Filament immer aufgelöst schreiben,
    # sonst fehlen geerbte Werte (z.B. Dichte -> 0 g im gespeicherten Projekt)
    if e["source"] == "system" and not overrides and kind == "machine":
        return e["path"]
    root = _system_root(name, kind)
    if not root:
        raise KeyError(f"Kein System-Profil als Basis für {name}")
    d = resolve(name, kind)
    for k, v in (overrides or {}).items():
        d[k] = _normalize_value(v, d.get(k))
    d.update({"from": "User", "inherits": root, "name": f"SliceMate {kind}"})
    d.pop("include", None)
    if kind == "process":
        d["print_settings_id"] = d["name"]
    if kind == "filament":
        d["filament_settings_id"] = [d["name"]]
    if machine and kind in ("process", "filament"):
        d["compatible_printers"] = [machine]
        d["compatible_printers_condition"] = ""
    p = workdir / f"{kind}.json"
    p.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    return p


_SKIP_KEYS = {"name", "inherits", "from", "print_settings_id", "compatible_printers", "compatible_printers_condition",
              "setting_id", "instantiation", "version", "filament_settings_id", "printer_settings_id"}


def _presets_from_project(proj: dict, slot: int = 0) -> tuple[str, str, str, dict]:
    """Drucker/Prozess/Filament-Namen einer 3MF + Prozess-Werte, die die Datei geändert hat."""
    machine = proj.get("printer_settings_id") or ""
    if machine not in preset_index("machine"):
        model = proj.get("printer_model") or ""
        noz = (proj.get("nozzle_diameter") or ["0.4"])[0]
        machine = f"{model} {noz} nozzle"
    process = proj.get("print_settings_id") or ""
    if process not in preset_index("process"):
        short = machine.replace("Bambu Lab ", "").split(" ")[0]
        cand = f"0.20mm Standard @BBL {short}"
        process = cand if cand in preset_index("process") else process
    fils = proj.get("filament_settings_id") or []
    fil = fils[slot] if slot < len(fils) else (fils[0] if fils else "")
    if fil not in preset_index("filament"):
        fil = _filament_fallback(fil, machine, (proj.get("filament_type") or ["PLA"])[0])
    proc_keys, _ = _category_keys(proj)
    base = resolve(process, "process") if process in preset_index("process") else {}
    over = {k: proj[k] for k in proc_keys if k in proj and k in base and proj[k] != base[k] and k not in _SKIP_KEYS}
    return machine, process, fil, over


def _filament_fallback(name: str, machine: str, typ: str = "PLA") -> str:
    """Passendes System-Filament für den Drucker, wenn das Profil der Datei hier fehlt."""
    short = machine.replace("Bambu Lab ", "").split(" ")[0]
    m = re.search(r"([\d.]+) nozzle", machine)
    noz = m.group(1) if m else "0.4"
    suffix = f"@BBL {short}" + ("" if noz == "0.4" else f" {noz} nozzle")
    idx = preset_index("filament")
    base = (name or "").split(" @")[0]
    for cand in (f"{base} {suffix}", f"Generic {typ} {suffix}", f"Bambu {typ} Basic {suffix}"):
        if cand in idx and is_selectable(idx[cand]):
            return cand
    for pref in (base + " @", f"Generic {typ} @", f"Generic {typ}"):
        for n, e in idx.items():
            if e["source"] == "system" and is_selectable(e) and n.startswith(pref):
                try:
                    if machine in (resolve(n, "filament").get("compatible_printers") or []):
                        return n
                except Exception:
                    continue
    return name


def _density(fil: str) -> float | None:
    try:
        return float((resolve(fil, "filament").get("filament_density") or ["1.24"])[0])
    except Exception:
        return None


_PLATES = [("textured_plate_temp", "Textured PEI Plate"), ("hot_plate_temp", "High Temp Plate"),
           ("eng_plate_temp", "Engineering Plate"), ("cool_plate_temp", "Cool Plate"),
           ("supertack_plate_temp", "Supertack Plate")]


def _bed_type(fil: str) -> str | None:
    """Druckplatte, die zum Filament passt (Textured PEI bevorzugt) - nötig für STL auf der Kommandozeile."""
    try:
        f = resolve(fil, "filament")
    except Exception:
        return None
    for key, name in _PLATES:
        try:
            if float(str((f.get(key) or ["0"])[0])) > 0:
                return name
        except ValueError:
            continue
    return None


def _bed_extra(fil: str | None, prefer: str | None = None) -> list:
    if prefer:
        return ["--curr-bed-type", str(prefer)]
    b = _bed_type(fil) if fil else None
    return ["--curr-bed-type", b] if b else []


def _stl_presets(args: dict, workdir: Path, proc_over=None, fil_over=None):
    machine = args.get("printer_preset")
    process = args.get("process_preset")
    fil = args.get("filament_preset")
    if not (machine and process and fil):
        raise ValueError("Für STL-Dateien werden Drucker-, Prozess- und Filament-Profil benötigt.")
    ls = [_cli_preset("machine", machine, None, workdir), _cli_preset("process", process, proc_over, workdir, machine)]
    lf = [_cli_preset("filament", fil, fil_over, workdir, machine)]
    return ls, lf, _density(fil)


def _split_settings(settings: dict, ref: dict):
    proc_keys, fil_keys = _category_keys(ref)
    pro, fil = {}, {}
    for k, v in (settings or {}).items():
        (fil if (k in fil_keys and k not in proc_keys) else pro)[k] = v
    return pro, fil


def _sum(plates):
    return {"time_s": sum(p["time_s"] for p in plates), "weight_g": round(sum(p["weight_g"] for p in plates), 2)}


def tool_slice(args: dict) -> dict:
    """Slict die Datei mit Bambu Studio: aktuell und (falls Änderungen übergeben) mit Änderungen."""
    import tempfile
    import bambu_slice
    src = Path(args["file"])
    if not src.exists():
        raise FileNotFoundError(str(src))
    plate = int(args.get("plate") or 0)
    settings = args.get("settings") or {}
    obj_settings = args.get("object_settings") or {}
    fil_profiles = args.get("filament_profiles") or {}
    changed = bool(settings or obj_settings or fil_profiles)
    work = Path(tempfile.mkdtemp(prefix="slicemate_cfg_"))
    try:
        out = {"engine": "Bambu Studio", "file": str(src)}
        if src.suffix.lower() == ".3mf":
            cur = bambu_slice.run(src, ["--ensure-on-bed"], plate)
            if not cur.get("ok"):
                return {**out, "ok": False, "error": cur.get("error")}
            out["current"] = cur["plates"]
            if changed:
                mod = work / "geaendert.3mf"
                tool_apply_3mf({"file": str(src), "settings": settings, "object_settings": obj_settings,
                                "filament_profiles": fil_profiles, "output": str(mod), "overwrite_output": True,
                                "allow_unknown_keys": True})
                new = bambu_slice.run(mod, ["--ensure-on-bed"], plate)
                if not new.get("ok"):
                    return {**out, "ok": False, "error": "Mit Änderungen: " + str(new.get("error"))}
                out["proposed"] = new["plates"]
        elif src.suffix.lower() == ".stl":
            ls, lf, dens = _stl_presets(args, work)
            bed = _bed_extra(args["filament_preset"])
            cur = bambu_slice.run(src, ["--ensure-on-bed", "--arrange", "1"] + bed, 0, load_settings=ls,
                                  load_filaments=lf, density=dens)
            if not cur.get("ok"):
                return {**out, "ok": False, "error": cur.get("error")}
            out["current"] = cur["plates"]
            if changed:
                ref = resolve(args["process_preset"], "process")
                ref.update(resolve(args["filament_preset"], "filament"))
                pro, fil = _split_settings(settings, ref)
                fil_name = (fil_profiles or {}).get("1") or args["filament_preset"]
                w2 = work / "neu"
                w2.mkdir()
                ls2, lf2, dens2 = _stl_presets({**args, "filament_preset": fil_name}, w2, pro, fil)
                new = bambu_slice.run(src, ["--ensure-on-bed", "--arrange", "1"] + _bed_extra(fil_name), 0,
                                      load_settings=ls2, load_filaments=lf2, density=dens2)
                if not new.get("ok"):
                    return {**out, "ok": False, "error": "Mit Änderungen: " + str(new.get("error"))}
                out["proposed"] = new["plates"]
        else:
            raise ValueError("Echt-Slicen geht mit .3mf und .stl")
        out["ok"] = True
        out["current_total"] = _sum(out["current"])
        if "proposed" in out:
            out["proposed_total"] = _sum(out["proposed"])
            out["delta"] = {"time_s": out["proposed_total"]["time_s"] - out["current_total"]["time_s"],
                            "weight_g": round(out["proposed_total"]["weight_g"] - out["current_total"]["weight_g"], 2)}
        return out
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _single_object(src: Path, plate: int | None):
    meshes, proj, plates = bambu_analyze.plate_meshes(str(src), plate)
    total = sum(len(p["object_ids"]) for p in plates)
    return meshes, proj, plates, (len(meshes) == 1 and total == 1)


def tool_orient(args: dict) -> dict:
    """Schlägt die beste Lage vor (Stützen, Auflage, Höhe, Kippen, Festigkeit) und prüft die besten echt."""
    import tempfile
    import bambu_slice
    src = Path(args["file"])
    plate = int(args["plate"]) if args.get("plate") else None
    meshes, proj, plates, single = _single_object(src, plate)
    if not meshes:
        raise ValueError("Keine Objekte gefunden.")
    cfg = dict(proj)
    if src.suffix.lower() == ".stl" and args.get("process_preset"):
        cfg = resolve(args["process_preset"], "process")
    load = args.get("load")
    res = {"file": str(src), "objects": [], "verified": False, "single": single}
    for oid, name, tris in meshes[:6]:
        opts = bambu_analyze.orientation_options(tris, cfg, load)
        res["objects"].append({"object_id": oid, "name": name, "options": opts[:6]})
    if not single:
        res["note"] = ("Mehrere Objekte: Vorschläge pro Objekt. In Bambu Studio das Objekt wählen und mit "
                       "„Auf Fläche legen“ (F) bzw. Drehen (R) ausrichten.")
        for ob in res["objects"]:
            ob["options"][0]["best"] = True
        return res
    opts = res["objects"][0]["options"]
    if not args.get("verify", True) or not bambu_slice.find_exe():
        opts[0]["best"] = True
        return res
    top = opts[:4]
    if not any(o["rx"] == 0 and o["ry"] == 0 for o in top):
        cur = next((o for o in bambu_analyze.orientation_options(meshes[0][2], cfg, load)
                    if o["rx"] == 0 and o["ry"] == 0), None)
        if cur:
            top = top[:3] + [cur]
    work = Path(tempfile.mkdtemp(prefix="slicemate_cfg_"))
    # Fair vergleichen: immer mit Stützen rechnen (sonst wirkt eine Lage mit schwebenden Teilen billig)
    sup_on = {"enable_support": "1", "support_type": "tree(auto)"}
    try:
        kw = {}
        slice_src = src
        if src.suffix.lower() == ".stl":
            pcfg = resolve(args["process_preset"], "process") if args.get("process_preset") else {}
            over = {} if str(pcfg.get("enable_support")) == "1" else sup_on
            res["support_was_off"] = bool(over)
            ls, lf, dens = _stl_presets(args, work, over or None)
            kw = {"load_settings": ls, "load_filaments": lf, "density": dens}
        elif str(proj.get("enable_support")) != "1":
            res["support_was_off"] = True
            slice_src = work / "mit_stuetzen.3mf"
            tool_apply_3mf({"file": str(src), "settings": sup_on, "output": str(slice_src), "overwrite_output": True,
                            "allow_unknown_keys": True})
        kw["timeout"] = 120
        for o in top:
            extra = ["--ensure-on-bed"]
            if o["rx"]:
                extra += ["--rotate-x", f"{o['rx']:g}"]
            if o["ry"]:
                extra += ["--rotate-y", f"{o['ry']:g}"]
            if src.suffix.lower() == ".stl":
                extra += ["--arrange", "1"] + _bed_extra(args.get("filament_preset"))
            r = bambu_slice.run(slice_src, extra, plate or 0, **kw)
            if r.get("ok") and r["plates"]:
                pl = r["plates"][0]
                o["real"] = {"time_s": pl["time_s"], "weight_g": pl["weight_g"], "warning": pl["warning"]}
            else:
                o["real"] = {"error": r.get("error")}
    finally:
        shutil.rmtree(work, ignore_errors=True)
    ok = [o for o in top if "time_s" in o.get("real", {})]
    if not ok:
        opts[0]["best"] = True
        return res
    res["verified"] = True
    tb = min(x["real"]["time_s"] for x in ok) or 1
    gb = min(x["real"]["weight_g"] for x in ok) or 1
    sb = min(x["support_area_mm2"] for x in ok)
    bb = max(x["bed_contact_mm2"] for x in ok) or 1
    for o in ok:
        pen = 0.0
        # Stützen kosten Oberfläche und Nacharbeit, wenig Auflage kostet Haftung
        pen += min(0.4, (o["support_area_mm2"] - sb) * 0.0002)
        if o["bed_contact_mm2"] < 0.5 * bb:
            pen += 0.1
        if o["rx"] == 0 and o["ry"] == 0:
            pen -= 0.03  # bei Gleichstand nichts ändern
        if "kippgefährdet" in o["notes"]:
            pen += 0.25
        if "kaum Auflage" in o["notes"]:
            pen += 0.3
        if any("Schichten quer" in n for n in o["notes"]):
            pen += 0.35 if load in ("zug", "biegung") else 0.1
        if "floating" in (o["real"].get("warning") or "").lower():
            pen += 0.5
            o["notes"].append("schwebende Bereiche")
        o["final_score"] = round(o["real"]["time_s"] / tb + 0.6 * o["real"]["weight_g"] / gb + pen, 3)
    min(ok, key=lambda o: o["final_score"])["best"] = True
    res["objects"][0]["options"] = sorted(top, key=lambda o: o.get("final_score", 99))
    return res


def _unique_out(src: Path, suffix: str) -> Path:
    out = src.with_name(f"{src.stem}{suffix}.3mf")
    i = 2
    while out.exists():
        out = src.with_name(f"{src.stem}{suffix}-{i}.3mf")
        i += 1
    return out


def tool_apply_orientation(args: dict) -> dict:
    """Speichert eine gedrehte Kopie als 3MF (Bambu Studio dreht und legt auf die Platte)."""
    import tempfile
    import bambu_slice
    src = Path(args["file"])
    rx, ry = float(args.get("rx") or 0), float(args.get("ry") or 0)
    if src.suffix.lower() == ".3mf" and not _single_object(src, None)[3]:
        raise ValueError("Automatisch drehen geht nur bei Dateien mit einem Objekt.")
    out = Path(args["output"]) if args.get("output") else _unique_out(src, "_gedreht")
    extra = ["--ensure-on-bed", "--arrange", "1"]
    if rx:
        extra += ["--rotate-x", f"{rx:g}"]
    if ry:
        extra += ["--rotate-y", f"{ry:g}"]
    work = Path(tempfile.mkdtemp(prefix="slicemate_cfg_"))
    try:
        kw = {}
        sup = {"enable_support": "1", "support_type": "tree(auto)"} if args.get("enable_support") else None
        if src.suffix.lower() == ".stl":
            ls, lf, _ = _stl_presets(args, work, sup)
            kw = {"load_settings": ls, "load_filaments": lf}
        if src.suffix.lower() == ".stl":
            extra += _bed_extra(args.get("filament_preset"))
        target = work / "gedreht.3mf" if (sup and src.suffix.lower() == ".3mf") else out
        r = bambu_slice.run(src, extra, slice_=False, export_3mf=target, **kw)
        if r.get("ok") and target != out:
            tool_apply_3mf({"file": str(target), "settings": sup, "output": str(out), "overwrite_output": True,
                            "allow_unknown_keys": True})
    finally:
        shutil.rmtree(work, ignore_errors=True)
    if not r.get("ok"):
        raise RuntimeError(r.get("error") or "Drehen fehlgeschlagen")
    return {"ok": True, "output": str(out)}


def _fill_presets(src: Path, proj: dict, args: dict):
    if src.suffix.lower() == ".stl":
        return args.get("printer_preset"), args.get("process_preset"), args.get("filament_preset"), {}
    return _presets_from_project(proj)


def _fill_project(src: Path, proj: dict, meshes, n: int, machine, process, fil, over, out: Path, work: Path) -> dict:
    """Baut ein Projekt mit n Kopien (Bambu Studio klont und ordnet an).
    Anordnen mit Stützen legt jede Kopie auf eine eigene Platte - darum ohne Stützen anordnen
    und die Stützen danach in der Kopie wieder einschalten."""
    import bambu_slice
    stl = work / f"{re.sub(r'[^A-Za-z0-9_.-]+', '_', meshes[0][1])[:40] or 'objekt'}.stl"
    if not stl.exists():
        bambu_slice.write_stl([t for m in meshes for t in m[2]], stl, meshes[0][1])
    pcfg = resolve(process, "process")
    pcfg.update(over)
    sup = str(pcfg.get("enable_support", "0"))
    arr_over = dict(over)
    if sup == "1":
        arr_over["enable_support"] = "0"
    w = work / f"n{n}"
    w.mkdir(exist_ok=True)
    ls = [_cli_preset("machine", machine, None, w), _cli_preset("process", process, arr_over, w, machine)]
    lf = [_cli_preset("filament", fil, None, w, machine)]
    extra = ["--ensure-on-bed", "--arrange", "1"]
    if n > 1:
        extra = ["--clone-objects", str(n)] + extra
    extra += _bed_extra(fil, proj.get("curr_bed_type"))
    tmp = w / "angeordnet.3mf"
    r = bambu_slice.run(stl, extra, slice_=False, export_3mf=tmp, load_settings=ls, load_filaments=lf)
    if not r.get("ok"):
        return {"ok": False, "error": r.get("error")}
    if sup == "1":
        fix = {"enable_support": "1"}
        for k in ("support_type", "support_threshold_angle", "support_on_build_plate_only"):
            if k in pcfg:
                fix[k] = pcfg[k]
        tool_apply_3mf({"file": str(tmp), "settings": fix, "output": str(out), "overwrite_output": True,
                        "allow_unknown_keys": True})
    else:
        shutil.copy2(tmp, out)
    return {"ok": True, "output": str(out)}


def tool_fill(args: dict) -> dict:
    """Wie viele Kopien passen auf die Platte und wie viel Zeit spart das pro Teil (echt geslict)."""
    import tempfile
    import bambu_slice
    src = Path(args["file"])
    plate = int(args["plate"]) if args.get("plate") else None
    meshes, proj, plates = bambu_analyze.plate_meshes(str(src), plate)
    if not meshes:
        raise ValueError("Keine Objekte gefunden.")
    machine, process, fil, over = _fill_presets(src, proj, args)
    if not (machine and process and fil):
        raise ValueError("Drucker-, Prozess- und Filament-Profil werden benötigt.")
    mcfg = resolve(machine, "machine")
    pcfg = resolve(process, "process")
    pcfg.update(over)
    bed = bambu_analyze.printable_area(proj if proj.get("printable_area") else mcfg) or (256, 256)
    brim = 0.0
    if str(pcfg.get("brim_type", "auto_brim")) != "no_brim":
        brim = float(bambu_analyze._num(pcfg.get("brim_width"), 0) or 0)
    est = bambu_analyze.fill_estimate([m[2] for m in meshes], bed, gap=6.0, brim=brim)
    res = {"file": str(src), "bed_mm": [round(b) for b in bed], "objects_on_plate": len(meshes), **est,
           "presets": {"printer": machine, "process": process, "filament": fil},
           "can_export": len(meshes) == 1, "verified": False}
    if not args.get("verify", True) or not bambu_slice.find_exe():
        return res
    work = Path(tempfile.mkdtemp(prefix="slicemate_cfg_"))
    try:
        def sl(n):
            proj_file = work / f"platte_{n}.3mf"
            b = _fill_project(src, proj, meshes, n, machine, process, fil, over, proj_file, work)
            if not b.get("ok"):
                return None, b.get("error")
            r = bambu_slice.run(proj_file, [], 0, density=_density(fil))
            if not r.get("ok"):
                return None, r.get("error")
            used = [p for p in r["plates"] if p["objects"]]
            if len(used) != 1 or used[0]["objects"] < n:
                return None, "passt nicht auf eine Platte"
            return used[0], None
        one, err = sl(1)
        if not one:
            res["error"] = err
            return res
        res["single"] = {"time_s": one["time_s"], "weight_g": one["weight_g"]}
        n = min(int(args.get("max_count") or est["grid_max"]), 60)
        tried = []
        while n > 1:
            r, _ = sl(n)
            tried.append(n)
            if r:
                per = r["time_s"] / n
                res["fill"] = {"count": n, "time_s": r["time_s"], "weight_g": r["weight_g"],
                               "per_part_time_s": round(per),
                               "saving_pct": round((1 - per / one["time_s"]) * 100) if one["time_s"] else 0}
                break
            n = max(1, int(n * 0.8)) if n > 5 else n - 1
        res["tried"] = tried
        res["verified"] = True
        return res
    finally:
        shutil.rmtree(work, ignore_errors=True)


def tool_export_fill(args: dict) -> dict:
    """Speichert die Platte mit N Kopien als neues 3MF-Projekt (nur bei einem Objekt auf der Platte)."""
    import tempfile
    src = Path(args["file"])
    n = int(args["count"])
    meshes, proj, _ = bambu_analyze.plate_meshes(str(src), int(args["plate"]) if args.get("plate") else None)
    if len(meshes) != 1:
        raise ValueError("Als Projekt speichern geht nur bei einem Objekt auf der Platte.")
    machine, process, fil, over = _fill_presets(src, proj, args)
    out = Path(args["output"]) if args.get("output") else _unique_out(src, f"_x{n}")
    work = Path(tempfile.mkdtemp(prefix="slicemate_cfg_"))
    try:
        r = _fill_project(src, proj, meshes, n, machine, process, fil, over, out, work)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    if not r.get("ok"):
        raise RuntimeError(r.get("error") or "Speichern fehlgeschlagen")
    return {"ok": True, "output": str(out), "presets": {"printer": machine, "process": process, "filament": fil}}


TOOLS = {
    "bambu_status": {
        "fn": tool_status,
        "description": "Bambu-Studio-Ordner, ob Bambu Studio läuft, gewählte Drucker/Filament/Prozess-Presets und eigene Presets. Als erstes aufrufen.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    "search_presets": {
        "fn": tool_search,
        "description": "Sucht auswählbare Presets (System und eigene). Alle Woerter in 'query' müssen im Namen vorkommen.",
        "inputSchema": {"type": "object", "properties": {
            "kind": _KIND,
            "query": {"type": "string", "description": "z.B. 'PETG', 'Generic PLA', '0.20mm Standard'"},
            "printer": {"type": "string", "description": "z.B. 'P2S', 'X1C', 'A1'"},
            "nozzle": {"type": "string", "description": "z.B. '0.4'"},
            "source": {"type": "string", "enum": ["all", "system", "user"], "default": "all"},
            "limit": {"type": "integer", "default": 40}}},
    },
    "get_preset": {
        "fn": tool_get,
        "description": "Effektive Einstellungen eines Presets inkl. Vererbung. Standard: wichtigste Werte; all=true für alle.",
        "inputSchema": {"type": "object", "properties": {
            "kind": _KIND, "name": {"type": "string"},
            "keys": {"type": "array", "items": {"type": "string"}},
            "all": {"type": "boolean", "default": False}}, "required": ["name"]},
    },
    "create_preset": {
        "fn": tool_create,
        "description": ("Legt ein eigenes Filament- oder Prozess-Preset an (overwrite=true ersetzt, vorher Backup). "
                        "Erbt von einem auswählbaren Preset und überschreibt nur die angegebenen Werte. dry_run=true zeigt nur die Änderungen."),
        "inputSchema": {"type": "object", "properties": {
            "kind": _KIND,
            "name": {"type": "string", "description": "z.B. 'Sunlu PETG @BBL P2S 0.4 nozzle' oder '0.20mm Standard @BBL P2S - Waben'"},
            "inherits": {"type": "string", "description": "Basis-Preset, z.B. 'Generic PETG @BBL P2S' oder '0.20mm Standard @BBL P2S'"},
            "settings": {"type": "object", "description": "Schlüssel -> Wert, z.B. {\"brim_width\": 10, \"wall_loops\": 1}"},
            "overwrite": {"type": "boolean", "default": False},
            "dry_run": {"type": "boolean", "default": False},
            "save_to_bambu": {"type": "boolean", "default": True,
                              "description": "Direkt in den Bambu-Studio-Profilordner schreiben"},
            "export_json": {"type": "boolean", "default": False,
                            "description": "Zusätzlich als JSON-Datei zum Importieren speichern (z.B. bei Bambu-Cloud-Sync)"},
            "export_dir": {"type": "string", "description": "Zielordner für export_json (Standard: Dokumente > SliceMate Profile)"},
            "allow_unknown_keys": {"type": "boolean", "default": False}},
            "required": ["name", "inherits", "settings"]},
    },
    "delete_preset": {
        "fn": tool_delete,
        "description": "Entfernt ein eigenes Preset (wird nach BambuStudio/claude_backups verschoben).",
        "inputSchema": {"type": "object", "properties": {"kind": _KIND, "name": {"type": "string"}}, "required": ["name"]},
    },
    "list_print_files": {
        "fn": tool_list_files,
        "description": "Zuletzt in Bambu Studio geöffnete Projekte und neueste .3mf/.stl/.gcode in Downloads, Dokumente, Desktop.",
        "inputSchema": {"type": "object", "properties": {
            "folders": {"type": "array", "items": {"type": "string"}, "description": "Optional andere Ordner"},
            "limit": {"type": "integer", "default": 20}}},
    },
    "analyze_print_file": {
        "fn": tool_analyze,
        "description": ("Prüft eine Druckdatei (.3mf Projekt, .stl, .gcode). Pro Platte/Objekt: Masse, Kontaktfläche, Schlankheit/Kippgefahr, "
                        "Wandstärke (erkennt Waben/dünne Wände), Inseln/Löcher pro Schicht, Überhänge, grobe Schichtzeit, "
                        "Objekt-Overrides, Slicer-Warnungen, G-Code-Statistik (falls geslict) und regelbasierte Einstellungsvorschlaege. "
                        "Mit Stabilitäts-Markierung (#deko/#normal/#stabil/#max[-druck|-biegung|-zug|-schlag] im Namen oder per Parameter) "
                        "zusätzlich Wände/Deckschichten/Infill-Muster/-Dichte pro Objekt inkl. Materialschätzung."),
        "inputSchema": {"type": "object", "properties": {
            "file": {"type": "string", "description": "Voller Pfad"},
            "plate": {"type": "integer", "description": "Nur diese Platte prüfen"},
            "process_preset": {"type": "string", "description": "Nur bei STL: Prozess-Preset als Bezug"},
            "filament_preset": {"type": "string", "description": "Filament-Preset, mit dem gedruckt wird (überschreibt das Filament der Datei für die Bewertung)"},
            "strength": {"type": "string", "enum": ["deko", "normal", "stabil", "max"],
                         "description": "Stabilität für ALLE Objekte (sonst gelten Tags wie '#stabil' im Objekt-/Platten-/Dateinamen)"},
            "load": {"type": "string", "enum": ["allround", "druck", "biegung", "zug", "schlag"],
                     "description": "Lastart zu 'strength'"},
            "object_strength": {"type": "object",
                                "description": "Pro Objekt (Name oder id) -> 'stabil', 'max-druck', 'stabil-biegung' ..."}},
            "required": ["file"]},
    },
    "apply_settings_to_3mf": {
        "fn": tool_apply_3mf,
        "description": ("Speichert eine KOPIE der 3MF ('<name>_Claude.3mf') mit geänderten Projekt-Einstellungen und/oder "
                        "Einstellungen für einzelne Objekte. Original bleibt unverändert, alte Slice-Daten werden entfernt."),
        "inputSchema": {"type": "object", "properties": {
            "file": {"type": "string"},
            "settings": {"type": "object", "description": "Projektweit, z.B. {\"wall_generator\": \"arachne\", \"brim_type\": \"outer_only\"}"},
            "object_settings": {"type": "object", "description": "Pro Objekt (id oder Name) -> {Schlüssel: Wert}, z.B. {\"Wabe.stl\": {\"brim_width\": \"10\"}}"},
            "filament_profiles": {"type": "object", "description": "Filament-Slot (1-basiert) -> Filament-Preset, z.B. {\"1\": \"Bambu PLA Pure @BBL P2S 0.4 nozzle\"} - übernimmt alle Werte des Profils für diesen Slot"},
            "output": {"type": "string", "description": "Optionaler Zielpfad"},
            "overwrite_output": {"type": "boolean", "default": False},
            "allow_unknown_keys": {"type": "boolean", "default": False}},
            "required": ["file"]},
    },
    "slice_print_file": {
        "fn": tool_slice,
        "description": ("Slict die Datei wirklich mit Bambu Studio (im Hintergrund) und liefert exakte Druckzeit und Gramm pro Platte. "
                        "Mit settings/object_settings/filament_profiles zusätzlich eine Variante mit Änderungen (Vorher/Nachher). "
                        "STL braucht printer_preset, process_preset und filament_preset."),
        "inputSchema": {"type": "object", "properties": {
            "file": {"type": "string"}, "plate": {"type": "integer", "description": "0 = alle Platten"},
            "settings": {"type": "object"}, "object_settings": {"type": "object"}, "filament_profiles": {"type": "object"},
            "printer_preset": {"type": "string"}, "process_preset": {"type": "string"}, "filament_preset": {"type": "string"}},
            "required": ["file"]},
    },
    "suggest_orientation": {
        "fn": tool_orient,
        "description": ("Rechnet mögliche Lagen durch (Stützfläche, Auflage, Höhe, Kippgefahr, Festigkeit je Lastart) und prüft die "
                        "besten mit Bambu Studio echt (Zeit, Gramm). Bei einem Objekt kann apply_orientation eine gedrehte Kopie speichern."),
        "inputSchema": {"type": "object", "properties": {
            "file": {"type": "string"}, "plate": {"type": "integer"},
            "load": {"type": "string", "enum": ["allround", "druck", "biegung", "zug", "schlag"]},
            "verify": {"type": "boolean", "default": True},
            "printer_preset": {"type": "string"}, "process_preset": {"type": "string"}, "filament_preset": {"type": "string"}},
            "required": ["file"]},
    },
    "apply_orientation": {
        "fn": tool_apply_orientation,
        "description": "Speichert eine gedrehte Kopie '<name>_gedreht.3mf' (rx/ry in Grad aus suggest_orientation). Original bleibt.",
        "inputSchema": {"type": "object", "properties": {
            "file": {"type": "string"}, "rx": {"type": "number"}, "ry": {"type": "number"},
            "enable_support": {"type": "boolean", "description": "Stützen in der Kopie einschalten"},
            "printer_preset": {"type": "string"}, "process_preset": {"type": "string"}, "filament_preset": {"type": "string"}},
            "required": ["file"]},
    },
    "plate_fill": {
        "fn": tool_fill,
        "description": ("Wie viele Kopien der Platte passen auf das Druckbett und wie viel Zeit spart das pro Teil? "
                        "Prüft mit Bambu Studio (klonen + anordnen + slicen)."),
        "inputSchema": {"type": "object", "properties": {
            "file": {"type": "string"}, "plate": {"type": "integer"}, "max_count": {"type": "integer"},
            "printer_preset": {"type": "string"}, "process_preset": {"type": "string"}, "filament_preset": {"type": "string"}},
            "required": ["file"]},
    },
    "export_plate_fill": {
        "fn": tool_export_fill,
        "description": "Speichert die Platte mit count Kopien als neues Projekt '<name>_xN.3mf' (nur bei einem Objekt).",
        "inputSchema": {"type": "object", "properties": {
            "file": {"type": "string"}, "plate": {"type": "integer"}, "count": {"type": "integer"},
            "printer_preset": {"type": "string"}, "process_preset": {"type": "string"}, "filament_preset": {"type": "string"}},
            "required": ["file", "count"]},
    },
}

# Alte Namen weiter unterstützen
TOOLS_ALIASES = {"search_filament_presets": "search_presets", "get_filament_preset": "get_preset",
                 "create_filament_preset": "create_preset", "delete_filament_preset": "delete_preset"}


# --------------------------------------------------------------------------------------------
# MCP / JSON-RPC über stdio
# --------------------------------------------------------------------------------------------

def send(msg: dict):
    sys.stdout.write(json.dumps(msg, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def handle(req: dict):
    method = req.get("method")
    rid = req.get("id")
    params = req.get("params") or {}
    if rid is None:
        return
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": rid, "result": {
            "protocolVersion": params.get("protocolVersion", PROTOCOL_VERSION),
            "capabilities": {"tools": {}},
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            "instructions": INSTRUCTIONS,
        }})
    elif method == "ping":
        send({"jsonrpc": "2.0", "id": rid, "result": {}})
    elif method == "tools/list":
        send({"jsonrpc": "2.0", "id": rid, "result": {"tools": [
            {"name": n, "description": t["description"], "inputSchema": t["inputSchema"]} for n, t in TOOLS.items()
        ]}})
    elif method == "tools/call":
        name = TOOLS_ALIASES.get(params.get("name"), params.get("name"))
        tool = TOOLS.get(name)
        if not tool:
            send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32602, "message": f"Unbekanntes Tool: {name}"}})
            return
        try:
            out = tool["fn"](params.get("arguments") or {})
            send({"jsonrpc": "2.0", "id": rid, "result": {
                "content": [{"type": "text", "text": json.dumps(out, indent=1, ensure_ascii=False, default=str)}]}})
        except Exception as ex:
            send({"jsonrpc": "2.0", "id": rid, "result": {
                "content": [{"type": "text", "text": f"Fehler: {type(ex).__name__}: {ex}"}], "isError": True}})
    else:
        send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"Methode nicht unterstützt: {method}"}})


def main():
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
            continue
        handle(req)


if __name__ == "__main__":
    main()
