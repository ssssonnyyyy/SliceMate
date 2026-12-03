"""Nur fuer Entwicklung: stellt die App-API per HTTP bereit, um die Oberflaeche im Browser zu testen."""
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bambu-mcp"))
import bottle  # noqa: E402

import app as appmod  # noqa: E402

api = appmod.Api()
events = []
api._emit = lambda e: events.append(e)
api._agent.emit = api._emit
UI = Path(__file__).resolve().parent / "ui" / "index.html"
SHIM = """<script>
window.pywebview = { api: new Proxy({}, { get: (_, m) => async (...args) => {
  const r = await fetch('/api/' + m, { method: 'POST', body: JSON.stringify(args) }); const j = await r.json();
  if (j.error) throw j.error; return j.result; } }) };
setInterval(async () => { const r = await fetch('/events'); for (const e of await r.json()) window.onChat && window.onChat(e); }, 300);
window.addEventListener('DOMContentLoaded', () => window.dispatchEvent(new Event('pywebviewready')));
</script>"""


@bottle.route("/")
def index():
    return UI.read_text(encoding="utf-8").replace("<head>", "<head>" + SHIM, 1)


@bottle.post("/api/<m>")
def call(m):
    args = json.loads(bottle.request.body.read() or b"[]")
    if m == "choose_file":
        # Kein Dateidialog im Browser: Pfad über die Umgebungsvariable DEVSERVER_FILE vorgeben
        return {"result": os.environ.get("DEVSERVER_FILE")}
    try:
        return {"result": json.loads(json.dumps(getattr(api, m)(*args), default=str))}
    except Exception as e:  # noqa: BLE001
        return {"error": f"{type(e).__name__}: {e}"}


@bottle.post("/__dump/<name>")
def dump(name):
    import os
    d = Path(os.environ.get("DEVDUMP_DIR") or ".")
    (d / (name.replace("/", "_") + ".json")).write_bytes(bottle.request.body.read())
    return {"ok": True}


@bottle.route("/events")
def ev():
    out = list(events)
    events.clear()
    bottle.response.content_type = "application/json"
    return json.dumps(out, default=str)


if __name__ == "__main__":
    from socketserver import ThreadingMixIn
    from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

    class TServer(ThreadingMixIn, WSGIServer):
        daemon_threads = True

    class QuietHandler(WSGIRequestHandler):
        def log_message(self, *a):
            pass

    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8765
    print(f"devserver on {port}", flush=True)
    make_server("127.0.0.1", port, bottle.default_app(), server_class=TServer, handler_class=QuietHandler).serve_forever()
