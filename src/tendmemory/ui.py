"""Read-only, loopback-only explorer. No file serving from the store.

The origin checks protect against other websites in the browser. A process
on this machine can read the same data, so run only on a trusted machine.
No action here counts as a person check.
"""
from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources

from . import explorer
from .store import Store, StoreError, unsafe_id, valid_id

_HOST = "127.0.0.1"
_ASSETS = {
    "/": ("index.html", "text/html"),
    "/index.html": ("index.html", "text/html"),
    "/app.js": ("app.js", "text/javascript"),
    "/style.css": ("style.css", "text/css"),
}
_CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; "
        "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; "
        "base-uri 'none'; form-action 'none'")


class _Handler(BaseHTTPRequestHandler):
    timeout = 10

    def handle(self):
        try:
            super().handle()
        except ConnectionError:
            # Closing a tab can cancel an in-flight check.
            pass

    def log_message(self, *args):
        # A request line can contain a private record ID.
        pass

    def _reply(self, status, kind, body):
        self.send_response(status)
        self.send_header("Content-Type", kind + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", _CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Cross-Origin-Opener-Policy", "same-origin")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_error(self, code, message=None, explain=None):
        # Never reflect a request, a path, or the text of a store exception.
        self._reply(code, "text/plain", self.responses[code][0].encode("ascii"))

    def do_GET(self):
        host = f"{_HOST}:{self.server.server_port}"
        if (self.headers.get_all("Host") != [host]
                or self.headers.get_all("Origin", []) not in ([], ["http://" + host])
                or self.headers.get("Sec-Fetch-Site", "none") not in ("none", "same-origin")):
            return self.send_error(403)

        if self.path in _ASSETS:
            name, kind = _ASSETS[self.path]
            try:
                data = resources.files("tendmemory").joinpath("web", name).read_bytes()
            except OSError:
                return self.send_error(500)
            return self._reply(200, kind, data)

        if not self.path.startswith("/api/"):
            return self.send_error(404)
        # Requires a preflight cross-origin. We never grant CORS permission.
        if self.headers.get_all("X-Tendmem") != ["1"]:
            return self.send_error(403)
        try:
            if self.path == "/api/snapshot":
                payload = explorer.snapshot(self.server.store)
            elif self.path.startswith("/api/history/"):
                rid = self.path.removeprefix("/api/history/")
                if not valid_id(rid) or unsafe_id(rid):
                    return self.send_error(404)
                payload = explorer.timeline(self.server.store, rid)
            else:
                return self.send_error(404)
            data = json.dumps(payload, allow_nan=False).encode("utf-8")
        except explorer.RecordUnavailable:
            return self.send_error(404)
        except Exception:
            # The service boundary must keep malformed store data out of
            # tracebacks and error pages, including serialization failures.
            return self.send_error(500)
        self._reply(200, "application/json", data)


class _Server(ThreadingHTTPServer):
    def __init__(self, store: Store, port: int):
        if not 0 <= port <= 65535:
            raise StoreError("choose a port from 0 to 65535 (0 chooses a free port)")
        self.store = store
        super().__init__((_HOST, port), _Handler)


def serve(store: Store, port: int = 0) -> int:
    """Print the chosen URL and serve until Ctrl-C."""
    try:
        server = _Server(store, port)
    except OSError as exc:
        raise StoreError(f"cannot start the local explorer on {_HOST}: {exc}") from exc
    with server:
        print(f"Read-only explorer at http://{_HOST}:{server.server_port}/", flush=True)
        print("Press Ctrl-C to stop.", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0
