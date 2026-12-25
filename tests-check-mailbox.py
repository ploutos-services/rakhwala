#!/usr/bin/env python3
"""`api --check`'s mailbox row grades a mailbox that did not answer INCONCLUSIVE.

A deploy that takes this check as its acceptance rolls back on rc 1 and keeps rc 3, and a vendor
that did not answer is rc 3 everywhere in the check. Through the real `rakhwala.py api --check`,
with the mailbox's token door a loopback server:

  * the token door closing the connection: INC, never FAIL
  * the token door answering 503: INC
  * the token door answering 400 — Google refusing the credential: FAIL

    python3 tests-check-mailbox.py
"""
import http.server
import json
import os
import pathlib
import socket
import subprocess
import sys
import threading

REPO = pathlib.Path(__file__).resolve().parent
FAILED = []


def check(label, ok, detail=""):
    print(f"{'ok  ' if ok else 'FAIL'}  {label}" + (f"\n          {detail}" if detail and not ok
                                                    else ""))
    if not ok:
        FAILED.append(label)


STATUS = {"code": 503}


class Token(http.server.BaseHTTPRequestHandler):
    def do_POST(self):                                           # noqa: N802
        self.rfile.read(int(self.headers.get("content-length") or 0))
        self.send_response(STATUS["code"])
        self.send_header("content-type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"error": "suite"}')

    def log_message(self, *a):
        pass


srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Token)
threading.Thread(target=srv.serve_forever, daemon=True).start()
closed = socket.socket()
closed.bind(("127.0.0.1", 0))
dead_port = closed.getsockname()[1]
closed.close()


def mailbox_line(token_uri):
    blob = json.dumps({"client_id": "cid", "client_secret": "suite-secret",  # pragma: allowlist secret
                       "refresh_token": "suite-rt", "token_uri": token_uri})  # pragma: allowlist secret
    env = dict(os.environ, ADC_OTP_GMAIL_JSON=blob)
    p = subprocess.run([sys.executable, str(REPO / "rakhwala.py"), "api", "--check"],
                       capture_output=True, text=True, timeout=180, cwd=str(REPO), env=env)
    lines = [ln for ln in p.stdout.splitlines() if " adc:mailbox " in ln + " "]
    return (lines[0] if lines else ""), p.stdout


line, out = mailbox_line(f"http://127.0.0.1:{dead_port}/token")
check("a token door that does not answer is INC, never FAIL", line.startswith("INC "),
      line or out[-300:])
STATUS["code"] = 503
line, out = mailbox_line(f"http://127.0.0.1:{srv.server_port}/token")
check("a token door answering 503 is INC", line.startswith("INC "), line or out[-300:])
STATUS["code"] = 400
line, out = mailbox_line(f"http://127.0.0.1:{srv.server_port}/token")
check("a token door answering 400 — the credential refused — is FAIL", line.startswith("FAIL"),
      line or out[-300:])
srv.shutdown()

print("\nstatus:", "ok" if not FAILED else "FAILED")
sys.exit(1 if FAILED else 0)
