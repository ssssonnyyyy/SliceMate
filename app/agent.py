"""Claude-Chat mit Zugriff auf die Bambu-Werkzeuge (manuelle Tool-Schleife, Streaming)."""
import json
import threading

import anthropic

import bambu_mcp as core

WRITE_TOOLS = {"create_preset", "delete_preset", "apply_settings_to_3mf"}
FALLBACK_MODELS = {"claude-opus-5-5", "claude-sonnet-5-5"}

SYSTEM = core.INSTRUCTIONS + """

Du laeufst in der Desktop-App "SliceMate" für Bambu Studio. Antworte auf Deutsch, knapp und praktisch.
Nutze Markdown: kurze Absaetze, Aufzählungen, Tabellen für Einstellungen (Einstellung | aktuell | neu | warum).
Vor jeder Nutzer-Nachricht steht ein <kontext>-Block mit dem gewählten Drucker/Hotend und ggf. der
geöffneten Druckdatei - nutze ihn, statt danach zu fragen.
Schreibende Werkzeuge (create_preset, delete_preset, apply_settings_to_3mf) zeigt die App dem Nutzer
zur Bestätigung an. Wenn der Nutzer eine Änderung möchte: Plan kurz zeigen und das Werkzeug aufrufen -
die App fragt dann selbst nach. Lehnt der Nutzer ab, nicht erneut versuchen, sondern nachfragen.
Für Herstellerdaten von Filamenten die Websuche nutzen und die Quelle nennen.
"""


def _tools(web_search: bool):
    tools = []
    for name, t in core.TOOLS.items():
        tools.append({"name": name, "description": t["description"], "input_schema": t["inputSchema"],
                      "eager_input_streaming": True})
    if web_search:
        tools.append({"type": "web_search_20260209", "name": "web_search", "max_uses": 5})
    return tools


def _valid_input(name, args):
    if not isinstance(args, dict):
        return False
    req = core.TOOLS[name]["inputSchema"].get("required", [])
    return all(k in args for k in req)


class Agent:
    def __init__(self, get_settings, get_key, emit):
        self.get_settings = get_settings
        self.get_key = get_key
        self.emit = emit                 # emit(dict) -> UI
        self.messages = []
        self.lock = threading.Lock()
        self._confirm = {}               # id -> (Event, [bool])
        self.busy = False
        self.cancel = False

    def reset(self):
        with self.lock:
            self.messages = []

    def answer_confirm(self, cid, allow):
        if cid in self._confirm:
            ev, box = self._confirm[cid]
            box[0] = bool(allow)
            ev.set()

    def _ask(self, cid, name, args):
        ev, box = threading.Event(), [False]
        self._confirm[cid] = (ev, box)
        self.emit({"type": "confirm", "id": cid, "tool": name, "input": args})
        ev.wait(timeout=600)
        self._confirm.pop(cid, None)
        return box[0]

    def send(self, text, context):
        if self.busy:
            return
        threading.Thread(target=self._run, args=(text, context), daemon=True).start()

    def _client(self):
        key = self.get_key()
        if not key:
            raise RuntimeError("Kein API-Schlüssel hinterlegt. Bitte unter 'Einstellungen' eintragen.")
        return anthropic.Anthropic(api_key=key)

    def _run(self, text, context):
        self.busy = True
        self.cancel = False
        try:
            client = self._client()
            s = self.get_settings()
            model = s.get("model", "claude-opus-5-5")
            ctx = "<kontext>\n" + json.dumps(context, ensure_ascii=False, indent=1) + "\n</kontext>"
            with self.lock:
                self.messages.append({"role": "user", "content": [{"type": "text", "text": ctx},
                                                                  {"type": "text", "text": text}]})
            self.emit({"type": "start"})
            json_retries = 0
            for _turn in range(25):
                if self.cancel:
                    self.emit({"type": "info", "text": "Abgebrochen."})
                    break
                kwargs = dict(model=model, max_tokens=64000,
                              system=[{"type": "text", "text": SYSTEM, "cache_control": {"type": "ephemeral"}}]
                              + ([{"type": "text", "text": "The user has chosen an English interface: always answer in English."}]
                                 if s.get("lang") == "en" else []),
                              tools=_tools(s.get("web_search", True)), messages=self.messages,
                              output_config={"effort": s.get("effort", "medium")},
                              cache_control={"type": "ephemeral"})
                if model in FALLBACK_MODELS:
                    kwargs.update(betas=["server-side-fallback-2026-07-01"], fallbacks="default")
                try:
                    with client.beta.messages.stream(**kwargs) as stream:
                        buf = []
                        for event in stream:
                            if self.cancel:
                                break
                            if event.type == "text":
                                buf.append(event.text)
                                if sum(len(b) for b in buf) > 40:
                                    self.emit({"type": "text", "text": "".join(buf)})
                                    buf = []
                            elif event.type == "content_block_start":
                                cb = event.content_block
                                if cb.type == "server_tool_use":
                                    self.emit({"type": "tool", "name": "web_search", "label": "Websuche"})
                        if buf:
                            self.emit({"type": "text", "text": "".join(buf)})
                        if self.cancel:
                            self.emit({"type": "info", "text": "Abgebrochen."})
                            break
                        response = stream.get_final_message()
                    json_retries = 0
                except ValueError:
                    json_retries += 1
                    if json_retries > 2:
                        raise
                    continue

                self.emit({"type": "usage", "model": response.model,
                           "input": response.usage.input_tokens, "output": response.usage.output_tokens,
                           "cache_read": getattr(response.usage, "cache_read_input_tokens", 0) or 0})
                if response.stop_reason == "pause_turn":
                    with self.lock:
                        self.messages.append({"role": "assistant", "content": response.content})
                    continue
                tool_uses = [b for b in response.content if b.type == "tool_use"]
                with self.lock:
                    self.messages.append({"role": "assistant", "content": response.content})
                if response.stop_reason == "refusal":
                    self.emit({"type": "info", "text": "Claude hat diese Anfrage abgelehnt."})
                    # Leeres Ergebnis für offene tool_use-Bloecke, damit der Verlauf gültig bleibt
                    if tool_uses:
                        with self.lock:
                            self.messages.append({"role": "user", "content": [
                                {"type": "tool_result", "tool_use_id": b.id, "is_error": True,
                                 "content": "abgebrochen"} for b in tool_uses]})
                    break
                if not tool_uses:
                    break
                if response.stop_reason == "max_tokens":
                    with self.lock:
                        self.messages.append({"role": "user", "content": [
                            {"type": "tool_result", "tool_use_id": b.id, "is_error": True,
                             "content": "Eingabe abgeschnitten (max_tokens)"} for b in tool_uses]})
                    self.emit({"type": "info", "text": "Antwort war zu lang und wurde abgebrochen."})
                    break

                results = []
                for b in tool_uses:
                    results.append(self._exec(b))
                with self.lock:
                    self.messages.append({"role": "user", "content": results})
            self.emit({"type": "done"})
        except anthropic.AuthenticationError:
            self.emit({"type": "error", "text": "API-Schlüssel ungültig. Bitte in den Einstellungen prüfen."})
        except anthropic.PermissionDeniedError:
            self.emit({"type": "error", "text": "Der API-Schlüssel hat keine Berechtigung für dieses Modell."})
        except anthropic.RateLimitError:
            self.emit({"type": "error", "text": "Zu viele Anfragen (Rate Limit). Bitte kurz warten."})
        except anthropic.APIConnectionError:
            self.emit({"type": "error", "text": "Keine Verbindung zu Claude. Internet prüfen."})
        except anthropic.APIStatusError as e:
            self.emit({"type": "error", "text": f"API-Fehler {e.status_code}: {getattr(e, 'message', e)}"})
        except Exception as e:  # noqa: BLE001
            self.emit({"type": "error", "text": f"{type(e).__name__}: {e}"})
            # Verlauf konsistent halten: letzte Nutzer-Nachricht ohne Antwort entfernen
        finally:
            self._repair_history()
            self.busy = False

    def _repair_history(self):
        """Nach Fehlern: offene tool_use ohne tool_result beantworten, damit der nächste Request gültig ist."""
        with self.lock:
            if not self.messages:
                return
            last = self.messages[-1]
            if last["role"] == "assistant":
                tus = [b for b in last["content"] if getattr(b, "type", None) == "tool_use"]
                if tus:
                    self.messages.append({"role": "user", "content": [
                        {"type": "tool_result", "tool_use_id": b.id, "is_error": True, "content": "abgebrochen"}
                        for b in tus]})
            elif last["role"] == "user" and all(c.get("type") == "text" for c in last["content"]):
                # unbeantwortete Frage verwerfen
                self.messages.pop()

    def _exec(self, block):
        name, args = block.name, block.input
        if name not in core.TOOLS or not _valid_input(name, args):
            return {"type": "tool_result", "tool_use_id": block.id, "is_error": True,
                    "content": json.dumps({"INVALID_JSON": json.dumps(args, default=str)})}
        if name in WRITE_TOOLS and not self._ask(block.id, name, args):
            self.emit({"type": "tool", "name": name, "label": "abgelehnt"})
            return {"type": "tool_result", "tool_use_id": block.id, "is_error": True,
                    "content": "Der Nutzer hat diese Aktion abgelehnt."}
        self.emit({"type": "tool", "name": name, "label": TOOL_LABELS.get(name, name)})
        try:
            out = core.TOOLS[name]["fn"](args)
            text = json.dumps(out, ensure_ascii=False, default=str)
            if len(text) > 120000:
                text = text[:120000] + "... (gekürzt)"
            if name in WRITE_TOOLS:
                self.emit({"type": "written", "tool": name, "result": out})
            return {"type": "tool_result", "tool_use_id": block.id, "content": text}
        except Exception as e:  # noqa: BLE001
            return {"type": "tool_result", "tool_use_id": block.id, "is_error": True,
                    "content": f"Fehler: {type(e).__name__}: {e}"}


TOOL_LABELS = {
    "bambu_status": "Bambu Studio gelesen",
    "search_presets": "Presets gesucht",
    "get_preset": "Preset gelesen",
    "create_preset": "Preset gespeichert",
    "delete_preset": "Preset entfernt",
    "list_print_files": "Dateien gesucht",
    "analyze_print_file": "Druckdatei analysiert",
    "apply_settings_to_3mf": "3MF-Kopie gespeichert",
}


def test_connection(key, model):
    client = anthropic.Anthropic(api_key=key)
    r = client.messages.create(model=model, max_tokens=64, output_config={"effort": "low"},
                               messages=[{"role": "user", "content": "Antworte nur mit: OK"}])
    return {"ok": True, "model": r.model, "reply": next((b.text for b in r.content if b.type == "text"), "")}
