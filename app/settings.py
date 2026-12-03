"""Einstellungen pro Windows-Benutzer. Der API-Schlüssel wird mit Windows DPAPI verschlüsselt,
d.h. nur dieser Windows-Benutzer auf diesem PC kann ihn wieder lesen."""
import base64
import ctypes
import ctypes.wintypes as wt
import json
import os
from pathlib import Path

DIR = Path(os.environ.get("APPDATA", str(Path.home()))) / "SliceMate"
FILE = DIR / "settings.json"

MODELS = [
    {"id": "claude-opus-5-5", "label": "Claude Opus 5.5 - beste Qualität (Standard)"},
    {"id": "claude-sonnet-5-5", "label": "Claude Sonnet 5.5 - schnell, günstiger"},
    {"id": "claude-haiku-5-5", "label": "Claude Haiku 5.5 - am günstigsten"},
]
DEFAULTS = {"model": "claude-opus-5-5", "effort": "medium", "web_search": True, "printer": None,
            "api_key_enc": None}


class _Blob(ctypes.Structure):
    _fields_ = [("cbData", wt.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _blob(data: bytes):
    buf = ctypes.create_string_buffer(data, len(data))
    return _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf


def _protect(data: bytes) -> bytes:
    src, _keep = _blob(data)
    out = _Blob()
    if not ctypes.windll.crypt32.CryptProtectData(ctypes.byref(src), "SliceMate", None, None, None, 0, ctypes.byref(out)):
        raise OSError("Verschlüsseln fehlgeschlagen")
    res = ctypes.string_at(out.pbData, out.cbData)
    ctypes.windll.kernel32.LocalFree(out.pbData)
    return res


def _unprotect(data: bytes) -> bytes:
    src, _keep = _blob(data)
    out = _Blob()
    if not ctypes.windll.crypt32.CryptUnprotectData(ctypes.byref(src), None, None, None, None, 0, ctypes.byref(out)):
        raise OSError("Entschlüsseln fehlgeschlagen")
    res = ctypes.string_at(out.pbData, out.cbData)
    ctypes.windll.kernel32.LocalFree(out.pbData)
    return res


def load() -> dict:
    s = dict(DEFAULTS)
    try:
        s.update(json.loads(FILE.read_text(encoding="utf-8")))
    except Exception:
        pass
    return s


def save(s: dict):
    DIR.mkdir(parents=True, exist_ok=True)
    FILE.write_text(json.dumps(s, indent=2, ensure_ascii=False), encoding="utf-8")


def set_api_key(s: dict, key: str | None):
    if key:
        s["api_key_enc"] = base64.b64encode(_protect(key.strip().encode())).decode()
    else:
        s["api_key_enc"] = None


def get_api_key(s: dict) -> str | None:
    if s.get("api_key_enc"):
        try:
            return _unprotect(base64.b64decode(s["api_key_enc"])).decode()
        except Exception:
            return None
    return os.environ.get("ANTHROPIC_API_KEY") or None


def key_hint(s: dict) -> str | None:
    k = get_api_key(s)
    if not k:
        return None
    src = "gespeichert" if s.get("api_key_enc") else "aus Umgebungsvariable"
    return f"...{k[-4:]} ({src})"
