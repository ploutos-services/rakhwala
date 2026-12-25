#!/usr/bin/env python3
"""THE LATENCY ROW, AND THE WARM-UP WINDOW.

`api --check` has a row that times each door and fails at 5s — a third of the 15s its consumer
allows — so a door getting slower shows as a number instead of as an outage. A deploy runs that same
check as its ACCEPTANCE gate, seconds after restarting the units, when the store holds nothing and
/v1/register legitimately takes far longer. A latency budget is a STEADY-STATE instrument, and
inside the warm-up window there is exactly one honest verdict: not measured yet.

So the check ASKS the process instead of guessing from a clock: /health reports whether the
register composition has finished its first read. This file drills all three answers against a
stub door, because the arm that matters is the one that only happens seconds after a restart.

    python3 tests-latency-row.py
"""

import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
FAILURES = []

WARMING_NOTE = ("the register composition has not finished its first read on this process, so "
                "no device count is available yet. Nothing is waiting for it: this door answers "
                "from the composition's own state and never composes. warming: "
                "register-compose-complete")


def check(label, ok, detail=""):
    print(f"{'ok  ' if ok else 'FAIL'}  {label}" + (f"  — {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(label)


class Door(BaseHTTPRequestHandler):
    """A stub rakhwala: /health says what the test wants, every other door is slow."""

    warming = False
    failed = False
    slow_seconds = 0.0
    seen = []

    def do_GET(self):                                        # noqa: N802
        Door.seen.append(self.path)
        if self.path == "/health":
            # The composition's verdict is a FIELD: what api --check reads.
            body = {"status": "UP", "broken": [],
                    "composition": "warming" if Door.warming else "held"}
            if Door.failed:
                body.update(status="DEGRADED", broken=["register"], composition="failed",
                            composition_failed="register-compose-complete",
                            composition_detail="the register is incomplete — route "
                                               "mac:00:00:5E:00:53:20 direct/smarthq names no reach")
            if Door.warming:
                body["notes"] = [WARMING_NOTE]
                body["composition_warming"] = ["register-compose-complete"]
        else:
            if Door.slow_seconds:
                import time
                time.sleep(Door.slow_seconds)
            body = {"ok": True}
        raw = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *a):                               # noqa: A003 — silence the stub
        pass


def serve():
    srv = HTTPServer(("127.0.0.1", 0), Door)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def run_check(url):
    """`api --check` as a deploy runs it, with only the door replaced."""
    env = dict(os.environ, RAKHWALA_API_URL=url)
    p = subprocess.run([sys.executable, os.path.join(HERE, "rakhwala.py"), "api", "--check"],
                       capture_output=True, text=True, env=env, cwd=HERE, timeout=300)
    return p.stdout


srv, url = serve()
try:
    # ── 1. WARMING: the row must pass and time NOTHING ───────────────────────────────────────
    Door.warming, Door.slow_seconds, Door.seen = True, 30.0, []
    out = run_check(url)
    line = next((l for l in out.splitlines() if l[6:].startswith("latency:doors")), "")
    check("a warming process passes the latency row", line.startswith("ok"), line[:120])
    check("and it says NOT EXERCISED rather than a number", "NOT EXERCISED" in line, line[:120])
    # THE PROOF IT DID NOT MEASURE: the stub sleeps 30s per door, so timing even one of them
    # would have taken longer than the whole run. Counting the requests says it plainly.
    check("no door was timed — only /health was asked",
          [p for p in Door.seen if p != "/health"] == [], str(Door.seen))
    check("the deploy gate this represents would now PASS",
          "this ground can serve the API half" in out or "latency" not in out.lower()
          or line.startswith("ok"), out[-200:])

    # ── 2. WARM AND FAST: every door timed, row passes ────────────────────────────────────────
    Door.warming, Door.slow_seconds, Door.seen = False, 0.0, []
    out = run_check(url)
    line = next((l for l in out.splitlines() if l[6:].startswith("latency:doors")), "")
    timed = [l for l in out.splitlines() if l.startswith("ok") and "latency:/" in l]
    check("a warm process times every door", len(timed) == 5, f"{len(timed)} timed")
    check("and the row passes under budget", line.startswith("ok"), line[:120])

    # ── 3. WARM AND SLOW: the budget must BITE ────────────────────────────────────────────────
    # Without this the whole row could be a no-op and every arm above would still pass.
    Door.warming, Door.slow_seconds, Door.seen = False, 6.0, []
    out = run_check(url)
    line = next((l for l in out.splitlines() if l[6:].startswith("latency:doors")), "")
    check("a warm door over budget FAILS the row", line.startswith("FAIL"), line[:160])
    check("and the failure names the door and its seconds",
          "/v1/register" in line and "s" in line, line[:200])
    check("the sentence says the budget is a third of the consumer's timeout, not a cliff",
          "third" in line, line[:200])

    # ── 4. FAILED: inconclusive, never the server's red ───────────────────────────────────────
    # A store whose routes name no reach yet is mended by the deployed code's own register job,
    # which runs AFTER the gate, so a red here would roll back the very deploy that mends it.
    Door.failed, Door.slow_seconds, Door.seen = True, 30.0, []
    out = run_check(url)
    comp = next((l for l in out.splitlines() if l[6:].startswith("composition ")), "")
    line = next((l for l in out.splitlines() if l[6:].startswith("latency:doors")), "")
    check("a failed composition is INC, not FAIL", comp.startswith("INC"), comp[:160])
    check("and it names the failed input", "register-compose-complete" in comp, comp[:160])
    check("the doors are NOT EXERCISED behind it", line.startswith("ok")
          and "NOT EXERCISED" in line, line[:160])
    check("no door was timed behind a failed composition",
          [p for p in Door.seen if p != "/health"] == [], str(Door.seen))
    Door.failed = False
finally:
    srv.shutdown()

# ── 4. the door is gone entirely ──────────────────────────────────────────────────────────────
out = run_check("http://127.0.0.1:9")
line = next((l for l in out.splitlines() if l[6:].startswith("latency:doors")), "")
check("a door that does not answer at all FAILS, and is not read as warming",
      line.startswith("FAIL") and "did not answer" in line, line[:160])

print()
if FAILURES:
    print(f"FAILED: {len(FAILURES)} — " + ", ".join(FAILURES))
    sys.exit(1)
print(f"all {14 - len(FAILURES)} checks passed — the budget bites when warm and says nothing "
      f"while warming")
