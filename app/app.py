"""SliceMate - Desktop-App: Druckdateien prüfen, Presets verwalten, mit Claude besprechen."""
import json
import re
import os
import sys
import threading
import webbrowser
from pathlib import Path

BASE = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
for p in (BASE, BASE / "core", Path(__file__).resolve().parent.parent / "bambu-mcp"):
    if p.exists():
        sys.path.insert(0, str(p))

import webview  # noqa: E402

import agent as agent_mod  # noqa: E402
import bambu_mcp as core  # noqa: E402
import printers  # noqa: E402
import settings as cfg  # noqa: E402
import claude_desktop  # noqa: E402
import troubleshoot  # noqa: E402
import history  # noqa: E402
import updater  # noqa: E402

APP_NAME = "SliceMate"
VERSION = "1.0.0"


class Api:
    def __init__(self):
        self._s = cfg.load()
        self._window = None
        self._current_file = None
        self._last_analysis = None
        self._agent = agent_mod.Agent(lambda: self._s, lambda: cfg.get_api_key(self._s), self._emit)

    # ---------------- intern ----------------
    def _emit(self, evt):
        if self._window:
            try:
                self._window.evaluate_js(f"window.onChat({json.dumps(evt, ensure_ascii=False, default=str)})")
            except Exception:
                pass

    def _printer(self):
        if self._s.get("printer"):
            return self._s["printer"]
        try:
            d = printers.detect()
        except Exception:
            d = None
        return d

    def _context(self):
        p = self._printer()
        ctx = {"drucker": p and {k: p.get(k) for k in ("printer_model", "nozzle", "hotend_label", "nozzle_material",
                                                       "machine_preset", "source")}}
        if self._current_file:
            ctx["geöffnete_datei"] = self._current_file
            if self._last_analysis and self._last_analysis.get("filament_used"):
                ctx["gewähltes_filament"] = self._last_analysis["filament_used"]
            if self._last_analysis:
                ctx["hinweis"] = "Die Datei wurde in der App bereits analysiert; analyze_print_file liefert dieselben Daten."
        return ctx

    # ---------------- Status ----------------
    def get_state(self):
        detected = None
        try:
            detected = printers.detect()
        except Exception:
            pass
        try:
            cat = printers.catalog()
        except Exception:
            cat = {}
        return {
            "app": APP_NAME, "version": VERSION,
            "bambu_dir": str(core.APPDATA), "bambu_found": core.SYSTEM_ROOT.exists(),
            "bambu_running": core.bambu_running(),
            "detected": detected,
            "printer": self._printer(),
            "manual_printer": bool(self._s.get("printer")),
            "catalog": {k: {"nozzles": v["nozzles"], "hotends": [{"id": h, "label": printers.HOTEND_LABELS.get(h, h)}
                                                                for h in v["hotends"]]} for k, v in cat.items()},
            "settings": {"model": self._s.get("model"), "effort": self._s.get("effort"),
                         "web_search": self._s.get("web_search", True), "key_hint": cfg.key_hint(self._s)},
            "models": cfg.MODELS,
            "hints_off": self._s.get("hints_off", []),
            "prices": self._s.get("prices", {}),
            "lang": self._s.get("lang", "de"),
            "update": {"auto": self._s.get("auto_update", True), "configured": updater.configured(),
                       "can_install": updater.can_self_update(), "repo": updater.REPO,
                       "just_updated": os.environ.get("SLICEMATE_UPDATED") == "1"},
            "theme": self._s.get("theme") or {"mode": "dark", "accent": "#22c55e"},
        }

    def set_printer(self, model, nozzle, hotend):
        self._s["printer"] = printers.from_choice(model, nozzle, hotend)
        cfg.save(self._s)
        return self._s["printer"]

    def use_detected_printer(self):
        self._s["printer"] = None
        cfg.save(self._s)
        return self._printer()

    # ---------------- Einstellungen ----------------
    def save_settings(self, data):
        if "api_key" in data:
            cfg.set_api_key(self._s, data.get("api_key") or None)
        for k in ("model", "effort", "web_search"):
            if k in data:
                self._s[k] = data[k]
        cfg.save(self._s)
        return {"ok": True, "key_hint": cfg.key_hint(self._s)}

    def set_theme(self, theme):
        mode = theme.get("mode") if theme.get("mode") in ("dark", "light", "system") else "dark"
        acc = str(theme.get("accent") or "#22c55e")
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", acc):
            acc = "#22c55e"
        self._s["theme"] = {"mode": mode, "accent": acc.lower()}
        cfg.save(self._s)
        return self._s["theme"]

    # ---------------- Updates ----------------
    def update_check(self, force=False):
        """Neue Version auf GitHub? Automatisch höchstens alle paar Stunden, per Knopf sofort."""
        import time as _t
        s = self._s
        if not force and not s.get("auto_update", True):
            return {"available": False, "disabled": True, "current": VERSION}
        cache = s.get("update_cache") or {}
        if (not force and cache.get("current") == VERSION and not cache.get("error")
                and _t.time() - s.get("update_checked", 0) < updater.CHECK_EVERY_S):
            info = cache
        else:
            info = updater.check(VERSION)
            # Nur erfolgreiche Antworten merken - ein Verbindungsfehler soll beim nächsten Mal neu versucht werden
            if not info.get("error"):
                s["update_checked"] = _t.time()
                s["update_cache"] = info
                cfg.save(s)
        info = dict(info)
        info["skipped"] = bool(info.get("latest")) and s.get("update_skip") == info.get("latest") and not force
        return info

    def update_settings(self, auto=None, skip=None):
        if auto is not None:
            self._s["auto_update"] = bool(auto)
        if skip is not None:
            self._s["update_skip"] = skip or None
        cfg.save(self._s)
        return {"auto": self._s.get("auto_update", True), "skip": self._s.get("update_skip")}

    def update_install(self):
        """Lädt die neue Version, tauscht die .exe aus und startet neu."""
        info = updater.check(VERSION)
        if not info.get("available"):
            raise RuntimeError(info.get("error") or "Keine neuere Version gefunden.")
        if not updater.can_self_update():
            if info.get("page"):
                webbrowser.open(info["page"])
            return {"ok": False, "manual": True, "page": info.get("page")}
        new = updater.download(info)
        exe = updater.install(new)
        updater.restart(exe)
        self._s.pop("update_cache", None)
        cfg.save(self._s)

        def bye():
            _stop_background()
            os._exit(0)
        threading.Timer(1.0, bye).start()
        return {"ok": True, "version": info.get("latest")}

    def open_release_page(self, url=None):
        url = url or (f"https://github.com/{updater.REPO}/releases" if updater.configured() else None)
        if url and url.startswith("https://github.com/"):
            webbrowser.open(url)

    def set_lang(self, lang):
        self._s["lang"] = "en" if lang == "en" else "de"
        cfg.save(self._s)
        return self._s["lang"]

    def set_price(self, name, price):
        """Eigener Filamentpreis (€/kg) - überschreibt den Preis aus dem Profil nur in SliceMate."""
        prices = dict(self._s.get("prices", {}))
        name = str(name or "*")[:120]
        try:
            val = float(str(price).replace(",", ".")) if price not in (None, "") else None
        except ValueError:
            val = None
        if val is None or val <= 0 or val > 1000:
            prices.pop(name, None)
        else:
            prices[name] = round(val, 2)
        self._s["prices"] = prices
        cfg.save(self._s)
        return prices

    def hint_off(self, hint_id):
        off = set(self._s.get("hints_off", []))
        off.add(str(hint_id)[:40])
        self._s["hints_off"] = sorted(off)
        cfg.save(self._s)
        return self._s["hints_off"]

    def hints_reset(self):
        self._s["hints_off"] = []
        cfg.save(self._s)
        return []

    def test_connection(self):
        key = cfg.get_api_key(self._s)
        if not key:
            return {"ok": False, "error": "Kein API-Schlüssel hinterlegt."}
        try:
            return agent_mod.test_connection(key, self._s.get("model", "claude-opus-5-5"))
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": f"{type(e).__name__}: {getattr(e, 'message', e)}"}

    def open_url(self, url):
        if url.startswith("https://"):
            webbrowser.open(url)

    # ---------------- Dateien ----------------
    def list_files(self):
        return core.tool_list_files({"limit": 12})

    def choose_file(self):
        r = self._window.create_file_dialog(webview.FileDialog.OPEN, allow_multiple=False,
                                           file_types=("Druckdateien (*.3mf;*.stl;*.gcode)", "Alle Dateien (*.*)"))
        return r[0] if r else None

    def get_filaments(self):
        p = self._printer()
        if not p:
            return {"ams": [], "studio_selected": [], "all": [], "source_note": "Kein Drucker gewählt."}
        try:
            st = printers.filament_state(p)
        except Exception as e:  # noqa: BLE001
            return {"ams": [], "studio_selected": [], "all": [], "types": [], "source_note": f"Fehler: {e}"}
        st["mode"] = self._s.get("fil_mode", "ams")
        st["manual"] = (self._s.get("manual_slots") or {}).get(p["machine_preset"]) or []
        return st

    def save_fil_setup(self, mode, manual_slots):
        """Quelle der Filament-Belegung (ams | manuell) und manuelle Slots je Drucker speichern."""
        p = self._printer()
        self._s["fil_mode"] = "manual" if mode == "manual" else "ams"
        if p is not None and manual_slots is not None:
            clean = [{"profile": str(x.get("profile") or ""), "color": str(x.get("color") or "#888888")[:9]}
                     for x in manual_slots[:16]]
            self._s.setdefault("manual_slots", {})[p["machine_preset"]] = clean
        cfg.save(self._s)
        return True

    def filament_db(self):
        for d in (BASE, Path(__file__).resolve().parent):
            f = d / "filament_db.json"
            if f.exists():
                return json.loads(f.read_text(encoding="utf-8"))
        return {"vendors": [], "info": ""}

    def filament_defaults(self, name):
        p = self._printer()
        return printers.filament_form_values(name, p["hotend"] if p else None)

    def save_custom_filament(self, data):
        """Eigenes Filament als Bambu-Studio-Profil speichern (neu oder bearbeiten)."""
        name = (data.get("name") or "").strip()
        if len(name) < 3:
            raise ValueError("Bitte einen Namen mit mindestens 3 Zeichen angeben.")
        base = data.get("base")
        editing = data.get("edit_of")
        if editing:
            e = core.preset_index("filament", refresh=True).get(editing)
            if not e or e["source"] == "system":
                raise ValueError("Nur eigene Profile können bearbeitet werden.")
            base = e["data"].get("inherits") or base
        if not base:
            raise ValueError("Bitte eine Filamentart als Basis wählen.")
        p = self._printer()
        try:
            ref = printers.filament_form_values(base, p["hotend"] if p else None)
        except Exception:  # noqa: BLE001
            ref = {}
        settings = {}
        for field, keys in printers.CUSTOM_FIELDS.items():
            v = data.get(field)
            if v is None or str(v).strip() == "":
                continue
            v = str(v).strip().replace(",", ".")
            if v == str(ref.get(field, "")).strip():
                continue  # unverändert gegenüber der Basis -> wird geerbt
            if field != "vendor":
                try:
                    float(v)
                except ValueError:
                    raise ValueError(f"Ungültiger Zahlenwert bei '{field}': {v}")
            for k in keys:
                settings[k] = v
        if editing:
            # Werte des alten Profils, die das Formular nicht abdeckt, beibehalten
            form_keys = {k for keys in printers.CUSTOM_FIELDS.values() for k in keys}
            meta = {"name", "inherits", "from", "version", "filament_settings_id", "filament_extruder_variant"}
            for k, v in e["data"].items():
                if k not in form_keys and k not in meta and k not in settings:
                    settings[k] = v
        if editing and editing != name:
            if name in core.preset_index("filament"):
                raise ValueError(f"Ein Profil „{name}“ gibt es schon.")
        mode = data.get("mode") or self._s.get("save_mode", "both")
        self.set_save_mode(mode)
        res = core.tool_create({"kind": "filament", "name": name, "inherits": base, "settings": settings,
                                "overwrite": bool(editing) and editing == name, "allow_unknown_keys": False,
                                "save_to_bambu": mode in ("bambu", "both"), "export_json": mode in ("json", "both")})
        if editing and editing != name and mode in ("bambu", "both"):
            core.tool_delete({"kind": "filament", "name": editing})
        printers._compat_cache.clear()
        return res

    def analyze(self, path, strength=None, load=None, object_strength=None, plate=None, filament=None):
        args = {"file": path}
        p = self._printer()
        if filament:
            ov = printers.flat_filament_cfg(filament, p["hotend"] if p else None)
            ov = {k: v for k, v in ov.items() if k not in ("name", "inherits", "from", "compatible_printers")}
            args["_cfg_override"] = ov
        if strength:
            args["strength"] = strength
        if load:
            args["load"] = load
        if object_strength:
            args["object_strength"] = object_strength
        if plate:
            args["plate"] = int(plate)
        if path.lower().endswith(".stl"):
            p = self._printer()
            if p:
                proc = f"0.20mm Standard @BBL {p['short']}"
                if p["nozzle"] != "0.4":
                    proc_candidates = [n for n, e in core.preset_index("process").items()
                                       if p["short"] in n and f"{p['nozzle']} nozzle" in n and core.is_selectable(e)]
                    proc = proc_candidates[0] if proc_candidates else proc
                if proc in core.preset_index("process"):
                    args["process_preset"] = proc
        res = core.tool_analyze(args)
        self._current_file = path
        self._last_analysis = res
        p = self._printer()
        sif = res.get("settings_in_file") or {}
        fid = sif.get("printer_settings_id") or ""
        if p and fid and (p["short"] not in fid.replace("Bambu Lab ", "").split(" ")[0:2]
                          and p["printer_model"] not in fid or f"{p['nozzle']} nozzle" not in fid):
            res["printer_mismatch"] = (f"Die Datei ist für „{fid}“ eingerichtet, gewählt ist „{p['printer_model']} "
                                       f"{p['nozzle']} mm“. Die Bewertung nutzt deine Auswahl - in Bambu Studio vor dem "
                                       f"Slicen den Drucker auf {p['short']} umstellen.")
        res["filament_used"] = filament
        pk = filament or ((sif.get("filament_settings_id") or [None])[0])
        res["price_key"] = pk.split(" @")[0].strip() if pk else None
        res["process_base"] = sif.get("print_settings_id") or args.get("process_preset") or (
            f"0.20mm Standard @BBL {p['short']}" if p else None)
        return res

    # ---------------- Profile speichern (direkt / JSON) ----------------
    def save_options(self):
        return {"mode": self._s.get("save_mode", "both"), "export_dir": str(core.default_export_dir())}

    def set_save_mode(self, mode):
        self._s["save_mode"] = mode if mode in ("bambu", "json", "both") else "both"
        cfg.save(self._s)
        return self._s["save_mode"]

    def process_bases(self):
        p = self._printer()
        args = {"kind": "process", "limit": 80, "source": "all"}
        if p:
            args.update(printer=p["short"], nozzle=p["nozzle"])
        return [r["name"] for r in core.tool_search(args)["results"]]

    def save_process_profile(self, data):
        mode = data.get("mode") or self._s.get("save_mode", "both")
        self.set_save_mode(mode)
        name = (data.get("name") or "").strip()
        if len(name) < 3:
            raise ValueError("Bitte einen Namen angeben.")
        settings = {k: v for k, v in (data.get("settings") or {}).items() if str(v).strip() != ""}
        res = core.tool_create({"kind": "process", "name": name, "inherits": data.get("base"), "settings": settings,
                                "overwrite": bool(data.get("overwrite")),
                                "save_to_bambu": mode in ("bambu", "both"), "export_json": mode in ("json", "both")})
        return res

    def open_export_dir(self):
        d = core.default_export_dir()
        d.mkdir(parents=True, exist_ok=True)
        os.startfile(str(d))  # noqa: S606

    # ---------------- Fehlerhilfe ----------------
    def symptoms(self):
        return troubleshoot.list_symptoms()

    def diagnose(self, symptom, filament, process):
        p = self._printer()
        return troubleshoot.diagnose(symptom, filament or None, process or None,
                                     p["machine_preset"] if p else None, p["hotend"] if p else None)

    def save_fixes(self, changes, filament, process, suffix, mode=None):
        mode = mode or self._s.get("save_mode", "both")
        self.set_save_mode(mode)
        res = troubleshoot.save_fixes(changes or [], filament or None, process or None, suffix or "Fix", mode)
        printers._compat_cache.clear()
        return res

    # ---------------- Sicherungen ----------------
    def backups(self):
        return core.list_backups()

    def restore_backup(self, file):
        r = core.restore_backup(file)
        printers._compat_cache.clear()
        return r

    # ---------------- Claude Desktop ----------------
    def claude_desktop_status(self):
        try:
            return claude_desktop.status()
        except Exception as e:  # noqa: BLE001
            return {"installed": False, "configured": False, "error": str(e)}

    def claude_desktop_register(self):
        return claude_desktop.register()

    def claude_desktop_open(self, prompt):
        return claude_desktop.open_with_prompt(prompt)

    def claude_desktop_copy(self, prompt):
        claude_desktop.set_clipboard(prompt)
        return True

    def apply(self, path, settings, object_settings, filament_profiles=None):
        res = core.tool_apply_3mf({"file": path, "settings": settings or {}, "object_settings": object_settings or {},
                                   "filament_profiles": filament_profiles or {}})
        try:
            self._history_add(res.get("written") or path, settings, "Kopie gespeichert",
                              (filament_profiles or {}).get("1"))
        except Exception:
            pass
        return res

    # ---------------- Echt-Slicen / Ausrichtung / Platte füllen ----------------
    def _stl_presets(self, filament=None):
        p = self._printer()
        if not p:
            raise ValueError("Bitte zuerst einen Drucker wählen.")
        a = self._last_analysis or {}
        proc = a.get("process_base") or f"0.20mm Standard @BBL {p['short']}"
        fil = filament or a.get("filament_used")
        if not fil or fil not in core.preset_index("filament"):
            fil = core._filament_fallback("Bambu PLA Basic", p["machine_preset"], "PLA")
        return {"printer_preset": p["machine_preset"], "process_preset": proc, "filament_preset": fil}

    def _with_presets(self, path, args, filament=None):
        if str(path).lower().endswith(".stl"):
            args.update(self._stl_presets(filament))
        return args

    def slicer_status(self):
        import bambu_slice
        return bambu_slice.available()

    def real_slice(self, path, settings=None, object_settings=None, filament_profiles=None, filament=None):
        args = self._with_presets(path, {"file": path, "settings": settings or {}, "object_settings": object_settings or {},
                                         "filament_profiles": filament_profiles or {}}, filament)
        res = core.tool_slice(args)
        if self._last_analysis is not None and res.get("ok"):
            self._last_analysis["real_slice"] = res
        return res

    def orient(self, path, plate=None, load=None, filament=None):
        args = self._with_presets(path, {"file": path, "load": load or None}, filament)
        if plate:
            args["plate"] = int(plate)
        return core.tool_orient(args)

    def apply_orientation(self, path, rx, ry, enable_support=False, filament=None, est=None):
        args = self._with_presets(path, {"file": path, "rx": rx, "ry": ry, "enable_support": bool(enable_support)}, filament)
        res = core.tool_apply_orientation(args)
        try:
            self._history_add(res["output"], {}, f"Gedreht (X {rx:g}°, Y {ry:g}°)", filament, est=est)
        except Exception:
            pass
        return res

    def plate_fill(self, path, plate=None, filament=None):
        args = self._with_presets(path, {"file": path}, filament)
        if plate:
            args["plate"] = int(plate)
        return core.tool_fill(args)

    def export_fill(self, path, count, plate=None, filament=None, est=None):
        args = self._with_presets(path, {"file": path, "count": int(count)}, filament)
        if plate:
            args["plate"] = int(plate)
        res = core.tool_export_fill(args)
        try:
            self._history_add(res["output"], {}, f"Platte mit {int(count)} Teilen", filament, est=est)
        except Exception:
            pass
        return res

    # ---------------- Druckhistorie ----------------
    def _history_add(self, path, changes, action, filament=None, note="", est=None):
        p = self._printer()
        a = self._last_analysis or {}
        sif = a.get("settings_in_file") or {}
        snap_src = dict(sif)
        try:
            if str(path).lower().endswith(".3mf") and os.path.exists(path):
                import bambu_analyze
                zf, _, proj, _, _ = bambu_analyze.read_project(Path(path))
                zf.close()
                snap_src = proj
        except Exception:
            pass
        fil = filament or a.get("filament_used") or ((sif.get("filament_settings_id") or [None])[0])
        if not str(path).lower().endswith(".3mf"):
            # STL: keine Einstellungen in der Datei - Werte aus Prozess- und Filament-Profil
            for name, kind in ((a.get("process_base"), "process"), (fil, "filament")):
                try:
                    if name:
                        snap_src.update(core.resolve(name, kind))
                except Exception:
                    pass
        ftype = None
        try:
            ftype = (core.resolve(fil, "filament").get("filament_type") or [None])[0] if fil else None
        except Exception:
            ftype = ((sif.get("filament_type") or [None])[0])
        pl = (a.get("plates") or [{}])[0]
        rs = (a.get("real_slice") or {}).get("proposed_total") or (a.get("real_slice") or {}).get("current_total")
        mat = pl.get("material") or a.get("material") or {}
        return history.add({
            "file": str(path), "file_name": os.path.basename(str(path)),
            "printer": p["printer_model"] if p else None, "nozzle": p["nozzle"] if p else None,
            "filament": fil, "filament_type": ftype, "process": a.get("process_base"),
            "action": action, "settings": history.snapshot(snap_src, changes),
            "est": est if est is not None else (rs or ({"weight_g": mat.get("proposed_g")} if mat else None)),
            "note": note or "",
        })

    def history_list(self):
        return history.list_all()

    def history_add(self, path, note="", filament=None):
        return self._history_add(path, {}, "Selbst eingetragen", filament, note)

    def history_rate(self, entry_id, rating, symptom=None, note=None):
        return history.rate(entry_id, rating, symptom, note)

    def history_delete(self, entry_id):
        return history.delete(entry_id)

    def history_insights(self, filament=None):
        p = self._printer()
        a = self._last_analysis or {}
        sif = a.get("settings_in_file") or {}
        fil = filament or a.get("filament_used") or ((sif.get("filament_settings_id") or [None])[0])
        ftype = None
        try:
            ftype = (core.resolve(fil, "filament").get("filament_type") or [None])[0] if fil else None
        except Exception:
            ftype = (sif.get("filament_type") or [None])[0]
        titles = {s["id"]: s["title"] for s in troubleshoot.list_symptoms()}
        return history.insights(p["printer_model"] if p else None, fil, ftype, titles)

    def open_in_bambu(self, path):
        if path and os.path.exists(path):
            os.startfile(path)  # noqa: S606 - oeffnet mit verknuepfter App (Bambu Studio)
            return True
        return False

    def reveal(self, path):
        if path and os.path.exists(path):
            os.startfile(os.path.dirname(path))

    # ---------------- Presets ----------------
    def search_filaments(self, query):
        p = self._printer()
        args = {"kind": "filament", "query": query or "", "limit": 60}
        if p:
            args["printer"] = p["short"]
            args["nozzle"] = p["nozzle"]
        return core.tool_search(args)

    def get_filament(self, name):
        return core.tool_get({"kind": "filament", "name": name})

    def user_presets(self):
        return core.tool_status({}).get("user_presets")

    # ---------------- Chat ----------------
    def chat_send(self, text):
        if not cfg.get_api_key(self._s):
            return {"ok": False, "error": "Bitte zuerst unter Einstellungen einen Claude-API-Schlüssel eintragen."}
        self._agent.send(text, self._context())
        return {"ok": True}

    def chat_confirm(self, cid, allow):
        self._agent.answer_confirm(cid, allow)

    def chat_stop(self):
        self._agent.cancel = True

    def chat_reset(self):
        self._agent.reset()
        return True


def main():
    api = Api()
    ui = BASE / "ui" / "index.html"
    if not ui.exists():
        ui = Path(__file__).resolve().parent / "ui" / "index.html"
    window = webview.create_window(APP_NAME, url=str(ui), js_api=api, width=1320, height=860,
                                   min_size=(980, 640), background_color="#0f1115")
    api._window = window

    def on_loaded():
        try:
            from webview.dom import DOMEventHandler

            def on_drop(e):
                files = (e.get("dataTransfer") or {}).get("files") or []
                paths = [f.get("pywebviewFullPath") for f in files if f.get("pywebviewFullPath")]
                if paths:
                    window.evaluate_js(f"window.onFileDropped({json.dumps(paths[0])})")

            doc = window.dom.document
            doc.events.dragenter += DOMEventHandler(lambda e: None, True, True)
            doc.events.dragover += DOMEventHandler(lambda e: None, True, True)
            doc.events.drop += DOMEventHandler(on_drop, True, True)
        except Exception:  # noqa: BLE001
            import traceback
            cfg.DIR.mkdir(parents=True, exist_ok=True)
            (cfg.DIR / "dragdrop_error.log").write_text(traceback.format_exc(), encoding="utf-8")

    loaded = threading.Event()

    def mark_loaded():
        loaded.set()
        try:
            START_FLAG.unlink(missing_ok=True)
        except OSError:
            pass

    window.events.loaded += mark_loaded
    window.events.loaded += on_loaded
    window.events.closing += _stop_background

    def watchdog():
        # Kommt das Fenster nicht hoch (z.B. WebView2 hängt), nicht ewig unsichtbar weiterlaufen:
        # Grund protokollieren und beenden - der nächste Start nimmt dann einen frischen Browser-Speicher.
        if not loaded.wait(75):
            try:
                (cfg.DIR / "error.log").write_text(
                    "Das Fenster konnte nicht geladen werden (WebView2 antwortet nicht). "
                    "Beim nächsten Start wird der Browser-Speicher von SliceMate neu angelegt.\n", encoding="utf-8")
            except OSError:
                pass
            _stop_background()
            os._exit(3)
    threading.Thread(target=watchdog, daemon=True).start()

    debug = "--debug" in sys.argv
    webview.start(debug=debug, private_mode=False, storage_path=str(_prepare_storage()))


START_FLAG = cfg.DIR / "starting.flag"


def _prepare_storage() -> Path:
    """Browser-Speicher der App. Ist der letzte Start nicht fertig geworden, wird er beiseitegelegt."""
    import shutil
    import time as _t
    cfg.DIR.mkdir(parents=True, exist_ok=True)
    store = cfg.DIR / "webview"
    if START_FLAG.exists() and store.exists():
        for old in cfg.DIR.glob("webview.alt-*"):
            shutil.rmtree(old, ignore_errors=True)
        try:
            store.rename(cfg.DIR / f"webview.alt-{_t.strftime('%Y%m%d-%H%M%S')}")
        except OSError:
            pass
    START_FLAG.write_text("start", encoding="utf-8")
    return store


def _stop_background(*_a):
    try:
        import bambu_slice
        bambu_slice.kill_all()
    except Exception:  # noqa: BLE001
        pass


def _other_instances() -> list:
    """PIDs anderer SliceMate.exe (ohne diesen Prozess und seinen Starter)."""
    import subprocess
    try:
        # Als Bytes lesen: tasklist schreibt in der Konsolen-Codepage (Umlaute, geschützte Leerzeichen) -
        # mit text=True ging das Dekodieren schief und stdout war None.
        raw = subprocess.run(["tasklist", "/FI", "IMAGENAME eq SliceMate.exe", "/FO", "CSV", "/NH"],
                             capture_output=True, stdin=subprocess.DEVNULL, timeout=10,
                             creationflags=0x08000000).stdout or b""
        out = raw.decode("ascii", errors="replace")
    except Exception:  # noqa: BLE001
        return []
    me = {os.getpid(), os.getppid()}
    pids = []
    for line in out.splitlines():
        parts = [x.strip('"') for x in line.split('","')]
        if len(parts) > 1 and parts[1].isdigit() and int(parts[1]) not in me:
            pids.append(int(parts[1]))
    return pids


def _age_s(pid: int) -> float:
    """Wie lange läuft der Prozess schon (Sekunden)? Unbekannt -> sehr alt."""
    import ctypes
    import ctypes.wintypes as wt
    import time as _t
    k32 = ctypes.windll.kernel32
    h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return 1e9
    try:
        c, e, k, u = wt.FILETIME(), wt.FILETIME(), wt.FILETIME(), wt.FILETIME()
        if not k32.GetProcessTimes(h, ctypes.byref(c), ctypes.byref(e), ctypes.byref(k), ctypes.byref(u)):
            return 1e9
        created = ((c.dwHighDateTime << 32) | c.dwLowDateTime) / 1e7 - 11644473600
        return _t.time() - created
    finally:
        k32.CloseHandle(h)


def _single_instance():
    """Läuft SliceMate schon mit Fenster -> nach vorne holen und beenden.
    Hängt ein alter SliceMate-Prozess ohne Fenster -> beenden, damit der neue Start klappt."""
    if not getattr(sys, "frozen", False):
        return
    import ctypes
    import ctypes.wintypes as wt
    import subprocess
    pids = _other_instances()
    if pids and os.environ.get("SLICEMATE_UPDATED") == "1":
        import time as _t
        for _ in range(30):
            _t.sleep(0.5)
            pids = _other_instances()
            if not pids:
                break
    if not pids:
        return
    u32 = ctypes.windll.user32
    found = []

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def enum(hwnd, _):
        pid = wt.DWORD()
        u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value in pids and u32.IsWindowVisible(hwnd):
            found.append(hwnd)
        return True
    u32.EnumWindows(enum, 0)
    if found:
        u32.ShowWindow(found[0], 9)
        u32.SetForegroundWindow(found[0])
        sys.exit(0)
    if any(_age_s(pid) < 30 for pid in pids):
        sys.exit(0)  # anderer Start läuft gerade erst an
    for pid in pids:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True, creationflags=0x08000000)


def selftest():
    """SliceMate.exe --selftest: schreibt Diagnose nach %APPDATA%/SliceMate/selftest.json"""
    out = {"frozen": bool(getattr(sys, "frozen", False)), "base": str(BASE)}
    try:
        out["claude_desktop"] = claude_desktop.status()
    except Exception as e:  # noqa: BLE001
        import traceback
        out["claude_desktop_error"] = traceback.format_exc()
    try:
        out["printer"] = printers.detect()
    except Exception as e:  # noqa: BLE001
        out["printer_error"] = repr(e)
    cfg.DIR.mkdir(parents=True, exist_ok=True)
    (cfg.DIR / "selftest.json").write_text(json.dumps(out, indent=1, ensure_ascii=False, default=str), encoding="utf-8")


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        selftest()
        sys.exit(0)
    if "--updatecheck" in sys.argv:
        # Diagnose: Update-Suche ohne Fenster, Ergebnis nach %APPDATA%/SliceMate/updatecheck.json
        cfg.DIR.mkdir(parents=True, exist_ok=True)
        (cfg.DIR / "updatecheck.json").write_text(json.dumps(updater.check(VERSION), indent=1, ensure_ascii=False),
                                                  encoding="utf-8")
        sys.exit(0)
    try:
        try:
            _single_instance()
        except Exception:  # noqa: BLE001 - darf den Start nie verhindern
            pass
        threading.Thread(target=updater.cleanup, daemon=True).start()
        main()
        # Fenster zu: sofort komplett beenden (auch wenn im Hintergrund noch etwas läuft)
        _stop_background()
        os._exit(0)
    except Exception:  # noqa: BLE001
        import traceback
        cfg.DIR.mkdir(parents=True, exist_ok=True)
        (cfg.DIR / "error.log").write_text(traceback.format_exc(), encoding="utf-8")
        try:
            import ctypes
            msg = "SliceMate konnte nicht starten.\nDetails: " + str(cfg.DIR / "error.log")
            ctypes.windll.user32.MessageBoxW(None, msg, "SliceMate", 0x10)
        except Exception:  # noqa: BLE001
            pass
        raise
