#!/usr/bin/env python3
"""THE POWERVIEW SHADE'S TILT AND JOG, at a stubbed gateway.

The gateway's answers below have a Gen 3 gateway's own shape: "Bath Shade" is capability 1 (Bottom
Up TiltOnClosed) and every other shade capability 0. Nothing reaches a network.

  * `tilt` is read on a capability-1 shade and null on every other, whose gateway reports tilt 0;
  * set_tilt reads the shade first and refuses a shade with no vanes, and an open TiltOnClosed
    shade, by name — before any write;
  * set_tilt on a closed capability-1 shade is PUT /home/shades/positions?ids=<id> {"positions":
    {"tilt": t}}, the number as sent;
  * jog is PUT /home/shades/<id>/motion {"motion": "jog"}; its type verifies nothing;
  * the type, the driver's calls and its carries agree.

    python3 tests-powerview-commands.py
"""

import json
import pathlib
import sys

REPO = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(REPO / "api"))

import act        # noqa: E402
import powerview  # noqa: E402
import register   # noqa: E402
import wire       # noqa: E402

FAILURES = []
ADDR = "192.0.2.72"


def check(label, ok, detail=""):
    print(f"{'ok  ' if ok else 'FAIL'}  {label}" + (f"  — {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(label)


def shade(sid, name, cap, primary, tilt):
    return {"id": sid, "ptName": name, "type": 23 if cap == 1 else 5, "capabilities": cap,
            "positions": {"primary": primary, "secondary": 0, "tilt": tilt, "velocity": 0},
            "batteryStatus": 3, "signalStrength": -60}


class Gateway:
    """A wire that answers GET /home/shades/<id> from its table and keeps every request."""

    def __init__(self, shades, silent=False):
        self.shades = {str(s["id"]): s for s in shades}
        self.silent = silent
        self.sent = []

    def send(self, cls, method, url, *, json=None, query=None, **_):
        self.sent.append({"cls": cls, "method": method, "url": url, "json": json,
                          "query": query})
        if self.silent:
            raise wire.Unanswered(f"timed out after 30s at {url}")
        if method == "GET":
            got = self.shades.get(url.rsplit("/", 1)[1])
            return wire.Answer(200, {}, (json_dumps(got) if got else b"null"), url)
        return wire.Answer(200, {}, json_dumps({"err": 0, "responses": []}), url)


def json_dumps(v):
    return json.dumps(v).encode()


sys.path.insert(0, str(REPO / "tests-fixtures"))
import shipped  # noqa: E402
import register_publish  # noqa: E402
ROWS = (register_publish.declared_corrections() + shipped.shipped_rows())
TYPE = next(c["columns"] for c in ROWS if c.get("match", {}).get("type") == "shade")
DRIVER = dict(next(c["columns"] for c in ROWS if c.get("match", {}).get("driver") == "powerview"),
              driver="powerview")
DRIVER["calls"] = json.loads(DRIVER["calls"])
CALLS = {c["verb"]: c for c in DRIVER["calls"]}
ACTIONS = {a["verb"]: a for a in TYPE["actions"]}

BATH_SHADE = shade(7, "Bath Shade", 1, 0, 0.44)
OPEN_BATH = shade(7, "Bath Shade", 1, 0.5, 0)
DOOR_SHADE = shade(8, "Door Shade", 0, 1, 0)


def http(w, verb, values):
    act._held_or_new = lambda kind, v: w
    return act._http(verb, ADDR, values, spec=CALLS[verb], driver=DRIVER)


print("the read")
check("a capability-1 shade reads its tilt",
      powerview.state_of(200, BATH_SHADE)["tilt"] == 0.44, powerview.state_of(200, BATH_SHADE))
check("a capability-0 shade reads tilt null, not the gateway's 0",
      powerview.state_of(200, DOOR_SHADE)["tilt"] is None, powerview.state_of(200, DOOR_SHADE))
check("a shade with no positions reads tilt null",
      powerview.state_of(200, {"capabilities": 1})["tilt"] is None)

print("\nset_tilt")
w = Gateway([BATH_SHADE])
status, payload = http(w, "set_tilt", {"gateway_id": 7, "tilt": 0.7})
check("the shade is read once before the write, at the read class",
      [(s["cls"], s["method"]) for s in w.sent] == [("read", "GET"), ("write", "PUT")]
      and w.sent[0]["url"] == f"http://{ADDR}/home/shades/7", w.sent)
check("the write is PUT /home/shades/positions?ids=<id> with the tilt as a number",
      w.sent[1]["url"] == f"http://{ADDR}/home/shades/positions"
      and w.sent[1]["query"] == {"ids": 7} and w.sent[1]["json"] == {"positions": {"tilt": 0.7}},
      w.sent[1])
check("the gateway's err 0 is accepted", powerview.accepted(status, payload) == (True, None))

for label, s, reason, words in (
        ("a shade with no vanes", DOOR_SHADE, "driver-cannot", "Door Shade reports capabilities 0"),
        ("an open TiltOnClosed shade", OPEN_BATH, "precondition-unmet", "Bath Shade tilts only "
                                                                         "while closed")):
    w = Gateway([s])
    try:
        http(w, "set_tilt", {"gateway_id": s["id"], "tilt": 0.5})
        check(f"{label} is refused", False, "it was sent")
    except register.Refused as e:
        check(f"{label} is refused {reason}, by its name, before any write",
              e.reason == reason and words in e.detail
              and all(x["method"] == "GET" for x in w.sent), f"{e.reason}: {e.detail} {w.sent}")
w = Gateway([BATH_SHADE], silent=True)
try:
    http(w, "set_tilt", {"gateway_id": 7, "tilt": 0.5})
    check("a silent gateway refuses the tilt", False)
except register.Refused as e:
    check("a silent gateway refuses the tilt unreachable, nothing written",
          e.reason == "unreachable" and len(w.sent) == 1, e.detail)
try:
    register.check_params(ACTIONS["set_tilt"], {"tilt": 1.2})
    check("a tilt above 1 is refused", False)
except register.Refused as e:
    check("a tilt above 1 is refused out-of-range, never clamped", e.reason == "out-of-range")

print("\njog")
w = Gateway([DOOR_SHADE])
status, payload = http(w, "jog", {"gateway_id": 8})
check("jog is PUT /home/shades/<id>/motion {motion: jog}, one write and no read",
      [(s["method"], s["url"], s["json"]) for s in w.sent]
      == [("PUT", f"http://{ADDR}/home/shades/8/motion", {"motion": "jog"})], w.sent)

print("\nthe rows agree")
check("set_tilt verifies tilt from its param", ACTIONS["set_tilt"]["verify"]
      == {"field": "tilt", "expect_from_param": "tilt"})
check("jog verifies nothing", ACTIONS["jog"]["verify"] is None)
check("every shade verb but open and close is a driver call",
      set(ACTIONS) - {"open", "close"} <= set(CALLS), sorted(set(ACTIONS) - set(CALLS)))
check("the type declares tilt, nullable", any(s["field"] == "tilt" and s["nullable"]
                                              for s in TYPE["state"]))
check("the driver carries tilt, and every carried field the read serves",
      "tilt" in DRIVER["carries"]["shade"]
      and set(DRIVER["carries"]["shade"]) == set(powerview.state_of(200, BATH_SHADE)),
      DRIVER["carries"]["shade"])

print(f"\nstatus: {'ok' if not FAILURES else 'FAILED (' + str(len(FAILURES)) + ')'}")
sys.exit(1 if FAILURES else 0)
