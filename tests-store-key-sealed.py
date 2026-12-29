#!/usr/bin/env python3
"""The store's key travels over https, or stays on this machine; and it is not carried to where a redirect points.

    python3 tests-store-key-sealed.py
"""
import http.server
import os
import pathlib
import sys
import threading

REPO = pathlib.Path(__file__).resolve().parent
sys.path[:0] = [str(REPO / "api"), str(REPO / "tests-fixtures")]

import environment
import keep_wire
from verdicts import FAILED, check

os.environ["KHAJANA_KEY_JOBS"] = "made-up"      # pragma: allowlist secret
environment.store_world_verdict = lambda: (True, "")      # the world is another test's
got = []


class Store(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        got.append((self.path, self.headers.get("X-Khajana-Key")))
        away = self.path == "/moved"
        self.send_response(302 if away else 200)
        if away:
            self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/elsewhere")
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, *a):
        pass


server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Store)
threading.Thread(target=server.serve_forever, daemon=True).start()


def ask(url, path="/v1/x"):
    os.environ["KHAJANA_URL"] = url
    try:
        return keep_wire.ask("GET", path)
    except keep_wire.KeepError as e:
        return e


here = f"http://127.0.0.1:{server.server_port}"
check("a store on this machine is asked, with the key", ask(here) == {} and got == [("/v1/x", "made-up")], got)
for url in ("http://192.0.2.7", "http://127.0.0.1.example.org", "http://127.0.0.1@192.0.2.7", "ftp://127.0.0.1", "store.example.org", "https://"):
    said = ask(url)
    check(f"{url} is refused before anything is sent", isinstance(said, keep_wire.NotConfigured) and "nowhere else" in str(said), repr(said))
check("an https address is one it may go to", keep_wire.sealed("https://store.example.org"))
got.clear()
said = ask(here, "/moved")
check("a redirect is an answer and is not followed", isinstance(said, keep_wire.Away) and [p for p, _ in got] == ["/moved"], f"{said!r} {got}")

print("\nstatus:", "ok" if not FAILED else "FAILED")
sys.exit(1 if FAILED else 0)
