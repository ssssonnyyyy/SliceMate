"""Absprung zu Claude Desktop: Auftrag in die Zwischenablage, App öffnen, MCP-Anbindung prüfen/eintragen."""
import ctypes
import ctypes.wintypes as wt
import glob
import json
import os
import shutil
import sys
import time
import winreg
from pathlib import Path

SERVER_NAME = "bambu-studio"
CORE_FILES = ("bambu_mcp.py", "bambu_analyze.py", "bambu_strength.py", "bambu_slice.py")


# ---------------- Zwischenablage ----------------
def set_clipboard(text: str):
    CF_UNICODETEXT, GMEM_MOVEABLE = 13, 0x0002
    k32, u32 = ctypes.windll.kernel32, ctypes.windll.user32
    k32.GlobalAlloc.argtypes = [wt.UINT, ctypes.c_size_t]
    k32.GlobalAlloc.restype = wt.HGLOBAL
    k32.GlobalLock.argtypes = [wt.HGLOBAL]
    k32.GlobalLock.restype = ctypes.c_void_p
    k32.GlobalUnlock.argtypes = [wt.HGLOBAL]
    u32.SetClipboardData.argtypes = [wt.UINT, wt.HANDLE]
    u32.SetClipboardData.restype = wt.HANDLE
    u32.OpenClipboard.argtypes = [wt.HWND]
    data = text.encode("utf-16-le") + b"\x00\x00"
    for _ in range(10):
        if u32.OpenClipboard(None):
            break
        time.sleep(0.05)
    else:
        raise OSError("Zwischenablage ist gerade belegt.")
    try:
        u32.EmptyClipboard()
        h = k32.GlobalAlloc(GMEM_MOVEABLE, len(data))
        p = k32.GlobalLock(h)
        ctypes.memmove(p, data, len(data))
        k32.GlobalUnlock(h)
        if not u32.SetClipboardData(CF_UNICODETEXT, h):
            raise OSError("Konnte nicht in die Zwischenablage schreiben.")
    finally:
        u32.CloseClipboard()


# ---------------- Claude Desktop finden ----------------
def installed() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Classes\claude\shell\open\command"):
            return True
    except OSError:
        try:
            with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, r"claude\shell\open\command"):
                return True
        except OSError:
            pass
    local = os.environ.get("LOCALAPPDATA", "")
    return bool(glob.glob(os.path.join(local, "Packages", "Claude_*")) or glob.glob(os.path.join(local, "Claude-Data", "claude_*"))
                or os.path.exists(os.path.join(local, "AnthropicClaude")))


def _launch():
    try:
        os.startfile("claude://")  # noqa: S606
        return True
    except OSError:
        pass
    local = os.environ.get("LOCALAPPDATA", "")
    pk = glob.glob(os.path.join(local, "Packages", "Claude_*"))
    if pk:
        fam = os.path.basename(pk[0])
        os.startfile("shell:AppsFolder" + os.sep + fam + "!Claude")  # noqa: S606
        return True
    exe = glob.glob(os.path.join(local, "AnthropicClaude", "claude.exe"))
    if exe:
        os.startfile(exe[0])  # noqa: S606
        return True
    return False


def config_path() -> Path:
    local = os.environ.get("LOCALAPPDATA", "")
    roaming = os.environ.get("APPDATA", "")
    cands = sorted(glob.glob(os.path.join(local, "Claude-Data", "*", "claude_desktop_config.json")))
    cands += [os.path.join(roaming, "Claude", "claude_desktop_config.json")]
    for c in cands:
        if os.path.exists(c):
            return Path(c)
    # Store-Version ohne Datei: Datenordner verwenden, sonst klassischer Ort
    dirs = sorted(glob.glob(os.path.join(local, "Claude-Data", "claude_*")))
    return Path(dirs[0]) / "claude_desktop_config.json" if dirs else Path(roaming) / "Claude" / "claude_desktop_config.json"


def _read_config(p: Path) -> dict:
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def find_python() -> str | None:
    for cand in (shutil.which("python"), shutil.which("python3"), shutil.which("py")):
        if cand and "WindowsApps" not in cand:
            return cand
    base = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Python"
    found = sorted(base.glob("Python3*/python.exe"), reverse=True)
    return str(found[0]) if found else None


def status() -> dict:
    p = config_path()
    cfg = _read_config(p)
    entry = (cfg.get("mcpServers") or {}).get(SERVER_NAME)
    ok_paths = False
    if entry:
        args = entry.get("args") or []
        ok_paths = bool(args) and os.path.exists(args[-1]) and os.path.exists(entry.get("command", ""))
    return {"installed": installed(), "config": str(p), "configured": bool(entry), "paths_ok": ok_paths,
            "python": find_python()}


def _core_source_dir() -> Path:
    base = Path(getattr(sys, "_MEIPASS", ""))
    for d in (base / "core", Path(__file__).resolve().parent.parent / "bambu-mcp"):
        if all((d / f).exists() for f in CORE_FILES):
            return d
    raise FileNotFoundError("Die bambu-studio-Dateien wurden nicht gefunden.")


def register() -> dict:
    """bambu-studio als MCP-Server in Claude Desktop eintragen (Sicherung der alten Konfiguration)."""
    py = find_python()
    if not py:
        raise RuntimeError("Für die Anbindung wird Python benötigt (python.org, Version 3.10 oder neuer).")
    target = Path(os.environ.get("APPDATA", "")) / "SliceMate" / "mcp"
    target.mkdir(parents=True, exist_ok=True)
    src = _core_source_dir()
    for f in CORE_FILES:
        shutil.copy2(src / f, target / f)
    p = config_path()
    cfg = _read_config(p)
    if p.exists():
        shutil.copy2(p, p.with_name(p.name + ".bak-slicemate"))
    p.parent.mkdir(parents=True, exist_ok=True)
    cfg.setdefault("mcpServers", {})[SERVER_NAME] = {"command": py, "args": [str(target / "bambu_mcp.py")]}
    text = json.dumps(cfg, indent=2, ensure_ascii=False)
    json.loads(text)
    p.write_text(text + "\n", encoding="utf-8")
    return {"ok": True, "config": str(p), "server": str(target / "bambu_mcp.py"),
            "hint": "Claude Desktop einmal komplett beenden (auch im Infobereich) und neu starten."}


def open_with_prompt(prompt: str) -> dict:
    set_clipboard(prompt)
    return {"ok": True, "opened": _launch()}
