"""The loop's reads.

  * RETRY IS THE WIRE'S, NOT THE LOOP'S: a loop read that fails is sent once — the loop re-sends
    nothing; a read the wire names the session lost drops the held session, its cause carried to
    the reach, and the NEXT cycle signs in; an unanswered read keeps the session
  * a routed gateway's own row is answered by the reach's members read and is never read as a
    device: it has no output id, so such a read would fail every cycle

    python3 tests-loop-reads.py
"""
import pathlib
import sys

REPO = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(REPO / "api"))

import calls
import exchanges
import listings
import owner
import reaches
import readings
import refusals

FAILED = []


def check(label, ok, detail=""):
    print(f"{'ok  ' if ok else 'FAIL'}  {label}" + (f"\n          {detail}" if detail and not ok
                                                    else ""))
    if not ok:
        FAILED.append(label)


# ── a failed read is the cycle's; the wire names what it costs the session ───────────────────
def failing(cost):
    def read(*a):
        made.append(r.session)
        e = refusals.Refused("unreachable", f"the suite's {cost}")
        e.cost = cost
        raise e
    return read


r = reaches.Reach("lan:cottage:suite-pool", None)
held = object()
r.session = held
r.held_session = lambda sign_in, values: r.session
made = []
try:
    exchanges._on_reach(r, failing("unanswered"))
except refusals.Refused:
    pass
check("an unanswered loop read is sent once — the loop re-sends nothing", len(made) == 1,
      str(made))
check("  ...and it keeps the held session", r.session is held and r.drop_cause is None)
made.clear()
try:
    exchanges._on_reach(r, failing("session-lost"))
except refusals.Refused:
    pass
check("a read the wire names the session lost is sent once", len(made) == 1, str(made))
check("  ...drops the held session, its cause carried to the reach",
      r.session is None and r.drop_cause == "session-lost", str(r.drop_cause))
r.session = held
made.clear()
try:
    exchanges._on_reach(r, failing("locked-out"))
except refusals.Refused:
    pass
check("a locked-out read drops the session too, named", r.session is None
      and r.drop_cause == "locked-out", str(r.drop_cause))
src = (REPO / "api" / "owner.py").read_text()
check("no loop retry remains in the owner", "_loop_read" not in src)

# ── a routed gateway's own row is answered by the members read ────────────────────────────────
import compose
import gateway_members
import register

gw = {"key": "mac:suite-repeater", "name": "Suite repeater", "type": "lighting-gateway",
      "routes": [{"kind": "direct", "driver": "lutron-ra2", "reach": "lan:cottage:suite"}]}
out = {"key": "lutron:1", "name": "Suite zone", "type": "lighting-processor",
       "routes": [{"kind": "direct", "driver": "lutron-ra2", "reach": "lan:cottage:suite",
                   "gateway_id": 1}]}
read_keys = []
real = (gateway_members.members_templates, gateway_members.read_members, compose.devices_partial,
        register.drivers, readings._state, calls._address, listings._type_fields, owner._meta,
        owner._period, register._sweep_rows)
register._sweep_rows = dict
gateway_members.members_templates = lambda overlay=None: {"lan:cottage:suite": "lutron_output"}
gateway_members.read_members = lambda tmpl, overlay=None: {"outputs": [1]}
compose.devices_partial = lambda **k: ([gw, out], [])
register.drivers = lambda: [{"driver": "lutron-ra2", "wire": "telnet-lutron", "calls": []}]
readings._state = lambda driver, address, device, route=None: (
    read_keys.append(device["key"]) or {"level": 50})
calls._address = lambda driver, device, route: "192.0.2.9"
listings._type_fields = lambda t: ({"members": {}, "clock": {}} if t == "lighting-gateway"
                                else {"level": {}})
owner._meta = lambda *a, **k: None
owner._period = lambda key, devs: 60
try:
    rt = reaches.Runtime(["lan:cottage:suite"], owner.cycle)
    rr = rt.get("lan:cottage:suite")
    answered = owner.cycle(rr)
finally:
    (gateway_members.members_templates, gateway_members.read_members, compose.devices_partial,
     register.drivers, readings._state, calls._address, listings._type_fields, owner._meta,
     owner._period, register._sweep_rows) = real
check("a routed gateway's own row is never read as a device", read_keys == ["lutron:1"],
      str(read_keys))
check("  ...the reach answers, its gateway answered by the members read",
      answered is True and "mac:suite-repeater" in rr.last_answered, f"{answered}")

print("\nstatus:", "ok" if not FAILED else "FAILED")
sys.exit(1 if FAILED else 0)
