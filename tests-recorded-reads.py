#!/usr/bin/env python3
"""THE READ PATH, GRADED FROM A RECORDING — no vendor account, no network.

The far end of a non-owner's read is the FRONT's door, and the replayer below stands a recording up
as that door. The recording the vendors' own shapes arrive in is `record`'s two halves, graded by
tests-recordings.py; this file keeps the replayer, which builds its own recording.

A test handed a dict somebody typed grades that person's idea of what a vendor says. The shapes that
matter are the others: a shade whose battery is null because the gateway cannot hear it, a panel in
a state the code has no branch for. Those can be captured only where the vendor is, and they can be
replayed anywhere, because the read path's far end is an HTTP door.

THE REPLAYER, against a recording this file builds: it stands the recording up as the front's
door, drives rakhwala's REAL read entrypoints at it, and watches the vendor function to prove it
is never called. That needs nothing but Python and is what makes the approach true rather than
intended.

    python3 tests-recorded-reads.py
"""

import json
import os
import pathlib
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer

sys.path.insert(0, "api")

import act          # noqa: E402
import register     # noqa: E402

HERE = pathlib.Path(__file__).resolve().parent
FAILURES = []
VENDOR_CALLS = []


def check(label, ok, detail=""):
    print(f"{'ok  ' if ok else 'FAIL'}  {label}" + (f"  — {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(label)


# ═══ 1 · THE REPLAYER ═════════════════════════════════════════════════════════════════════════
#
# A recording of three devices, in the shape the verb writes: one that answered, one that
# refused where it was taken, one more to prove the server is keyed and not returning the first
# row it has. The readings are the composed shape `state_of` returns, because that is what the
# broker serves and what a caller downstream consumes.
SAMPLE = {
    "recorded_at": "2030-01-01T12:00:00+00:00",
    "through": "front",
    "devices": 3,
    "answered": 2,
    "readings": [
        {"key": "mac:00:00:5e:00:53:01", "name": "Hall Shade", "type": "shade", "house": "COTTAGE",
         "driver": "powerview", "ok": True,
         "reading": {"device": "Hall Shade", "type": "shade",
                     "route": {"kind": "direct", "driver": "powerview"},
                     # THE SHAPE THAT MATTERS: the gateway cannot hear this shade, so it serves
                     # nulls rather than an error, and a reader that treats null as 0 reports a
                     # flat battery on a charged one.
                     "state": {"position": None, "battery": None, "signal": None},
                     "staleness": {"position": "last report", "battery": "last report"}}},
        {"key": "lutron:01", "name": "Zone 01", "type": "lighting-processor", "house": "CABIN",
         "driver": "lutron", "ok": True,
         "reading": {"device": "Zone 01", "type": "lighting-processor",
                     "route": {"kind": "direct", "driver": "lutron"},
                     "state": {"level": 0.5}, "staleness": {"level": "live"}}},
        {"key": "adc:panel", "name": "Panel", "type": "security-panel", "house": "CABIN",
         "driver": "adc", "ok": False,
         "refused": {"reason": "vendor-unreachable", "detail": "the cloud did not answer"}},
    ],
}
BY_KEY = {r["key"]: r for r in SAMPLE["readings"]}
BY_NAME = {r["name"]: r for r in SAMPLE["readings"]}


class Replay(BaseHTTPRequestHandler):
    """The recording, stood up as the front's door the read path speaks to."""

    served = []

    def do_GET(self):                                            # noqa: N802
        Replay.served.append(self.path)
        path = urllib.parse.unquote(self.path)
        if path == "/v1/register/partial":
            return self._json(200, {"devices": [{k: r.get(k) for k in ("key", "name", "type",
                                                                      "house")}
                                                for r in SAMPLE["readings"]], "lost": []})
        row = None
        if path.startswith("/v1/state/by-key/"):
            row = BY_KEY.get(path[len("/v1/state/by-key/"):])
        if row is None:
            return self._json(404, {"detail": "that device is not in this recording"})
        if not row.get("ok"):
            # A RECORDED REFUSAL IS REPLAYED AS A REFUSAL. Serving it as a reading would turn
            # the one honest thing in the file into a lie that passes.
            return self._json(502, {"detail": row["refused"]["detail"],
                                    "reason": row["refused"]["reason"]})
        return self._json(200, row["reading"])

    def _json(self, code, body):
        raw = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *a):                                   # noqa: A003
        pass


srv = HTTPServer(("127.0.0.1", 0), Replay)
threading.Thread(target=srv.serve_forever, daemon=True).start()

real_state_of = act.state_of
real_find = register.find_device


def witness_state_of(device):
    """THE VENDOR, WATCHED. Nothing in this file may reach it; if it does, the file says so."""
    VENDOR_CALLS.append((device or {}).get("key"))
    return {"device": "from the vendor"}


act.state_of = witness_state_of
register.find_device = lambda name: {"key": "unused", "name": name}

import front  # noqa: E402

os.environ["RAKHWALA_FRONT_URL"] = f"http://127.0.0.1:{srv.server_address[1]}"

try:
    # ── every recorded device replays through the real entrypoint ─────────────────────────────
    for row in SAMPLE["readings"]:
        if not row.get("ok"):
            continue
        got = front.state(row["key"])
        check(f"{row['name']}: the recorded reading comes back through the front's state(key)",
              got == row["reading"], str(got)[:120])

    # THE NULLS SURVIVE THE ROUND TRIP. A reading that loses them on the way is the defect this
    # whole approach exists to catch, and a hand-written mock would never have carried them.
    shade = front.state("mac:00:00:5e:00:53:01")["state"]
    check("a shade nothing can hear replays as null, not as zero",
          shade["battery"] is None and shade["position"] is None, str(shade))

    check("the roster replays as the front's partial pair",
          sorted(d["key"] for d in front.partial()[0]) == sorted(BY_KEY))

    # ── a recorded refusal stays a refusal ────────────────────────────────────────────────────
    try:
        front.state("adc:panel")
        verdict = "served a reading"
    except front.Refused as e:
        verdict = e.status
    check("a device that refused when it was recorded refuses on replay", verdict == 502,
          str(verdict))

    # ── a device the recording does not hold is NOT invented ──────────────────────────────────
    try:
        front.state("mac:no:such:device")
        verdict = "served a reading"
    except front.Refused as e:
        verdict = e.status
    check("a device outside the recording refuses rather than being made up", verdict == 404,
          str(verdict))

    # ── THE POINT OF ALL OF IT ────────────────────────────────────────────────────────────────
    check("no vendor was contacted by any of the above", VENDOR_CALLS == [],
          f"vendor calls: {VENDOR_CALLS}")

finally:
    act.state_of = real_state_of
    register.find_device = real_find
    os.environ.pop("RAKHWALA_FRONT_URL", None)
    srv.shutdown()

print()
if FAILURES:
    print(f"FAILED: {len(FAILURES)} — " + ", ".join(FAILURES))
    sys.exit(1)
print("the read path is graded from a recording — no vendor account, no network")
