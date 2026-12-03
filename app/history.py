"""Druckhistorie mit Bewertung. Lernt ohne KI aus deinen eigenen Drucken:
welche Einstellungen bei deinem Drucker + Filament gut liefen und welche Fehler sich wiederholen."""
import json
import os
import secrets
import time
from pathlib import Path

DIR = Path(os.environ.get("APPDATA", str(Path.home()))) / "SliceMate"
FILE = DIR / "history.json"
MAX = 500

# Einstellungen, die wir uns pro Druck merken (Kern für Haftung, Festigkeit, Fäden, Tempo)
KEY_SETTINGS = [
    "layer_height", "wall_loops", "sparse_infill_density", "sparse_infill_pattern", "top_shell_layers",
    "bottom_shell_layers", "wall_generator", "brim_type", "brim_width", "enable_support", "support_type",
    "z_hop", "reduce_crossing_wall", "default_acceleration", "outer_wall_acceleration", "outer_wall_speed",
    "nozzle_temperature", "nozzle_temperature_initial_layer", "hot_plate_temp", "textured_plate_temp",
    "filament_retraction_length", "retraction_length", "fan_max_speed", "slow_down_layer_time", "filament_flow_ratio",
]

LABELS = {
    "layer_height": "Schichthöhe", "wall_loops": "Wände", "sparse_infill_density": "Infill",
    "sparse_infill_pattern": "Infill-Muster", "top_shell_layers": "Deckschichten oben",
    "bottom_shell_layers": "Deckschichten unten", "wall_generator": "Wandgenerator", "brim_type": "Brim",
    "brim_width": "Brim-Breite", "enable_support": "Stützen", "support_type": "Stützen-Art", "z_hop": "Z-Hop",
    "reduce_crossing_wall": "Wände nicht kreuzen", "default_acceleration": "Beschleunigung",
    "outer_wall_acceleration": "Beschl. Außenwand", "outer_wall_speed": "Tempo Außenwand",
    "nozzle_temperature": "Düse", "nozzle_temperature_initial_layer": "Düse 1. Schicht",
    "hot_plate_temp": "Bett (glatt)", "textured_plate_temp": "Bett (texturiert)",
    "filament_retraction_length": "Rückzug", "retraction_length": "Rückzug", "fan_max_speed": "Lüfter max",
    "slow_down_layer_time": "Min. Schichtzeit", "filament_flow_ratio": "Flussrate",
}


def _load() -> list:
    try:
        return json.loads(FILE.read_text(encoding="utf-8"))
    except Exception:
        return []


def _save(items: list):
    DIR.mkdir(parents=True, exist_ok=True)
    tmp = FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(items[-MAX:], ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(FILE)


def _first(v):
    if isinstance(v, list):
        return v[0] if v else None
    return v


def snapshot(settings_in_file: dict | None, changes: dict | None) -> dict:
    """Kern-Einstellungen eines Drucks: Datei-Werte + übernommene Änderungen."""
    snap = {}
    for k in KEY_SETTINGS:
        v = (settings_in_file or {}).get(k)
        if v is not None:
            snap[k] = str(_first(v))
    for k, v in (changes or {}).items():
        if k in KEY_SETTINGS:
            snap[k] = str(_first(v))
    return snap


def add(entry: dict) -> dict:
    items = _load()
    e = {"id": secrets.token_hex(5), "date": time.strftime("%Y-%m-%d %H:%M"), "rating": None, "symptom": None,
         "note": "", **entry}
    items.append(e)
    _save(items)
    return e


def list_all() -> list:
    return list(reversed(_load()))


def rate(entry_id: str, rating: str | None, symptom: str | None = None, note: str | None = None) -> dict:
    items = _load()
    for e in items:
        if e["id"] == entry_id:
            e["rating"] = rating if rating in ("gut", "problem") else None
            e["symptom"] = symptom if e["rating"] == "problem" else None
            if note is not None:
                e["note"] = str(note)[:500]
            e["rated"] = time.strftime("%Y-%m-%d %H:%M")
            _save(items)
            return e
    raise KeyError("Eintrag nicht gefunden")


def delete(entry_id: str) -> bool:
    items = _load()
    n = len(items)
    items = [e for e in items if e["id"] != entry_id]
    _save(items)
    return len(items) < n


def _ftype(e):
    return (e.get("filament_type") or "").upper()


def insights(printer: str | None = None, filament: str | None = None, filament_type: str | None = None,
             symptom_titles: dict | None = None) -> dict:
    """Was deine bewerteten Drucke mit diesem Drucker + Filament zeigen."""
    items = [e for e in _load() if e.get("rating")]
    ft = (filament_type or "").upper()
    fbase = (filament or "").split(" @")[0]

    def match(e):
        if printer and e.get("printer") and e["printer"] != printer:
            return False
        if fbase and (e.get("filament") or "").split(" @")[0] == fbase:
            return True
        return bool(ft) and _ftype(e) == ft
    rel = [e for e in items if match(e)]
    scope = fbase or ft or "alle Filamente"
    out = {"scope": scope, "printer": printer, "count": len(rel),
           "good": sum(1 for e in rel if e["rating"] == "gut"),
           "problem": sum(1 for e in rel if e["rating"] == "problem"), "hints": [], "proven": [], "symptoms": {}}
    if not rel:
        return out
    for e in rel:
        if e["rating"] == "problem" and e.get("symptom"):
            out["symptoms"][e["symptom"]] = out["symptoms"].get(e["symptom"], 0) + 1
    titles = symptom_titles or {}
    for s, n in sorted(out["symptoms"].items(), key=lambda kv: -kv[1]):
        if n >= 2:
            out["hints"].append({"type": "repeat", "symptom": s,
                                 "text": f"{titles.get(s, s)} hattest du damit schon {n}×. Die Fehlerhilfe zeigt passende Änderungen."})
    # Bewährte Werte: in >= 2 guten Drucken gleich und in keinem Problem-Druck
    good = [e for e in rel if e["rating"] == "gut"]
    bad = [e for e in rel if e["rating"] == "problem"]
    for k in KEY_SETTINGS:
        vals = {}
        for e in good:
            v = (e.get("settings") or {}).get(k)
            if v is not None:
                vals[v] = vals.get(v, 0) + 1
        if not vals:
            continue
        v, n = max(vals.items(), key=lambda kv: kv[1])
        bad_n = sum(1 for e in bad if (e.get("settings") or {}).get(k) == v)
        if n >= 2 and bad_n == 0 and n >= 0.6 * len(good):
            out["proven"].append({"key": k, "label": LABELS.get(k, k), "value": v, "good": n})
        # Problem-Werte: in >= 2 Problemen gleich, in keinem guten
        bvals = {}
        for e in bad:
            bv = (e.get("settings") or {}).get(k)
            if bv is not None:
                bvals[bv] = bvals.get(bv, 0) + 1
        for bv, bn in bvals.items():
            gn = sum(1 for e in good if (e.get("settings") or {}).get(k) == bv)
            if bn >= 2 and gn == 0:
                out["hints"].append({"type": "bad_value", "key": k,
                                     "text": f"{LABELS.get(k, k)} = {bv} war {bn}× bei Problem-Drucken dabei, nie bei guten."})
    out["proven"] = out["proven"][:8]
    return out
