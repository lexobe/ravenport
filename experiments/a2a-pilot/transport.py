"""The only module the pilot parties share: JSON bodies over local HTTP, with every exchange logged.

A party calls `serve` to answer requests and `request` to make them. Both deal in raw bytes; parsing
and building JSON (and any A2A envelope) is each party's own job. When PILOT_WIRE_LOG names a file,
every exchange is appended to it as one JSON line, so the runner can measure sizes and round trips.
"""

import json
import os
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

_lock = threading.Lock()


def _log(record: dict) -> None:
    path = os.environ.get("PILOT_WIRE_LOG")
    if not path:
        return
    line = json.dumps(record, separators=(",", ":")) + "\n"
    with _lock, open(path, "a", encoding="utf-8") as f:
        f.write(line)


def _text(raw: bytes) -> str:
    return raw.decode("utf-8", errors="replace")


def request(method: str, url: str, body: bytes | None = None, *, sender: str, timeout: float = 30) -> tuple[int, bytes]:
    """Send one HTTP request and return (status, response bytes). Never raises on HTTP error statuses."""
    req = urllib.request.Request(url, data=body, method=method)
    if body is not None:
        req.add_header("Content-Type", "application/json")
    started = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status, raw = resp.status, resp.read()
    except urllib.error.HTTPError as e:
        status, raw = e.code, e.read()
    _log({
        "t": started, "ms": round((time.time() - started) * 1000, 1), "sender": sender, "method": method,
        "url": url, "status": status, "reqBytes": len(body or b""), "respBytes": len(raw),
        "req": _text(body) if body else None, "resp": _text(raw),
    })
    return status, raw


def serve(port: int, handle) -> ThreadingHTTPServer:
    """Answer HTTP on 127.0.0.1:port in a background thread.

    `handle(method, path, body)` returns (status, content_type, body_bytes).
    """

    class Handler(BaseHTTPRequestHandler):
        def _dispatch(self, method: str) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length else b""
            try:
                status, ctype, out = handle(method, self.path, body)
            except Exception as e:  # a party bug must not kill the server thread
                status, ctype, out = 500, "application/json", json.dumps({"error": repr(e)}).encode()
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def do_GET(self):
            self._dispatch("GET")

        def do_POST(self):
            self._dispatch("POST")

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
