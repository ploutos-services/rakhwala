#!/usr/bin/env python3
"""EVERY LAMP OF ONE HUE BRIDGE OFF, at a stubbed bridge. Nothing reaches a network.

  * lights_off reads the lamps, then sends one PUT /groups/0/action {"on": false}, to that bridge;
  * a bridge that also holds a plug is refused by name, and nothing is written;
  * a bridge on a reach this server does not own is never written;
  * lamps_on counts the lamps the bridge can hear; a lamp it cannot hear is counted apart, and
    its remembered "on" does not fail the check;
  * a lamp still lit after the command reads verified: false;
  * the reading after the command renews every lamp's own, and the loop's reading serves the count.

    python3 tests-hue-all-off.py
"""

import json
import os
import pathlib
import sys
import types

REPO = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(REPO / "api"))

REACH, OTHER = "lan:cottage:hue", "lan:cabin:hue"
os.environ["RAKHWALA_ENVIRONMENT"] = "production"
os.environ["RAKHWALA_OWNS_REACHES"] = json.dumps([REACH])
os.environ["RAKHWALA_REACH_DIRECTORY"] = "{}"

import act        # noqa: E402
import entry      # noqa: E402
import hue        # noqa: E402
import owner      # noqa: E402
import ownership  # noqa: E402
import register   # noqa: E402
import register_store  # noqa: E402
import wire       # noqa: E402

ownership.reset()
entry.pin("api")
FAILURES = []
ADDR, KEY = "192.0.2.53", "suite-" + "key"


def check(label, ok, detail=""):
    print(f"{'ok  ' if ok else 'FAIL'}  {label}" + (f"  — {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(label)


def lamp(name, on, reachable=True, kind="Extended color light"):
    return {"name": name, "type": kind, "state": {"on": on, "bri": 254, "reachable": reachable}}


class Bridge:
    """A bridge: GET /lights and /groups from its table; group 0 switches what it can hear, but for `stuck`."""

    def __init__(self, lights, stuck=(), refuses=False):
        self.lights, self.stuck, self.refuses = lights, stuck, refuses
        self.sent, self.secrets = [], wire.Secrets()

    def send(self, cls, method, url, *, json=None, **_):
        self.sent.append((cls, method, url, json))
        if self.refuses:
            body = [{"error": {"type": 1, "address": "/", "description": "unauthorized user"}}]
        elif method == "PUT":
            for i, l in self.lights.items():
                if l["state"]["reachable"] and i not in self.stuck:
                    l["state"]["on"] = json["on"]
            body = [{"success": {"/groups/0/action/on": json["on"]}}]
        else:
            body = {} if url.endswith("/groups") else self.lights
        return wire.Answer(200, {}, dumps(body), url)

    def puts(self):
        return [s for s in self.sent if s[1] == "PUT"]


def dumps(v):
    return json.dumps(v).encode()


def house():
    return {"1": lamp("Porch", True), "2": lamp("Hall", False), "3": lamp("Cellar", True, reachable=False)}


SHIPPED = register_store.shipped()
register.drivers = lambda *a, **k: register_store.drivers(rows=SHIPPED)
register.device_types = lambda *a, **k: register_store.device_types(rows=SHIPPED)
DRIVER = next(d for d in register.drivers() if d["driver"] == "hue")
TYPE = next(t for t in register.device_types() if t["type"] == "hue-bridge")
ACTION = next(a for a in TYPE["actions"] if a["verb"] == "lights_off")
ROUTE = {"kind": "direct", "driver": "hue", "address": ADDR, "auth_env": "HUE_KEY_SUITE", "reach": REACH}
DEVICE = {"key": "mac:02:00:00:00:00:01", "name": "Cottage bridge", "type": "hue-bridge", "controllable": True,
          "ids": {"gateway_id": None}, "network": {}, "routes": [ROUTE]}
register.hue_key = lambda env: KEY


def send(bridge, reach=REACH):
    return act._call(DRIVER, "lights_off", ADDR, {"key": KEY, "light_id": None, "session": bridge}, reach=reach)


print("the command")
b = Bridge(house())
status, payload = send(b)
check("the lamps are read, then one PUT to the bridge's group of everything",
      [(s[1], s[2].split(KEY)[1], s[3]) for s in b.sent]
      == [("GET", "/lights", None), ("PUT", "/groups/0/action", {"on": False})], b.sent)
check("the bridge's answer is accepted", act._accepted("hue", status, payload) == (True, None), payload)
check("every request goes to that one bridge", all(s[2].startswith(f"http://{ADDR}/") for s in b.sent), b.sent)

for kind in ("On/Off plug-in unit", "Smart plug"):
    b = Bridge({**house(), "9": lamp("Freezer", True, kind=kind)})
    try:
        send(b)
        check(f"a bridge that holds a plug ({kind}) is refused", False)
    except register.Refused as e:
        check(f"a bridge that holds a plug ({kind}) is refused, by its name, and nothing is written",
              e.reason == "driver-cannot" and "Freezer" in e.detail and KEY not in e.detail and not b.puts(), e.detail)

b = Bridge(house(), refuses=True)
try:
    send(b)
    check("a bridge that refuses the key is refused", False)
except register.Refused as e:
    check("a bridge that refuses the key is refused, and nothing is written",
          e.reason == "unreachable" and not b.puts(), e.detail)

b = Bridge(house())
try:
    send(b, reach=OTHER)
    check("another server's bridge is not written", False)
except Exception as e:                                           # noqa: BLE001 — any refusal, graded below
    check("another server's bridge is not written", not b.puts(), f"{type(e).__name__}: {e}")

print("\nthe count")
value = {"lights": house(), "room_of": {}}
check("a lamp the bridge cannot hear is counted apart, never as lit",
      hue.lamps_of(value) == {"lamps_on": 1, "lamps_unreachable": 1}, hue.lamps_of(value))

print("\nthe check after it")
plan = {"device": DEVICE, "values": {}, "action": ACTION, "route": ROUTE, "reach": REACH,
        "verify_list": act.verify_entries(ACTION)}
for stuck, want in (((), True), (("1",), False)):
    b = Bridge(house(), stuck=stuck)
    send(b)
    live = hue.lamps_of({"lights": b.lights})
    got = act.verify(plan, {"accepted": True}, (live, None))
    check(f"verified is {want} when {len(stuck)} lamp(s) that can be heard stay lit", got["verified"] is want, got)

print("\nwhat is held")
lamps = [{"key": f"hue:{i}", "type": "light", "ids": {"gateway_id": i}, "routes": [ROUTE]} for i in ("1", "2", "3")]
register.devices_partial = lambda *a, **k: ([DEVICE, *lamps], {})
register.members_templates = lambda *a, **k: {REACH: "suite"}
b = Bridge(house())
register.read_members = lambda tmpl, overlay=None: hue.members(b, ADDR, KEY)
reach = types.SimpleNamespace(key=REACH, members=None, members_error=None, readings={}, last_answered={},
                              session=None, recorder=None, held_session=None, exchange=lambda run: run(),
                              note_until=lambda e: None)
owner._take_members(reach, "suite")
owner._gateway_from_members(reach, DEVICE)
asked = len(b.sent)
check("the loop's members reading serves the count, with no request of its own",
      reach.readings[(DEVICE["key"], "hue")]["state"] == {"lamps_on": 1, "lamps_unreachable": 1} and asked == 2, asked)
reach.readings[("hue:1", "hue")] = {"state": {"on": True}}
send(b)
live, refused = owner._verify_sync(reach, plan)
check("the check after the command reads none lit", (live, refused) == ({"lamps_on": 0, "lamps_unreachable": 1}, None),
      (live, refused))
check("each lamp of the bridge is served as it is now", [reach.readings[(l["key"], "hue")]["state"]["on"] for l in lamps]
      == [False, False, True] and reach.readings[("hue:3", "hue")]["state"]["reachable"] is False, reach.readings)


def silent(tmpl, overlay=None):
    raise register.Unreachable("no answer")


register.read_members = silent
live, refused = owner._verify_sync(reach, plan)
got = act.verify(plan, {"accepted": True, "verified": None}, (live, refused))
check("a bridge silent at the check leaves the command accepted and not checked",
      got["accepted"] is True and got["verified"] is None and "unreachable" in got["verify_error"], got)

print(f"\n{len(FAILURES)} failure(s)")
sys.exit(1 if FAILURES else 0)
