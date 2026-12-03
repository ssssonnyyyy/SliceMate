"""
Analyse von Druckdateien (Bambu-3MF, STL, G-Code) ohne externe Abhängigkeiten.

Geometrie: das Modell wird virtuell in Schichten geschnitten. Daraus ergeben sich
Grundfläche, Wandstärke (2*Fläche/Umfang), Inseln und Löcher pro Schicht,
Überhänge, Kippneigung und eine grobe Schichtzeit. Darauf bauen Regeln auf, die
Einstellungen für schnelles, aber sicheres Drucken vorschlagen.
"""
import json
import math
import re
import struct
import zipfile
from pathlib import Path

import bambu_strength

# ---------------------------------------------------------------------------------------------
# Mesh laden
# ---------------------------------------------------------------------------------------------

IDENT = (1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0)


def parse_transform(s):
    if not s:
        return IDENT
    v = tuple(float(x) for x in s.split())
    return v if len(v) == 12 else IDENT


def compose(a, b):
    """Erst a, dann b anwenden (3MF-Konvention: p' = p * M)."""
    A = [[a[0], a[1], a[2]], [a[3], a[4], a[5]], [a[6], a[7], a[8]], [a[9], a[10], a[11]]]
    B = [[b[0], b[1], b[2]], [b[3], b[4], b[5]], [b[6], b[7], b[8]], [b[9], b[10], b[11]]]
    R = []
    for i in range(4):
        row = []
        for j in range(3):
            s = sum(A[i][k] * B[k][j] for k in range(3))
            if i == 3:
                s += B[3][j]
            row.append(s)
        R.extend(row)
    return tuple(R)


def apply(m, x, y, z):
    return (x * m[0] + y * m[3] + z * m[6] + m[9],
            x * m[1] + y * m[4] + z * m[7] + m[10],
            x * m[2] + y * m[5] + z * m[8] + m[11])


_RE_OBJ = re.compile(r'<object\b([^>]*)>(.*?)</object>', re.S)
_RE_ATTR = re.compile(r'([\w:]+)="([^"]*)"')
_RE_VERT = re.compile(r'<vertex\b[^>]*?x="([^"]+)"[^>]*?y="([^"]+)"[^>]*?z="([^"]+)"')
_RE_TRI = re.compile(r'<triangle\b[^>]*?v1="(\d+)"[^>]*?v2="(\d+)"[^>]*?v3="(\d+)"')
_RE_COMP = re.compile(r'<component\b([^>]*)/?>')
_RE_ITEM = re.compile(r'<item\b([^>]*)/?>')


def _attrs(s):
    return dict(_RE_ATTR.findall(s))


class Model3MF:
    def __init__(self, zf: zipfile.ZipFile):
        self.zf = zf
        self.files = {}  # path -> {object_id: (attrs, body)}

    def _file(self, path):
        path = path.lstrip("/")
        if path not in self.files:
            txt = self.zf.read(path).decode("utf-8", "replace")
            objs = {}
            for m in _RE_OBJ.finditer(txt):
                a = _attrs(m.group(1))
                objs[a.get("id")] = (a, m.group(2))
            self.files[path] = (objs, txt)
        return self.files[path]

    def triangles(self, path, oid, xf, out, depth=0):
        """Hängt Welt-Dreiecke an out an."""
        if depth > 10:
            return
        objs, _ = self._file(path)
        if oid not in objs:
            return
        a, body = objs[oid]
        if a.get("type") in ("support", "other"):
            return
        if "<mesh" in body:
            verts = [apply(xf, float(x), float(y), float(z)) for x, y, z in _RE_VERT.findall(body)]
            for i, j, k in _RE_TRI.findall(body):
                out.append((verts[int(i)], verts[int(j)], verts[int(k)]))
        for cm in _RE_COMP.finditer(body):
            ca = _attrs(cm.group(1))
            cpath = ca.get("p:path") or path
            self.triangles(cpath, ca.get("objectid"), compose(parse_transform(ca.get("transform")), xf), out, depth + 1)


def load_stl(path: Path):
    data = path.read_bytes()
    tris = []
    if len(data) >= 84:
        n = struct.unpack("<I", data[80:84])[0]
        if 84 + n * 50 == len(data):
            for i in range(n):
                off = 84 + i * 50 + 12
                v = struct.unpack("<9f", data[off:off + 36])
                tris.append(((v[0], v[1], v[2]), (v[3], v[4], v[5]), (v[6], v[7], v[8])))
            return tris
    txt = data.decode("utf-8", "replace")
    vs = [tuple(float(c) for c in m.groups()) for m in
          re.finditer(r'vertex\s+(\S+)\s+(\S+)\s+(\S+)', txt)]
    return [(vs[i], vs[i + 1], vs[i + 2]) for i in range(0, len(vs) - 2, 3)]


# ---------------------------------------------------------------------------------------------
# Geometrie-Analyse
# ---------------------------------------------------------------------------------------------

def _slice(tris_z, z, want_segments=False):
    """Schnitt in Höhe z. tris_z: Liste (zmin, zmax, a, b, c, nx, ny)."""
    segs = {}
    seglist = []
    area2 = 0.0
    perim = 0.0
    cx = cy = 0.0
    for zmin, zmax, a, b, c, nx, ny in tris_z:
        if zmin >= z or zmax <= z:
            continue
        pts = []
        for p, q, kp, kq in ((a, b, 0, 1), (b, c, 1, 2), (c, a, 2, 0)):
            if (p[2] - z) * (q[2] - z) < 0:
                t = (z - p[2]) / (q[2] - p[2])
                pt = (p[0] + t * (q[0] - p[0]), p[1] + t * (q[1] - p[1]))
                ra = (round(p[0], 4), round(p[1], 4), round(p[2], 4))
                rb = (round(q[0], 4), round(q[1], 4), round(q[2], 4))
                key = (ra, rb) if ra < rb else (rb, ra)
                pts.append((pt, key))
        if len(pts) != 2:
            continue
        (p, kp), (q, kq) = pts
        if (q[0] - p[0]) * (-ny) + (q[1] - p[1]) * nx < 0:
            p, q, kp, kq = q, p, kq, kp
        cr = p[0] * q[1] - q[0] * p[1]
        area2 += cr
        cx += (p[0] + q[0]) * cr
        cy += (p[1] + q[1]) * cr
        perim += math.hypot(q[0] - p[0], q[1] - p[1])
        segs[kp] = (kq, cr, p)
        if want_segments:
            seglist.append((p, q))
    # Konturen verketten
    loops = []
    seen = set()
    for start in list(segs):
        if start in seen:
            continue
        k = start
        la = 0.0
        xs, ys = [], []
        closed = False
        while k in segs and k not in seen:
            seen.add(k)
            nk, cr, p = segs[k]
            la += cr
            xs.append(p[0]); ys.append(p[1])
            k = nk
            if k == start:
                closed = True
                break
        if closed and xs:
            loops.append((la / 2.0, min(xs), max(xs), min(ys), max(ys)))
    area = area2 / 2.0
    cen = (cx / (3 * area2), cy / (3 * area2)) if abs(area2) > 1e-9 else None
    islands = [l for l in loops if l[0] > 0.01]
    holes = [l for l in loops if l[0] < -0.01]
    res = {"z": z, "area": area, "perimeter": perim, "centroid": cen,
           "islands": islands, "holes": len(holes)}
    if want_segments:
        res["segments"] = seglist
    return res


def _inside(pt, segs):
    x, y = pt
    c = False
    for (ax, ay), (bx, by) in segs:
        if (ay > y) != (by > y):
            if x < ax + (y - ay) * (bx - ax) / (by - ay):
                c = not c
    return c


def _dist(pt, segs):
    x, y = pt
    best = 1e18
    for (ax, ay), (bx, by) in segs:
        dx, dy = bx - ax, by - ay
        L = dx * dx + dy * dy
        t = 0.0 if L == 0 else max(0.0, min(1.0, ((x - ax) * dx + (y - ay) * dy) / L))
        d = (x - ax - t * dx) ** 2 + (y - ay - t * dy) ** 2
        if d < best:
            best = d
    return math.sqrt(best)


def unsupported_overhangs(tz, crit, max_span=5.0, max_faces=1500):
    """crit: Liste (area, z_lo, pts). Wie weit liegt jede flache Unterseite vom Material darunter weg?
    Brücken (beidseitig gestützt) haben kleine Abstaende, freie Auskragungen grosse."""
    crit = sorted(crit, key=lambda c: -c[0])[:max_faces]
    by_z = {}
    for c in crit:
        by_z.setdefault(round(c[1], 1), []).append(c)
    unsupported = 0.0
    bridged = 0.0
    worst = 0.0
    heights = []
    for zk in sorted(by_z)[:25]:
        below = _slice(tz, zk - 0.3, want_segments=True)["segments"]
        for area, zlo, pts in by_z[zk]:
            if not below:
                d = 1e9
            else:
                d = 0.0
                for pt in pts:
                    if _inside(pt, below):
                        continue
                    d = max(d, _dist(pt, below))
            if d > max_span:
                unsupported += area
                worst = max(worst, d)
                heights.append(zk)
            else:
                bridged += area
    return {"unsupported_mm2": round(unsupported, 0), "bridged_or_short_mm2": round(bridged, 0),
            "max_unsupported_reach_mm": round(min(worst, 999), 1), "heights": sorted(set(heights))}


def analyze_mesh(tris, n_slices=40, line_width=0.42):
    if not tris:
        return None
    zs = [v[2] for t in tris for v in t]
    xs = [v[0] for t in tris for v in t]
    ys = [v[1] for t in tris for v in t]
    zmin, zmax = min(zs), max(zs)
    h = zmax - zmin
    vol = 0.0
    surf = 0.0
    horiz = 0.0
    over = {"<15": 0.0, "15-30": 0.0, "30-45": 0.0, "45-60": 0.0}
    over_z = []
    crit_faces = []
    tz = []
    for a, b, c in tris:
        ux, uy, uz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
        vx, vy, vz = c[0] - a[0], c[1] - a[1], c[2] - a[2]
        nx, ny, nz = uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx
        ln = math.sqrt(nx * nx + ny * ny + nz * nz)
        vol += (a[0] * (b[1] * c[2] - b[2] * c[1]) - a[1] * (b[0] * c[2] - b[2] * c[0]) + a[2] * (b[0] * c[1] - b[1] * c[0])) / 6.0
        if ln < 1e-12:
            continue
        ar = ln / 2.0
        surf += ar
        nzn = nz / ln
        if abs(nzn) > 0.7:
            horiz += ar
        lo = min(a[2], b[2], c[2])
        hi = max(a[2], b[2], c[2])
        if nzn < -0.5 and lo > zmin + 0.15:   # nach unten zeigend, nicht auf dem Bett
            tilt = math.degrees(math.acos(min(1.0, -nzn)))  # 0 = waagerecht
            key = "<15" if tilt < 15 else "15-30" if tilt < 30 else "30-45" if tilt < 45 else "45-60"
            over[key] += ar
            if tilt < 30:
                over_z.append(round(lo, 1))
                cxy = ((a[0] + b[0] + c[0]) / 3, (a[1] + b[1] + c[1]) / 3)
                pts = [cxy, ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2), ((b[0] + c[0]) / 2, (b[1] + c[1]) / 2),
                       ((c[0] + a[0]) / 2, (c[1] + a[1]) / 2)]
                crit_faces.append((ar, lo, pts))
        tz.append((lo, hi, a, b, c, nx, ny))
    tz.sort(key=lambda t: t[0])

    heights = [zmin + 0.1] + [zmin + h * (i + 0.5) / n_slices for i in range(n_slices)]
    slices = [_slice(tz, z) for z in heights]
    first = slices[0]
    body = [s for s in slices[1:] if s["area"] > 0.01]
    if first["islands"]:
        fx0 = min(l[1] for l in first["islands"]); fx1 = max(l[2] for l in first["islands"])
        fy0 = min(l[3] for l in first["islands"]); fy1 = max(l[4] for l in first["islands"])
        foot_dims = (fx1 - fx0, fy1 - fy0)
    else:
        foot_dims = (0, 0)
    thick = [2 * s["area"] / s["perimeter"] for s in body if s["perimeter"] > 0]
    thick_sorted = sorted(thick)
    t_med = thick_sorted[len(thick_sorted) // 2] if thick else None
    t_cv = (stdev(thick) / mean(thick)) if len(thick) > 2 and mean(thick) > 0 else None

    # Schwerpunkt und Kippneigung
    com = None
    if body:
        wa = sum(s["area"] for s in body if s["centroid"])
        if wa > 0:
            com = (sum(s["centroid"][0] * s["area"] for s in body if s["centroid"]) / wa,
                   sum(s["centroid"][1] * s["area"] for s in body if s["centroid"]) / wa,
                   sum(s["z"] * s["area"] for s in body if s["centroid"]) / wa - zmin)
    tip = None
    if com and first["centroid"] and min(foot_dims) > 0:
        off = math.hypot(com[0] - first["centroid"][0], com[1] - first["centroid"][1])
        tip = {"com_height_mm": round(com[2], 1), "com_offset_from_base_mm": round(off, 1),
               "base_half_width_mm": round(min(foot_dims) / 2, 1)}

    min_dim = min(foot_dims) if min(foot_dims) > 0 else None
    sup = unsupported_overhangs(tz, crit_faces) if crit_faces else         {"unsupported_mm2": 0, "bridged_or_short_mm2": 0, "max_unsupported_reach_mm": 0, "heights": []}
    sup["heights"] = [round(z - zmin, 1) for z in sup["heights"]][:15]
    # Einzeln stehende Säulen/Röhren: bleiben die Inseln bis oben getrennt?
    island_slender = None
    upper = [s for s in body if s["z"] > zmin + h * 0.6]
    if first["islands"] and upper and min(len(s["islands"]) for s in upper) >= len(first["islands"]) > 1:
        dmin = min(min(l[2] - l[1], l[4] - l[3]) for l in first["islands"])
        if dmin > 0:
            island_slender = round(h / dmin, 2)
    return {
        "size_mm": [round(max(xs) - min(xs), 1), round(max(ys) - min(ys), 1), round(h, 1)],
        "volume_cm3": round(abs(vol) / 1000, 2),
        "surface_cm2": round(surf / 100, 1),
        "triangles": len(tris),
        "first_layer": {
            "contact_area_mm2": round(first["area"], 1),
            "islands": len(first["islands"]),
            "smallest_island_mm2": round(min((l[0] for l in first["islands"]), default=0), 1),
            "bbox_mm": [round(foot_dims[0], 1), round(foot_dims[1], 1)],
        },
        "slenderness": round(h / min_dim, 2) if min_dim else None,
        "separate_column_slenderness": island_slender,
        "max_area_vs_first_layer": round(max((s["area"] for s in body), default=0) / first["area"], 2) if first["area"] > 0 else None,
        "wall_thickness_mm": {
            "median": round(t_med, 2) if t_med else None,
            "min": round(thick_sorted[0], 2) if thick else None,
            "uniformity_cv": round(t_cv, 2) if t_cv is not None else None,
            "lines_at_0.42": round(t_med / line_width, 1) if t_med else None,
        },
        "per_layer": {
            "max_islands": max((len(s["islands"]) for s in body), default=0),
            "max_holes": max((s["holes"] for s in body), default=0),
            "min_area_mm2": round(min((s["area"] for s in body), default=0), 1),
            "max_perimeter_mm": round(max((s["perimeter"] for s in body), default=0), 0),
        },
        "overhang_area_mm2_by_tilt_deg": {k: round(v, 0) for k, v in over.items()},
        "overhang_heights_mm": sorted(set(round(z - zmin) for z in over_z))[:15],
        "support_check": sup,
        "tipping": tip,
        "_slices": slices,
        "_horiz_area": horiz,
        "_zmin": zmin,
    }


def mean(v):
    return sum(v) / len(v)


def stdev(v):
    m = mean(v)
    return math.sqrt(sum((x - m) ** 2 for x in v) / len(v))


# ---------------------------------------------------------------------------------------------
# 3MF-Projekt lesen
# ---------------------------------------------------------------------------------------------

def read_project(path: Path):
    zf = zipfile.ZipFile(path)
    names = zf.namelist()
    proj = {}
    if "Metadata/project_settings.config" in names:
        try:
            proj = json.loads(zf.read("Metadata/project_settings.config"))
        except Exception:
            proj = {}
    model_settings = zf.read("Metadata/model_settings.config").decode("utf-8", "replace") \
        if "Metadata/model_settings.config" in names else ""
    slice_info = zf.read("Metadata/slice_info.config").decode("utf-8", "replace") \
        if "Metadata/slice_info.config" in names else ""
    return zf, names, proj, model_settings, slice_info


def object_meta(model_settings: str):
    """object_id -> {name, settings (Objekt-Overrides)}; plate -> [object_ids]"""
    objs = {}
    for m in re.finditer(r'<object id="(\d+)">(.*?)</object>', model_settings, re.S):
        oid, body = m.group(1), m.group(2)
        head = body.split("<part", 1)[0]
        meta = dict(re.findall(r'<metadata key="([^"]+)" value="([^"]*)"', head))
        name = meta.pop("name", oid)
        meta.pop("extruder", None)
        parts = re.findall(r'<part id="\d+" subtype="([^"]+)"', body)
        objs[oid] = {"name": name, "object_overrides": meta,
                     "modifier_parts": sum(1 for p in parts if p != "normal_part")}
    plates = []
    for m in re.finditer(r'<plate>(.*?)</plate>', model_settings, re.S):
        body = m.group(1)
        pid = re.search(r'<metadata key="plater_id" value="(\d+)"', body)
        pname = re.search(r'<metadata key="plater_name" value="([^"]*)"', body)
        oids = re.findall(r'<metadata key="object_id" value="(\d+)"', body)
        plates.append({"plate": int(pid.group(1)) if pid else len(plates) + 1, "object_ids": oids,
                       "name": pname.group(1) if pname else ""})
    return objs, plates


def slice_warnings(slice_info: str):
    out = []
    for m in re.finditer(r'<plate>(.*?)</plate>', slice_info, re.S):
        b = m.group(1)
        idx = re.search(r'key="index" value="(\d+)"', b)
        pred = re.search(r'key="prediction" value="(\d+)"', b)
        wt = re.search(r'key="weight" value="([\d.]+)"', b)
        warns = re.findall(r'<warning msg="([^"]+)"', b)
        out.append({"plate": int(idx.group(1)) if idx else None,
                    "print_time_min": round(int(pred.group(1)) / 60) if pred else None,
                    "weight_g": float(wt.group(1)) if wt else None,
                    "slicer_warnings": warns})
    return out


# ---------------------------------------------------------------------------------------------
# G-Code
# ---------------------------------------------------------------------------------------------

def analyze_gcode(text: str):
    layers = 0
    retracts = 0
    zhops = 0
    travel = 0.0
    extrude_len = 0.0
    x = y = z = 0.0
    rel_e = True
    last_z = 0.0
    header = {}
    retract_per_layer = []
    cur_retr = 0
    for line in text.splitlines():
        if line.startswith(";"):
            if "CHANGE_LAYER" in line or line.startswith(";LAYER_CHANGE"):
                layers += 1
                retract_per_layer.append(cur_retr)
                cur_retr = 0
            m = re.match(r";\s*(total estimated time|estimated printing time \(normal mode\)|model printing time|total layer number|total filament weight \[g\]|max_z_height)\s*[:=]\s*(.+)", line)
            if m:
                header[m.group(1)] = m.group(2).strip()
            continue
        s = line.split(";", 1)[0].strip()
        if not s:
            continue
        if s.startswith("M83"):
            rel_e = True
        elif s.startswith("M82"):
            rel_e = False
        if not (s.startswith("G0") or s.startswith("G1")):
            continue
        p = dict((t[0], t[1:]) for t in s.split()[1:] if t and t[0] in "XYZEF")
        try:
            nx = float(p["X"]) if "X" in p else x
            ny = float(p["Y"]) if "Y" in p else y
            nz = float(p["Z"]) if "Z" in p else z
            e = float(p["E"]) if "E" in p else None
        except ValueError:
            continue
        d = math.hypot(nx - x, ny - y)
        if e is not None and rel_e and e < 0 and d == 0:
            retracts += 1
            cur_retr += 1
        elif e is not None and e > 0:
            extrude_len += d
        elif d > 0:
            travel += d
        if nz > z + 0.05 and d == 0 and e is None:
            zhops += 1
        x, y, z = nx, ny, nz
    rpl = retract_per_layer[1:] or [0]
    return {
        "header": header,
        "layers": layers,
        "retractions": retracts,
        "retractions_per_layer_avg": round(mean(rpl), 1),
        "retractions_per_layer_max": max(rpl),
        "z_hops": zhops,
        "travel_m": round(travel / 1000, 1),
        "extrusion_path_m": round(extrude_len / 1000, 1),
        "travel_ratio": round(travel / extrude_len, 2) if extrude_len else None,
    }


# ---------------------------------------------------------------------------------------------
# Regeln -> Empfehlungen
# ---------------------------------------------------------------------------------------------

def _num(v, default=None):
    if isinstance(v, list):
        v = next((x for x in v if x not in ("nil", "")), None)
    try:
        return float(str(v).rstrip("%"))
    except (TypeError, ValueError):
        return default


def recommend(objects: list, cfg: dict, plate_layers: list | None = None):
    """objects: Analyse-Ergebnisse (pro Objekt), cfg: aktuelle Einstellungen (flach)."""
    rec = {}
    notes = []

    def put(key, value, reason, why="safety", cap=False, floor=False):
        cur = cfg.get(key)
        curv = cur[0] if isinstance(cur, list) and cur else cur
        if str(curv) == str(value):
            return
        if cap and _num(curv) is not None and _num(curv) <= float(value):
            return  # schon vorsichtiger eingestellt
        if floor and _num(curv) is not None and _num(curv) >= float(value):
            return
        if key in rec and why == "efficiency":
            return
        rec[key] = {"value": value, "current": curv, "reason": reason, "goal": why}

    lw = _num(cfg.get("line_width"), 0.42) or 0.42
    mat = str((cfg.get("filament_type") or ["PLA"])[0] if isinstance(cfg.get("filament_type"), list) else cfg.get("filament_type") or "PLA").upper()
    warpy = any(m in mat for m in ("ABS", "ASA", "PA", "PC", "PETG"))

    if not objects:
        return {"settings": rec, "notes": ["Keine Geometrie gefunden."]}

    slender = max(max(o["slenderness"] or 0, o.get("separate_column_slenderness") or 0) for o in objects)
    min_contact = min(o["first_layer"]["contact_area_mm2"] for o in objects)
    min_island = min((o["first_layer"]["smallest_island_mm2"] for o in objects if o["first_layer"]["islands"]), default=0)
    tallest = max(o["size_mm"][2] for o in objects)
    big_foot = max(o["first_layer"]["bbox_mm"][0] * o["first_layer"]["bbox_mm"][1] for o in objects)
    tip_risk = any(o["tipping"] and o["tipping"]["com_offset_from_base_mm"] > 0.7 * o["tipping"]["base_half_width_mm"]
                   for o in objects)

    # 1. Haftung / Umkippen -> Hauptursache für Spaghetti
    if slender > 2.5 or (min_island < 30 and tallest > 15) or tip_risk:
        bw = int(min(15, max(5, round(3 + 2 * slender))))
        put("brim_type", "outer_only", f"Schlank (Höhe/Basis = {slender:.1f}) bzw. kleine Kontaktfläche ({min_island:.0f} mm2) -> Brim gegen Ablösen/Umkippen.")
        put("brim_width", bw, "Brimbreite mit Schlankheit skaliert.", floor=True)
        put("brim_object_gap", 0, "Brim direkt am Teil, damit es wirklich hält.")
    if slender > 3.5 or tip_risk:
        put("outer_wall_acceleration", 1000, "Hohe, schmale Teile wackeln bei harten Richtungswechseln -> Risse/Ablösen.", cap=True)
        put("default_acceleration", 3000, "Weniger Ruck auf schlanke Teile.", cap=True)
        put("travel_acceleration", 3000, "Leerfahrten bewegen das Bett mit; sanfter für hohe Teile.", cap=True)
    if slender > 2.5 or any(o["per_layer"]["max_islands"] > 3 for o in objects):
        put("z_hop_types", "Spiral Lift", "Düse hebt bei Leerfahrten an -> streift keine hochgebogenen Kanten/Teile.")
        put("z_hop", 0.4, "Z-Hop 0.4 mm schuetzt vor Kollisionen.", floor=True)
    if warpy and big_foot > 100 * 100:
        put("brim_type", "outer_only", f"{mat} mit grosser Grundfläche -> Warping-Gefahr an den Ecken.")
        put("brim_width", max(5, int(rec.get("brim_width", {}).get("value", 5))), "Brim gegen Ecken-Warping.")

    # 2. Dünne Wände / Waben
    thin = [o for o in objects if o["wall_thickness_mm"]["median"] and o["wall_thickness_mm"]["median"] < 4 * lw]
    if thin:
        t = min(o["wall_thickness_mm"]["median"] for o in thin)
        uniform = all((o["wall_thickness_mm"]["uniformity_cv"] or 1) < 0.25 for o in thin)
        lines = max(1, round(t / lw))
        put("wall_generator", "arachne", f"Dünne Wände (~{t:.2f} mm): Arachne füllt sie mit variabler Linienbreite statt Lücken/Gap-Fill.")
        put("wall_loops", max(1, math.ceil(lines / 2)), f"{lines} Linien füllen {t:.2f} mm komplett mit Wand -> kein Infill/Zickzack, schneller und stabiler.")
        if t < 1.5 * lw:
            put("detect_thin_wall", 1, "Sehr dünne Stellen sonst nicht gedruckt.")
        if uniform and lines >= 1:
            opt = t / lines
            if 0.36 <= opt <= 0.55 and abs(opt - lw) > 0.02:
                put("outer_wall_line_width", round(opt, 2), f"Gleichmäßige Wabenwand: {lines} x {opt:.2f} mm = genau {t:.2f} mm.", "efficiency")
                put("inner_wall_line_width", round(opt, 2), "Wie außen, damit die Wand ohne Restspalt aufgeht.", "efficiency")
        put("sparse_infill_pattern", "gyroid", "Gyroid kreuzt sich nicht in einer Schicht -> Düse fährt nicht über hochstehendes Infill.")
    # Mitteldicke, gleichmaessige Wabenwaende: komplett aus Wandlinien statt schmalem Infill-Spalt
    mid_walls = [o for o in objects if o["wall_thickness_mm"]["median"]
                 and 4 * lw <= o["wall_thickness_mm"]["median"] < 8.5 * lw
                 and (o["wall_thickness_mm"]["uniformity_cv"] or 1) < 0.25 and o["per_layer"]["max_holes"] > 10]
    if mid_walls and not thin:
        t = min(o["wall_thickness_mm"]["median"] for o in mid_walls)
        lines = max(2, round(t / lw))
        loops = math.ceil(lines / 2)
        cur_loops = _num(cfg.get("wall_loops"), 2) or 2
        gap = t - 2 * cur_loops * lw
        if loops > cur_loops and gap > 0.2:
            put("wall_loops", loops, f"Wabenwand ~{t:.1f} mm: mit {cur_loops:.0f} Wänden bleibt ein {gap:.1f}-mm-Spalt für Infill-Zickzack "
                                     f"(langsam, viele Mini-Bewegungen). {loops} Wände füllen die Wand massiv - schneller und stabiler.")
            put("wall_generator", "arachne", "Arachne gleicht die Linienbreite an, damit die Wand ohne Restspalt aufgeht.")
    many_holes = max(o["per_layer"]["max_holes"] for o in objects)
    if many_holes > 10:
        put("reduce_crossing_wall", 1, f"{many_holes} Löcher/Zellen pro Schicht: Leerfahrten entlang der Wände statt quer -> weniger Fäden und Anstoßen.")
        notes.append("Viele Zellen = viele Leerfahrten. Retraction/Z-Hop prüfen; leicht niedrigere Düsentemperatur (-5 C) reduziert Fadenziehen.")
        put("seam_position", "aligned", "Naht an einer Stelle statt verteilt -> weniger Startpunkte/Blobs.", "efficiency")

    # 3. Überhänge / Support (Brücken und kurze Auskragungen brauchen keinen)
    unsup = sum(o["support_check"]["unsupported_mm2"] for o in objects)
    bridged = sum(o["support_check"]["bridged_or_short_mm2"] for o in objects)
    reach = max(o["support_check"]["max_unsupported_reach_mm"] for o in objects)
    mid = sum(o["overhang_area_mm2_by_tilt_deg"]["30-45"] for o in objects)
    sup = str(cfg.get("enable_support", "0"))
    if unsup > 25:
        put("enable_support", 1, f"{unsup:.0f} mm2 flache Unterseite ragt bis {reach:.0f} mm frei über -> hängt durch/reisst ab, Spaghetti-Auslöser.")
        put("support_type", "tree(auto)", "Tree-Support: weniger Material und Zeit, leichter zu entfernen.", "efficiency")
    elif sup == "1":
        put("enable_support", 0, f"Keine frei auskragenden Flächen erkannt ({bridged:.0f} mm2 sind Brücken/kurz) -> Support kostet nur Zeit.", "efficiency")
    if bridged > 100:
        notes.append(f"{bridged:.0f} mm2 Brücken/kurze Auskragungen: druckt Bambu ohne Support; volle Kühlung hilft.")
    if mid > 200 or unsup > 25 or bridged > 100:
        put("overhang_fan_speed", 100, "Volle Kühlung an Überhängen/Brücken hält Kanten flach (sonst rollen sie hoch und die Düse stößt an).")

    # 4. Schichtzeit / Kühlung (der Slicer bremst selbst bis slow_down_layer_time)
    if plate_layers:
        tmin = min(plate_layers)
        cur_min = _num(cfg.get("slow_down_layer_time"), 8) or 8
        if tmin < 8 and cur_min < 6:
            put("slow_down_layer_time", 8, f"Kleinste Schicht ~{tmin:.0f}s, Mindestschichtzeit nur {cur_min:.0f}s -> oben zu warm, verformt sich.", floor=True)
        if tmin < cur_min:
            notes.append(f"Kleine Schichten (~{tmin:.0f}s) werden auf {cur_min:.0f}s gebremst. Effizienter: mehrere Teile/Kopien "
                         "gleichzeitig auf die Platte - dann kühlt jede Schicht ohne Bremsen.")

    # 5. Effizienz bei kompakten Teilen
    solid = [o for o in objects if o["wall_thickness_mm"]["median"] and o["wall_thickness_mm"]["median"] >= 4 * lw]
    if solid:
        dens = _num(cfg.get("sparse_infill_density"), 15)
        if dens and dens > 15:
            put("sparse_infill_density", "15%", "Für nicht tragende Teile reichen 15 % - spart Zeit und Material.", "efficiency")
        lh = _num(cfg.get("layer_height"), 0.2)
        if tallest > 40 and unsup < 20 and lh and lh < 0.24:
            notes.append("Hohes Teil ohne feine Überhänge: 0.24 mm Schichthöhe (Prozess '0.24mm Standard') spart ca. 15-20 % Zeit.")

    return {"settings": rec, "notes": notes}


# ---------------------------------------------------------------------------------------------
# Haupteinstieg
# ---------------------------------------------------------------------------------------------

def _layer_times(analyses, cfg, n=40):
    """Grobe Schichtzeit pro Platte aus Umfang und Fläche."""
    if not analyses:
        return None
    wall_speed = _num(cfg.get("inner_wall_speed"), 200) or 200
    loops = _num(cfg.get("wall_loops"), 2) or 2
    lw = _num(cfg.get("line_width"), 0.42) or 0.42
    dens = (_num(cfg.get("sparse_infill_density"), 15) or 15) / 100
    infill_speed = _num(cfg.get("sparse_infill_speed"), 250) or 250
    zmax = max(a["_zmin"] + a["size_mm"][2] for a in analyses)
    zmin = min(a["_zmin"] for a in analyses)
    times = []
    for i in range(n):
        z = zmin + (zmax - zmin) * (i + 0.5) / n
        t = 0.0
        for a in analyses:
            sl = min(a["_slices"][1:], key=lambda s: abs(s["z"] - z))
            if abs(sl["z"] - z) > (zmax - zmin) / n or sl["area"] <= 0:
                continue
            wall_area = min(sl["area"], sl["perimeter"] * lw * loops)
            fill = max(0.0, sl["area"] - wall_area)
            t += sl["perimeter"] * loops / wall_speed + fill * dens / lw / infill_speed + 1.5 * len(sl["islands"])
        if t > 0:
            times.append(t)
    return times


STRENGTH_KEYS = ("wall_loops", "top_shell_layers", "bottom_shell_layers", "sparse_infill_density", "sparse_infill_pattern")


def plate_material(analyses, cfg, rec, strength, slicer_g=None):
    """Material und Kosten der Platte: aktuell vs. mit allen Empfehlungen + Stabilität."""
    lw = _num(cfg.get("line_width"), 0.42) or 0.42
    lh = _num(cfg.get("layer_height"), 0.2) or 0.2
    rho = _num(cfg.get("filament_density"), 1.24) or 1.24
    price = _num(cfg.get("filament_cost"), None)
    keys = ("wall_loops", "top_shell_layers", "bottom_shell_layers", "sparse_infill_density")
    defaults = {"wall_loops": 2, "top_shell_layers": 5, "bottom_shell_layers": 3, "sparse_infill_density": 15}
    recv = {k: v["value"] for k, v in ((rec or {}).get("settings") or {}).items()}
    by_obj = {}
    for so in ((strength or {}).get("objects") or []):
        by_obj[str(so.get("object_id") or so.get("object"))] = so.get("settings") or {}
    cur_g = new_g = 0.0
    for a in analyses:
        ov = a.get("object_overrides") or {}
        cur = {k: _num(ov.get(k, cfg.get(k)), defaults[k]) for k in keys}
        new = dict(cur)
        for k in keys:
            if k in recv:
                new[k] = _num(recv[k], new[k])
        for k, v in by_obj.get(str(a.get("object_id") or a.get("name")), {}).items():
            if k in keys:
                new[k] = _num(v, new[k])
        cur_g += bambu_strength.material_g(a, cur["wall_loops"], cur["top_shell_layers"], cur["bottom_shell_layers"],
                                           cur["sparse_infill_density"], lw, lh, rho)
        new_g += bambu_strength.material_g(a, new["wall_loops"], new["top_shell_layers"], new["bottom_shell_layers"],
                                           new["sparse_infill_density"], lw, lh, rho)
    factor = None
    if slicer_g and cur_g > 0:
        factor = slicer_g / cur_g          # Schätzung am echten Slicer-Gewicht ausrichten
        cur_g, new_g = slicer_g, new_g * factor
    out = {"current_g": round(cur_g, 1), "proposed_g": round(new_g, 1), "delta_g": round(new_g - cur_g, 1),
           "from_slicer": bool(factor), "price_per_kg": price}
    if price:
        out.update(current_eur=round(cur_g / 1000 * price, 2), proposed_eur=round(new_g / 1000 * price, 2),
                   delta_eur=round((new_g - cur_g) / 1000 * price, 2))
    return out


def _merge_strength(rec, strength, n_objects):
    """Stabilität hat Vorrang vor allgemeinen Effizienz-Regeln."""
    if not strength:
        return
    if len(strength["objects"]) == n_objects:
        for k in STRENGTH_KEYS:
            rec["settings"].pop(k, None)
    rec["notes"].append("Markierte Objekte bekommen eigene Stabilitäts-Werte - beim Speichern nur für diese Objekte.")


def analyze_file(path: str, plate: int | None = None, cfg_override: dict | None = None,
                 strength: str | None = None, load: str | None = None, object_strength: dict | None = None):
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(path)
    suffix = p.name.lower()
    result = {"file": str(p)}
    if suffix.endswith(".gcode"):
        result["gcode"] = analyze_gcode(p.read_text(encoding="utf-8", errors="replace"))
        return result
    if suffix.endswith(".stl"):
        a = analyze_mesh(load_stl(p))
        cfg = cfg_override or {}
        lt = _layer_times([a], cfg)
        result["objects"] = [{"name": p.stem, **_public(a)}]
        result["est_layer_time_s"] = _lt_summary(lt)
        result["recommendations"] = recommend([a], cfg, lt)
        st = bambu_strength.strength_for_objects([{"name": p.stem, **a}], cfg, strength, load, object_strength,
                                                 None, p.name, _num(cfg.get("line_width"), 0.42) or 0.42)
        if st:
            for k in STRENGTH_KEYS:
                result["recommendations"]["settings"].pop(k, None)
            for k, v in st["objects"][0]["settings"].items():
                result["recommendations"]["settings"][k] = {"value": v, "current": cfg.get(k),
                                                            "reason": st["objects"][0]["reasons"].get(k, "Stabilität"),
                                                            "goal": "strength"}
            st.pop("apply_with")
            result["strength"] = st
        result["material"] = plate_material([{"name": p.stem, **a}], cfg, result["recommendations"], st)
        return result
    if not suffix.endswith(".3mf"):
        raise ValueError("Unterstützt: .3mf, .stl, .gcode")

    zf, names, proj, ms, si = read_project(p)
    cfg = dict(proj)
    if cfg_override:
        cfg.update(cfg_override)
    meta, plates = object_meta(ms)
    model = Model3MF(zf)
    _, main_txt = model._file("3D/3dmodel.model")
    items = []
    for im in _RE_ITEM.finditer(main_txt.split("<build", 1)[-1]):
        a = _attrs(im.group(1))
        if a.get("printable", "1") == "0":
            continue
        items.append((a.get("objectid"), parse_transform(a.get("transform"))))
    if not plates:
        plates = [{"plate": 1, "object_ids": [i[0] for i in items]}]

    result["settings_in_file"] = {k: proj.get(k) for k in (
        "printer_settings_id", "print_settings_id", "filament_settings_id", "filament_type", "filament_colour", "filament_ids", "layer_height",
        "wall_loops", "wall_generator", "sparse_infill_density", "sparse_infill_pattern", "enable_support",
        "support_type", "brim_type", "brim_width", "line_width", "z_hop", "z_hop_types",
        "default_acceleration", "outer_wall_acceleration", "reduce_crossing_wall", "slow_down_layer_time",
        "different_settings_to_system") if k in proj}
    result["slice_info"] = slice_warnings(si)

    gfiles = [n for n in names if re.match(r"Metadata/plate_\d+\.gcode$", n)]
    plates_out = []
    for pl in plates:
        if plate and pl["plate"] != plate:
            continue
        analyses = []
        objs_out = []
        for oid, xf in items:
            if oid not in pl["object_ids"]:
                continue
            tris = []
            model.triangles("3D/3dmodel.model", oid, xf, tris)
            a = analyze_mesh(tris, line_width=_num(cfg.get("line_width"), 0.42) or 0.42)
            if not a:
                continue
            analyses.append(a)
            m = meta.get(oid, {})
            a["name"] = m.get("name", oid)
            a["object_id"] = oid
            a["object_overrides"] = m.get("object_overrides") or {}
            objs_out.append({"object_id": oid, "name": m.get("name", oid),
                             "object_overrides": m.get("object_overrides") or {},
                             "modifier_parts": m.get("modifier_parts", 0), **_public(a)})
        if not objs_out:
            continue
        lt = _layer_times(analyses, cfg)
        entry = {"plate": pl["plate"], "plate_name": pl.get("name", ""), "objects": objs_out,
                 "est_layer_time_s": _lt_summary(lt), "recommendations": recommend(analyses, cfg, lt)}
        st = bambu_strength.strength_for_objects(analyses, cfg, strength, load, object_strength, pl.get("name"),
                                                 p.name, _num(cfg.get("line_width"), 0.42) or 0.42)
        if st:
            entry["strength"] = st
            _merge_strength(entry["recommendations"], st, len(analyses))
        si_w = next((x.get("weight_g") for x in result.get("slice_info", []) if x.get("plate") == pl["plate"]), None)
        entry["material"] = plate_material(analyses, cfg, entry["recommendations"], st, si_w)
        g = f"Metadata/plate_{pl['plate']}.gcode"
        if g in gfiles:
            entry["gcode"] = analyze_gcode(zf.read(g).decode("utf-8", "replace"))
        plates_out.append(entry)
    result["plates"] = plates_out
    if len(plates_out) > 6 and not plate:
        for e in plates_out[6:]:
            e["objects"] = [{"name": o["name"], "size_mm": o["size_mm"]} for o in e["objects"]]
        result["hint"] = "Viele Platten - Details nur für die ersten 6. Mit plate=N gezielt prüfen."
    return result


def _public(a):
    return {k: v for k, v in a.items() if not k.startswith("_")}


def _lt_summary(lt):
    if not lt:
        return None
    s = sorted(lt)
    return {"min": round(s[0], 1), "median": round(s[len(s) // 2], 1), "max": round(s[-1], 1),
            "note": "grobe Schätzung aus Geometrie"}


# ---------------------------------------------------------------------------------------------
# Meshes einer Platte, Ausrichtung, Platte füllen
# ---------------------------------------------------------------------------------------------

def plate_meshes(path: str, plate: int | None = None):
    """[(object_id, name, tris)] der Platte (bzw. das STL) + Projekt-Einstellungen + Plattenliste."""
    p = Path(path)
    if p.name.lower().endswith(".stl"):
        return [("1", p.stem, load_stl(p))], {}, [{"plate": 1, "object_ids": ["1"]}]
    zf, names, proj, ms, _ = read_project(p)
    meta, plates = object_meta(ms)
    model = Model3MF(zf)
    _, main_txt = model._file("3D/3dmodel.model")
    items = []
    for im in _RE_ITEM.finditer(main_txt.split("<build", 1)[-1]):
        a = _attrs(im.group(1))
        if a.get("printable", "1") != "0":
            items.append((a.get("objectid"), parse_transform(a.get("transform"))))
    if not plates:
        plates = [{"plate": 1, "object_ids": [i[0] for i in items]}]
    pl = next((x for x in plates if x["plate"] == plate), plates[0]) if plate else plates[0]
    out = []
    for oid, xf in items:
        if oid in pl["object_ids"]:
            tris = []
            model.triangles("3D/3dmodel.model", oid, xf, tris)
            if tris:
                out.append((oid, meta.get(oid, {}).get("name", oid), tris))
    return out, proj, plates


def _rot(rx_deg, ry_deg):
    """Erst um X, dann um Y drehen (Grad)."""
    ax, ay = math.radians(rx_deg), math.radians(ry_deg)
    cx, sx, cy, sy = math.cos(ax), math.sin(ax), math.cos(ay), math.sin(ay)

    def f(p):
        x, y, z = p
        y, z = y * cx - z * sx, y * sx + z * cx
        x, z = x * cy + z * sy, -x * sy + z * cy
        return (x, y, z)
    return f


def rotate_tris(tris, rx, ry):
    f = _rot(rx, ry)
    return [(f(a), f(b), f(c)) for a, b, c in tris]


def _normal_area(a, b, c):
    ux, uy, uz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
    vx, vy, vz = c[0] - a[0], c[1] - a[1], c[2] - a[2]
    n = (uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx)
    ln = math.sqrt(n[0] ** 2 + n[1] ** 2 + n[2] ** 2)
    if ln == 0:
        return (0, 0, 0), 0
    return (n[0] / ln, n[1] / ln, n[2] / ln), ln / 2


def orientation_metrics(tris, support_angle=30.0):
    xs = [v[0] for t in tris for v in t]
    ys = [v[1] for t in tris for v in t]
    zs = [v[2] for t in tris for v in t]
    zmin, zmax = min(zs), max(zs)
    cos_sup = math.cos(math.radians(support_angle))
    cos45 = math.cos(math.radians(45))
    sup = crit = bed = total = 0.0
    bx, by = [], []
    for a, b, c in tris:
        n, ar = _normal_area(a, b, c)
        total += ar
        low = min(a[2], b[2], c[2])
        if n[2] < -0.98 and max(a[2], b[2], c[2]) <= zmin + 0.25:
            bed += ar
            bx += [a[0], b[0], c[0]]
            by += [a[1], b[1], c[1]]
            continue
        if low <= zmin + 0.25:
            continue
        if -n[2] > cos_sup:
            sup += ar * -n[2]
        elif -n[2] > cos45:
            crit += ar * -n[2]
    h = zmax - zmin
    dims = sorted([max(xs) - min(xs), max(ys) - min(ys), h])
    foot = min(max(bx) - min(bx), max(by) - min(by)) if bx else 0
    return {"height_mm": round(h, 1), "support_area_mm2": round(sup), "steep_area_mm2": round(crit),
            "bed_contact_mm2": round(bed), "footprint_min_mm": round(foot, 1),
            "slenderness": round(h / foot, 2) if foot > 0.5 else None,
            "size_mm": [round(max(xs) - min(xs), 1), round(max(ys) - min(ys), 1), round(h, 1)],
            "_dims": dims, "_area": total}


def _orient_label(rx, ry):
    if rx == 0 and ry == 0:
        return "wie in der Datei"
    parts = []
    if rx:
        parts.append(f"um X {rx:+.0f}°")
    if ry:
        parts.append(f"um Y {ry:+.0f}°")
    return "gedreht " + ", ".join(parts)


def orientation_options(tris, cfg=None, load=None, max_flat=3):
    """Bewertet mögliche Lagen. Niedrigerer score = besser. Ergebnis nach score sortiert."""
    cfg = cfg or {}
    sa = _num(cfg.get("support_threshold_angle"), 30) or 30
    cands = [(0, 0), (90, 0), (-90, 0), (180, 0), (0, 90), (0, -90)]
    # große ebene Flächen als Auflage
    buckets = {}
    for a, b, c in tris:
        n, ar = _normal_area(a, b, c)
        if ar <= 0:
            continue
        key = (round(n[0], 2), round(n[1], 2), round(n[2], 2))
        buckets[key] = buckets.get(key, 0) + ar
    for (nx, ny, nz), ar in sorted(buckets.items(), key=lambda kv: -kv[1])[:12]:
        if max(abs(nx), abs(ny), abs(nz)) > 0.985:
            continue  # achsparallel - schon dabei
        rx = math.degrees(math.atan2(ny, nz))
        z1 = math.sqrt(ny * ny + nz * nz)
        ry = math.degrees(math.pi - math.atan2(nx, z1))
        ry = (ry + 180) % 360 - 180
        cands.append((round(rx, 1), round(ry, 1)))
        if len(cands) >= 6 + max_flat:
            break
    out = []
    for rx, ry in cands:
        m = orientation_metrics(rotate_tris(tris, rx, ry) if (rx or ry) else tris, sa)
        dims, area = m.pop("_dims"), m.pop("_area")
        mean_xy = max(1.0, (dims[0] + dims[1]) / 2)
        score = m["support_area_mm2"] * 1.0 + m["steep_area_mm2"] * 0.25 + m["height_mm"] * mean_xy * 0.15
        notes = []
        if m["bed_contact_mm2"] < 30:
            score += 300
            notes.append("kaum Auflage")
        sl = m["slenderness"]
        if sl and sl > 3:
            score += (sl - 3) * area * 0.05
            notes.append("kippgefährdet")
        longest_is_z = dims[2] > 1.4 * dims[1] and m["height_mm"] >= dims[2] - 0.1
        if load in ("zug", "biegung", "allround", None) and longest_is_z and dims[2] > 30:
            score += area * (0.35 if load in ("zug", "biegung") else 0.12)
            notes.append("Schichten quer zur Länge - bricht leichter")
        if m["support_area_mm2"] > 0:
            notes.append(f"{m['support_area_mm2']} mm² brauchen Stützen")
        m.update(rx=rx, ry=ry, label=_orient_label(rx, ry), score=round(score), notes=notes)
        out.append(m)
    # Dubletten (gleiche Kennzahlen) entfernen
    seen, uniq = set(), []
    for m in sorted(out, key=lambda x: (x["score"], abs(x["rx"]) + abs(x["ry"]))):
        k = (m["height_mm"], m["support_area_mm2"], m["bed_contact_mm2"])
        if k in seen:
            continue
        seen.add(k)
        uniq.append(m)
    return uniq


def printable_area(cfg: dict):
    """(Breite, Tiefe) der Druckfläche aus printable_area ['0x0','256x0',...]."""
    pa = cfg.get("printable_area") or []
    try:
        pts = [tuple(float(v) for v in s.split("x")) for s in pa]
        return (max(p[0] for p in pts) - min(p[0] for p in pts), max(p[1] for p in pts) - min(p[1] for p in pts))
    except Exception:
        return None


def fill_estimate(tris_list, bed, gap=6.0, brim=0.0):
    """Wie viele Kopien der Platte (als Block) passen grob in ein Raster?"""
    xs = [v[0] for tris in tris_list for t in tris for v in t]
    ys = [v[1] for tris in tris_list for t in tris for v in t]
    w, d = max(xs) - min(xs) + 2 * brim, max(ys) - min(ys) + 2 * brim
    best = 1
    for (a, b) in ((w, d), (d, w)):
        nx = int((bed[0] - 10 + gap) // (a + gap))
        ny = int((bed[1] - 10 + gap) // (b + gap))
        best = max(best, nx * ny)
    return {"footprint_mm": [round(w, 1), round(d, 1)], "grid_max": best}
