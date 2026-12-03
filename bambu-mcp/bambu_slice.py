"""Echt-Slicen über die Kommandozeile von Bambu Studio (ohne Oberfläche).

Liefert exakte Druckzeit und Gramm pro Platte. Kann außerdem drehen, klonen, anordnen
und das Ergebnis als 3MF-Projekt speichern. Arbeitet immer in einem Temp-Ordner,
die Originaldatei wird nie verändert.
"""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import struct
import subprocess
import tempfile
import time
from pathlib import Path

CREATE_NO_WINDOW = 0x08000000

ERRORS = {
    -2: "Ungültige Parameter für Bambu Studio.",
    -5: "Ein Profil konnte nicht gelesen werden.",
    -17: "Drucker und Prozess-Profil passen nicht zusammen.",
    -50: "Die Objekte passen nicht auf die Platte.",
}


ACTIVE: set = set()   # laufende Bambu-Studio-Hintergrundprozesse
_STOP = False


def _kill(p):
    try:
        if p.poll() is None:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True,
                           creationflags=CREATE_NO_WINDOW if os.name == "nt" else 0, timeout=10)
    except Exception:
        try:
            p.kill()
        except Exception:
            pass


def kill_all():
    """Beim Beenden von SliceMate: alle Hintergrund-Slices sofort stoppen."""
    global _STOP
    _STOP = True
    for p in list(ACTIVE):
        _kill(p)


def find_exe() -> str | None:
    cands = [os.environ.get("BAMBU_STUDIO_EXE")]
    for root in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramW6432"),
                 os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs")):
        if root:
            cands.append(os.path.join(root, "Bambu Studio", "bambu-studio.exe"))
    try:
        import winreg
        for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            for sub in (r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\Bambu Studio",
                        r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\Bambu Studio"):
                try:
                    with winreg.OpenKey(hive, sub) as k:
                        loc = winreg.QueryValueEx(k, "InstallLocation")[0]
                        cands.append(os.path.join(loc, "bambu-studio.exe"))
                except OSError:
                    pass
    except ImportError:
        pass
    for c in cands:
        if c and os.path.isfile(c):
            return c
    return None


def available() -> dict:
    exe = find_exe()
    return {"ok": bool(exe), "exe": exe}


def _gcode_weight(gpath: Path, density: float | None = None, diameter: float = 1.75):
    """Gewicht aus dem G-Code-Kopf; Fallback über die Länge."""
    try:
        with open(gpath, "r", encoding="utf-8", errors="replace") as f:
            head = f.read(20000)
    except OSError:
        return None
    m = re.search(r"total filament weight \[g\]\s*:\s*([\d.,]+)", head)
    if m:
        w = sum(float(x) for x in m.group(1).split(",") if x)
        if w > 0:
            return w
    m = re.search(r"total filament length \[mm\]\s*:\s*([\d.,]+)", head)
    if m and density:
        mm = sum(float(x) for x in m.group(1).split(",") if x)
        return mm * math.pi * (diameter / 2) ** 2 * density / 1000
    return None


def run(input_path: str | Path, extra: list[str] | None = None, plate: int = 0, slice_: bool = True,
        export_3mf: str | Path | None = None, load_settings: list[str] | None = None,
        load_filaments: list[str] | None = None, timeout: int | None = None, density: float | None = None) -> dict:
    """Ruft Bambu Studio auf. Ergebnis: {ok, error, plates:[{plate, time_s, weight_g, objects, warning}], seconds}."""
    exe = find_exe()
    if not exe:
        return {"ok": False, "error": "Bambu Studio wurde nicht gefunden."}
    src = Path(input_path)
    work = Path(tempfile.mkdtemp(prefix="slicemate_"))
    try:
        inp = work / ("input" + src.suffix.lower())
        shutil.copy2(src, inp)
        out = work / "out"
        out.mkdir()
        args = [exe]
        if load_settings:
            args += ["--load-settings", ";".join(str(x) for x in load_settings)]
        if load_filaments:
            args += ["--load-filaments", ";".join(str(x) for x in load_filaments)]
        args += list(extra or [])
        if slice_:
            args += ["--slice", str(int(plate or 0))]
        if export_3mf:
            args += ["--export-3mf", "export.3mf"]
        args += ["--outputdir", str(out), str(inp)]
        t0 = time.time()
        if not timeout:
            mb = src.stat().st_size / 1e6
            timeout = int(min(240, 60 + mb * 30))
        # Bambu Studio bleibt auf der Kommandozeile selten ohne Grund hängen - dann einmal neu versuchen
        for attempt in range(2):
            if _STOP:
                return {"ok": False, "error": "Abgebrochen."}
            p = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=str(work),
                                 creationflags=CREATE_NO_WINDOW if os.name == "nt" else 0)
            ACTIVE.add(p)
            try:
                p.wait(timeout=timeout)
                break
            except subprocess.TimeoutExpired:
                _kill(p)
                if attempt == 1:
                    return {"ok": False, "error": f"Bambu Studio hat nach {timeout} s nicht geantwortet."}
                shutil.rmtree(out, ignore_errors=True)
                out.mkdir()
            finally:
                ACTIVE.discard(p)
        res = {"ok": False, "seconds": round(time.time() - t0, 1)}
        rj = out / "result.json"
        if not rj.exists():
            res["error"] = "Bambu Studio hat kein Ergebnis geliefert."
            return res
        r = json.loads(rj.read_text(encoding="utf-8", errors="replace"))
        rc = int(r.get("return_code", -1))
        if rc != 0:
            res["error"] = ERRORS.get(rc) or r.get("error_string") or f"Fehler {rc}"
            res["return_code"] = rc
            return res
        plates = []
        for pl in r.get("sliced_plates", []) or []:
            pid = int(pl.get("id", 1))
            w = sum(float(f.get("total_used_g") or 0) for f in pl.get("filaments", []) or [])
            if w <= 0:
                w = _gcode_weight(out / f"plate_{pid}.gcode", density) or 0
            objs = pl.get("objects", []) or []
            plates.append({
                "plate": pid,
                "time_s": round(float(pl.get("total_predication") or 0)),
                "weight_g": round(w, 2),
                "objects": len(objs),
                "height_mm": max((o.get("bbox", {}).get("height", 0) for o in objs), default=None),
                "warning": (pl.get("warning_message") or "").strip(),
                "filaments": [{"slot": f.get("id"), "g": round(float(f.get("total_used_g") or 0), 2)}
                              for f in pl.get("filaments", []) or []],
            })
        res.update(ok=True, plates=plates)
        if export_3mf:
            e = out / "export.3mf"
            if e.exists():
                dst = Path(export_3mf)
                shutil.copy2(e, dst)
                res["exported"] = str(dst)
            else:
                res.update(ok=False, error="Bambu Studio hat die 3MF nicht gespeichert.")
        return res
    finally:
        shutil.rmtree(work, ignore_errors=True)


def write_stl(tris, path: str | Path, name: str = "slicemate"):
    """Binäre STL aus Welt-Dreiecken."""
    with open(path, "wb") as f:
        f.write(name.encode("ascii", "replace")[:80].ljust(80, b" "))
        f.write(struct.pack("<I", len(tris)))
        for a, b, c in tris:
            ux, uy, uz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
            vx, vy, vz = c[0] - a[0], c[1] - a[1], c[2] - a[2]
            n = (uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx)
            ln = math.sqrt(n[0] ** 2 + n[1] ** 2 + n[2] ** 2) or 1
            f.write(struct.pack("<12fH", n[0] / ln, n[1] / ln, n[2] / ln, *a, *b, *c, 0))


def fmt_time(s) -> str:
    s = int(s or 0)
    h, m = s // 3600, (s % 3600) // 60
    return f"{h} h {m:02d} min" if h else f"{m} min"
