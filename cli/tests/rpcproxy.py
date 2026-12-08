"""A JSON-RPC proxy in front of anvil that can lose replies or requests, to give the CLI unknown outcomes."""

import json
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Proxy:
    def __init__(self, upstream: str):
        self.upstream, self.rules, self.down, self.seen = upstream, [], False, []
        proxy = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                method = json.loads(body)["method"]
                proxy.seen.append(method)
                rule = proxy._take(method)
                if proxy.down and rule is None:
                    self.close_connection = True
                    return
                if rule is None or rule["forward"]:
                    req = urllib.request.Request(proxy.upstream, data=body, headers={"Content-Type": "application/json"})
                    with urllib.request.urlopen(req, timeout=30) as resp:
                        reply = resp.read()
                if rule is not None:
                    proxy.down = rule["then_down"]
                    if rule["hang"]:
                        time.sleep(rule["hang"])
                    self.close_connection = True
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(reply)))
                self.end_headers()
                self.wfile.write(reply)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def lose(self, method: str, *, forward: bool, hang: float = 0, then_down: bool = False) -> None:
        """Lose the reply to the next call of `method`. With forward=False the request never reaches anvil either.
        hang keeps the connection open that many seconds before closing it; then_down drops every later call."""
        self.rules.append({"method": method, "forward": forward, "hang": hang, "then_down": then_down})

    def _take(self, method: str):
        for rule in self.rules:
            if rule["method"] == method:
                self.rules.remove(rule)
                return rule
        return None

    def close(self) -> None:
        self.server.shutdown()
