"""HTTP front for the offline-first notes app.

The central server (sync.CentralServer) plus a tiny notes API the web UI uses
through the same sync exchange: the browser keeps a localStore mirror with
per-note base lamports, edits offline freely, and flushes via /api/sync.

Run:  python server.py            (port 8050, or $PORT)
Test: python -m unittest discover -s tests -v
"""

import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from sync import CentralServer

ROOT = Path(__file__).resolve().parent
STATIC_DIR = ROOT / "static"
SERVER = CentralServer(ROOT / "server_state.json")


class QuietServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def handle_error(self, request, client_address):
        pass


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "OfflineNotes/1.0"

    def log_message(self, fmt, *args):
        pass

    def _send_json(self, status, payload):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, path: Path, content_type: str):
        if not path.exists():
            self._send_json(404, {"error": "not found"})
            return
        body = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        try:
            value = json.loads(self.rfile.read(length).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return None
        return value if isinstance(value, dict) else None

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/api/notes":
            self._send_json(200, {"notes": SERVER.list_visible(),
                                  "all": list(SERVER.notes.values())})
        elif path == "/api/health":
            self._send_json(200, {"ok": True, "notes": len(SERVER.notes)})
        elif path in ("/", "/index.html"):
            self._send_file(STATIC_DIR / "index.html", "text/html; charset=utf-8")
        elif path == "/app.js":
            self._send_file(STATIC_DIR / "app.js", "text/javascript; charset=utf-8")
        elif path == "/style.css":
            self._send_file(STATIC_DIR / "style.css", "text/css; charset=utf-8")
        else:
            self._send_json(404, {"error": "not found"})

    def do_POST(self):
        path = urlparse(self.path).path
        if path != "/api/sync":
            self._send_json(404, {"error": "not found"})
            return
        payload = self._body()
        if payload is None or "notes" not in payload:
            self._send_json(400, {"error": "expected {device_id, notes, bases}"})
            return
        result = SERVER.exchange(payload)
        # The browser client tracks its own bases (localStorage mirror), so
        # echo them back merged with the server's view for convenience.
        self._send_json(200, result)


def make_server(port: int) -> QuietServer:
    return QuietServer(("127.0.0.1", port), Handler)


def main():
    port = int(os.environ.get("PORT", "8050"))
    server = make_server(port)
    print(f"Offline Notes sync server on http://127.0.0.1:{port}  (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nbye")


if __name__ == "__main__":
    main()
