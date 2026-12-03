"""Auto-Update über GitHub-Releases.

Ablauf: neueste Version auf GitHub abfragen -> SliceMate.exe herunterladen und prüfen
(Größe, Windows-Programmkopf, SHA-256 falls GitHub ihn liefert) -> laufende .exe umbenennen
(das erlaubt Windows auch während sie läuft), neue an ihre Stelle legen, neu starten.
Gesendet wird nur eine Anfrage an api.github.com - keine persönlichen Daten.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

# Repository, aus dem Updates kommen ("besitzer/name"). Wird beim Bauen auf GitHub automatisch gesetzt.
REPO = "ssssonnyyyy/SliceMate"
ASSET = "SliceMate.exe"
UA = "SliceMate-Updater"
CHECK_EVERY_S = 6 * 3600


def _ver(v: str) -> tuple:
    nums = re.findall(r"\d+", v or "")
    return tuple(int(x) for x in nums[:3]) + (0,) * (3 - len(nums[:3]))


def newer(remote: str, local: str) -> bool:
    return _ver(remote) > _ver(local)


def configured() -> bool:
    return bool(REPO) and not REPO.startswith("OWNER/")


def can_self_update() -> bool:
    return bool(getattr(sys, "frozen", False))


def _ssl_context():
    """Zertifikate über Windows prüfen (wie der Browser). Die in die .exe gepackte Python-Version kennt sonst
    fehlende Zwischenzertifikate und Firmen-/VPN-Zertifikate (z.B. Cloudflare WARP) nicht."""
    import ssl
    try:
        import truststore
        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except Exception:  # noqa: BLE001
        return ssl.create_default_context()


def _open(req, timeout):
    return urllib.request.urlopen(req, timeout=timeout, context=_ssl_context())


def _get_json(url: str, timeout: int = 10) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/vnd.github+json"})
    with _open(req, timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def check(current: str) -> dict:
    """{available, current, latest, notes, url, page, published, error}"""
    out = {"available": False, "current": current, "configured": configured(), "can_install": can_self_update()}
    if not configured():
        out["error"] = "Kein Update-Repository eingetragen."
        return out
    rel = None
    for attempt in range(2):
        try:
            rel = _get_json(f"https://api.github.com/repos/{REPO}/releases/latest")
            break
        except urllib.error.HTTPError as e:
            out["error"] = "Noch keine Version veröffentlicht." if e.code == 404 else f"GitHub antwortet nicht ({e.code})."
            return out
        except Exception as e:  # noqa: BLE001
            reason = getattr(e, "reason", None) or e
            out["error"] = f"Keine Verbindung zu GitHub ({type(reason).__name__}: {str(reason)[:140]})."
            if attempt == 0:
                time.sleep(2)
    if rel is None:
        return out
    out.pop("error", None)
    tag = rel.get("tag_name") or ""
    asset = next((a for a in rel.get("assets") or [] if a.get("name", "").lower() == ASSET.lower()), None)
    out.update(latest=tag.lstrip("vV"), notes=(rel.get("body") or "")[:4000], page=rel.get("html_url"),
               published=(rel.get("published_at") or "")[:10])
    if asset:
        out.update(url=asset.get("browser_download_url"), size=asset.get("size"),
                   sha256=(asset.get("digest") or "").split("sha256:")[-1] if "sha256:" in (asset.get("digest") or "") else None)
    out["available"] = bool(asset) and newer(tag, current) and not rel.get("draft") and not rel.get("prerelease")
    return out


def _update_dir() -> Path:
    d = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "SliceMate" / "update"
    d.mkdir(parents=True, exist_ok=True)
    return d


def download(info: dict, progress=None) -> Path:
    url = info.get("url")
    if not url or not url.startswith(("https://github.com/", "https://objects.githubusercontent.com/")):
        raise ValueError("Ungültige Download-Adresse.")
    dst = _update_dir() / "SliceMate-neu.exe"
    tmp = dst.with_suffix(".part")
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    h = hashlib.sha256()
    total = info.get("size") or 0
    done = 0
    with _open(req, 30) as r, open(tmp, "wb") as f:
        while True:
            chunk = r.read(1 << 16)
            if not chunk:
                break
            f.write(chunk)
            h.update(chunk)
            done += len(chunk)
            if progress and total:
                progress(done / total)
    if total and done != total:
        tmp.unlink(missing_ok=True)
        raise ValueError("Download unvollständig.")
    with open(tmp, "rb") as f:
        if f.read(2) != b"MZ" or done < 1_000_000:
            tmp.unlink(missing_ok=True)
            raise ValueError("Die heruntergeladene Datei ist kein gültiges Programm.")
    if info.get("sha256") and h.hexdigest().lower() != info["sha256"].lower():
        tmp.unlink(missing_ok=True)
        raise ValueError("Prüfsumme stimmt nicht - Update abgebrochen.")
    tmp.replace(dst)
    return dst


def install(new_exe: Path) -> Path:
    """Tauscht die laufende .exe aus und gibt den Pfad zum Neustart zurück."""
    if not can_self_update():
        raise RuntimeError("Selbst-Update geht nur in der fertigen SliceMate.exe.")
    cur = Path(sys.executable)
    old = cur.with_name(cur.stem + ".alt.exe")
    try:
        old.unlink(missing_ok=True)
        cur.rename(old)
    except OSError as e:
        raise RuntimeError(f"Keine Schreibrechte im Ordner {cur.parent} - bitte die neue Version von GitHub laden.") from e
    try:
        import shutil
        shutil.copy2(new_exe, cur)
    except OSError:
        old.rename(cur)  # zurückrollen
        raise
    try:
        new_exe.unlink()
    except OSError:
        pass
    return cur


def restart(exe: Path):
    # Neue Instanz ohne geerbte PyInstaller-Umgebung starten
    env = {k: v for k, v in os.environ.items() if not k.startswith(("_MEI", "_PYI"))}
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    env["SLICEMATE_UPDATED"] = "1"
    subprocess.Popen([str(exe)], env=env, close_fds=True, creationflags=0x00000008 | 0x00000200)  # DETACHED, NEW_GROUP


def cleanup():
    """Nach einem Update die alte .exe entfernen (beim nächsten Start)."""
    if not can_self_update():
        return
    old = Path(sys.executable).with_name(Path(sys.executable).stem + ".alt.exe")
    for _ in range(10):
        try:
            old.unlink(missing_ok=True)
            return
        except OSError:
            time.sleep(0.5)
