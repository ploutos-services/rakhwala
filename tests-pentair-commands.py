#!/usr/bin/env python3
"""THE POOL CONTROLLER'S COMMANDS, GRADED ON A STAND-IN ADAPTER.

The config and status messages are a controller's own bytes, taken from tests-pentair-parse.py
where they are pinned; the stand-in changes the status as each write would and answers each write
with its code + 1 and an empty body, as screenlogicpy expects. Nothing reaches a network.

    python3 tests-pentair-commands.py
"""

import ast
import json
import os
import pathlib
import struct
import sys

sys.path.insert(0, "api")

import act                   # noqa: E402
import entry                 # noqa: E402
import ownership             # noqa: E402
import pentair               # noqa: E402
import register              # noqa: E402
import wire_tcp_screenlogic  # noqa: E402

FAILURES = []
REACH = "lan:cottage:pentair"


def check(label, ok, detail=""):
    print(f"{'ok  ' if ok else 'FAIL'}  {label}" + (f"  — {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(label)


def _pinned(name):
    """A fixture's bytes, read from tests-pentair-parse.py rather than copied."""
    tree = ast.parse(pathlib.Path("tests-pentair-parse.py").read_text())
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == name for t in node.targets):
            return bytes.fromhex(ast.literal_eval(node.value.args[0]))
    raise LookupError(name)


CONFIG = _pinned("CONFIG")
STATUS = _pinned("STATUS")
# Offsets of the status message (pentair._status): the bodies from 20, 24 bytes each; the circuit
# count at 68 and the circuits from 72, 12 bytes each.
BODY_AT, CIRCUITS_AT = 20, 72


class Stand:
    Refused = wire_tcp_screenlogic.Refused

    def __init__(self, refuse=False, chatty=False):
        self.status = bytearray(STATUS)
        self.refuse, self.chatty = refuse, chatty
        self.sent = []

    def ask(self, code, payload, expect):
        self.sent.append((code, payload))
        if code == pentair.CONFIG:
            return CONFIG
        if code == pentair.STATUS:
            return bytes(self.status)
        if self.refuse:
            raise wire_tcp_screenlogic.Refused("bad parameter")
        assert expect == code + 1, (code, expect)
        if code == pentair.BUTTON_PRESS:
            _, cid, on = struct.unpack("<III", payload)
            n = struct.unpack_from("<i", self.status, CIRCUITS_AT - 4)[0]
            for i in range(n):
                at = CIRCUITS_AT + 12 * i
                if struct.unpack_from("<i", self.status, at)[0] == cid:
                    struct.pack_into("<i", self.status, at + 4, on)
        elif code == pentair.SET_HEAT_TEMP:
            _, body, temp = struct.unpack("<III", payload)
            struct.pack_into("<i", self.status, BODY_AT + 24 * body + 12, temp)
        elif code == pentair.SET_HEAT_MODE:
            _, body, mode = struct.unpack("<III", payload)
            struct.pack_into("<i", self.status, BODY_AT + 24 * body + 20, mode)
        return b"\x00\x00\x00\x00" if self.chatty else b""

    def writes(self):
        return [(c, p) for c, p in self.sent if c not in (pentair.CONFIG, pentair.STATUS)]


def own(reaches):
    os.environ["RAKHWALA_ENVIRONMENT"] = "production"
    os.environ["RAKHWALA_OWNS_REACHES"] = json.dumps(reaches)
    os.environ["RAKHWALA_REACH_DIRECTORY"] = "{}"
    ownership.reset()


def refused(label, call, exc, stand=None, says=None):
    try:
        with ownership.reach_of_call(REACH):
            call()
        check(label, False)
    except exc as e:
        check(label, (stand is None or not stand.writes()) and (says is None or says in str(e)),
              f"{e}; writes {stand.writes() if stand else None}")


entry.pin("api")
own([REACH])
before = pentair._status(STATUS)

print("set_circuit")
s = Stand()
with ownership.reach_of_call(REACH):
    out = pentair.set_circuit(s, "Pool Light", True)
check("the circuit's id comes from the controller's own config: Pool Light is 503",
      s.writes() == [(12530, struct.pack("<III", 0, 503, 1))], s.writes())
check("the status read after the write says it is on", out["reads"] is True and out["id"] == 503, out)
with ownership.reach_of_call(REACH):
    out = pentair.set_circuit(s, "Pool Light", False)
check("off sends 0 and reads off", s.writes()[-1][1] == struct.pack("<III", 0, 503, 0)
      and out["reads"] is False, out)
s = Stand()
refused("a circuit the controller does not name is refused, naming the ones it does",
        lambda: pentair.set_circuit(s, "Hot tub", True), pentair.CannotExpress, s, "Pool Light")

print("\nset_heat_temp")
s = Stand()
current = before["bodies"]["pool"]["setpoint_f"]
with ownership.reach_of_call(REACH):
    out = pentair.set_heat_temp(s, "pool", 84)
check("SetHeatTemp is 12528 <III 0, body, F>", s.writes() == [(12528, struct.pack("<III", 0, 0, 84))],
      s.writes())
check("the pool's set point reads back", out["reads"] == 84, out)
with ownership.reach_of_call(REACH):
    out = pentair.set_heat_temp(s, "spa", 100)
check("the spa is body 1 and reads back", s.writes()[-1][1] == struct.pack("<III", 0, 1, 100)
      and out["reads"] == 100, out)
check("the controller's own config gives both bodies 40..104", pentair._ranges(CONFIG)
      == {"pool": (40, 104), "spa": (40, 104)}, pentair._ranges(CONFIG))
s = Stand()
refused("a set point outside the controller's range is refused, not clamped",
        lambda: pentair.set_heat_temp(s, "pool", 105), pentair.CannotExpress, s, "40..104")
refused("a body the controller does not have is refused",
        lambda: pentair.set_heat_temp(s, "hot tub", 80), pentair.CannotExpress, s)

print("\nset_heat_mode")
s = Stand()
with ownership.reach_of_call(REACH):
    out = pentair.set_heat_mode(s, "spa", "heater")
check("SetHeatMode is 12538 <III 0, body, mode>; heater is 3",
      s.writes() == [(12538, struct.pack("<III", 0, 1, 3))], s.writes())
check("the spa's heat mode reads back", out["reads"] == "heater", out)
refused("'unchanged' is a no-op the register does not offer",
        lambda: pentair.set_heat_mode(s, "pool", "unchanged"), pentair.CannotExpress)

print("\nset_color_lights")
s = Stand()
with ownership.reach_of_call(REACH):
    out = pentair.set_color_lights(s, "party")
check("the light command is 12556 <II 0, command>; party is 5",
      s.writes() == [(12556, struct.pack("<II", 0, 5))], s.writes())
check("nothing is read back: the controller pushes colour progress only to a subscriber",
      [c for c, _ in s.sent] == [12556] and "reads" not in out, s.sent)
s = Stand()
refused("a command the controller does not take is refused",
        lambda: pentair.set_color_lights(s, "disco"), pentair.CannotExpress, s)

print("\nthe wire's answers")
s = Stand(chatty=True)
refused("a write answered with a body is a WireError: the controller answers empty",
        lambda: pentair.set_color_lights(s, "all on"), pentair.WireError)

print("\nthe door's dispatch")
s = Stand()
with ownership.reach_of_call(REACH):
    calls = [act._pentair("set_circuit", "x", {"session": s, "circuit": "Spa", "on": True}),
             act._pentair("set_heat_temp", "x", {"session": s, "body": "pool", "temperature_f": current}),
             act._pentair("set_heat_mode", "x", {"session": s, "body": "pool", "mode": "off"}),
             act._pentair("set_color_lights", "x", {"session": s, "mode": "blue"})]
check("act dispatches each verb to its wire call with its params",
      [c for c, _ in s.writes()] == [12530, 12528, 12538, 12556]
      and all(st == 200 for st, _ in calls), s.writes())
try:
    with ownership.reach_of_call(REACH):
        act._pentair("set_heat_temp", "x", {"session": Stand(), "body": "pool", "temperature_f": 120})
    check("a set point the controller cannot hold is refused out-of-range", False)
except register.Refused as e:
    check("a set point the controller cannot hold is refused out-of-range", e.reason == "out-of-range", e.reason)
try:
    with ownership.reach_of_call(REACH):
        act._pentair("set_circuit", "x", {"session": Stand(refuse=True), "circuit": "Spa", "on": True})
    check("the controller's bad-parameter answer to a write is refused device-declined", False)
except register.Refused as e:
    check("the controller's bad-parameter answer to a write is refused device-declined",
          e.reason == "device-declined", e.reason)
try:
    act._pentair("set_pump_speed", "x", {"session": Stand()})
    check("a verb the driver has no call for is refused before any connection", False)
except register.Refused as e:
    check("a verb the driver has no call for is refused before any connection",
          e.reason == "driver-cannot", e.reason)

print("\nthe gate")
own([])
for name, call in (("set_circuit", lambda s: pentair.set_circuit(s, "Pool", True)),
                   ("set_heat_temp", lambda s: pentair.set_heat_temp(s, "pool", 80)),
                   ("set_heat_mode", lambda s: pentair.set_heat_mode(s, "pool", "heater")),
                   ("set_color_lights", lambda s: pentair.set_color_lights(s, "all on"))):
    s = Stand()
    try:
        with ownership.reach_of_call(REACH):
            call(s)
        check(f"{name}, in a process owning no reach, refuses before the wire", False)
    except ownership.NotOwner:
        check(f"{name}, in a process owning no reach, refuses before the wire", not s.sent, s.sent)
own([REACH])

print("\nthe register's rows")
sys.path.insert(0, "tests-fixtures")
import shipped  # noqa: E402
import register_publish  # noqa: E402
rows = (register_publish.declared_corrections() + shipped.shipped_rows())
pool = next(x for x in rows if x["table"] == "haDeviceType" and x.get("door") == "row"
            and x["match"].get("type") == "pool-controller")["columns"]
actions = {a["verb"]: a for a in pool["actions"]}
driver = next(x for x in rows if x["table"] == "haDriver" and x["match"].get("driver") == "pentair")
calls = {c["verb"] for c in json.loads(driver["columns"]["calls"])}
check("the pool controller declares its four commands",
      set(actions) == {"set_circuit", "set_heat_temp", "set_heat_mode", "set_color_lights"}, sorted(actions))
check("the driver row calls every one, with read and identity",
      calls == set(actions) | {"read", "identity"}, sorted(calls))
param = {a: {p["name"]: p for p in actions[a]["params"]} for a in actions}
check("the heat modes and light commands the type offers are the ones the driver sends",
      set(param["set_heat_mode"]["mode"]["range"].split("|")) == set(pentair.HEAT_SET)
      and param["set_color_lights"]["mode"]["range"].split("|") == list(pentair.COLOR))
try:
    register.check_params(actions["set_heat_temp"], {"body": "pool", "temperature_f": 110})
    check("a set point outside 40..104 is refused at the door, not clamped", False)
except register.Refused as e:
    check("a set point outside 40..104 is refused at the door, not clamped", e.reason == "out-of-range", e.reason)

entry.reset()
for k in ("RAKHWALA_ENVIRONMENT", "RAKHWALA_OWNS_REACHES", "RAKHWALA_REACH_DIRECTORY"):
    os.environ.pop(k, None)
ownership.reset()
print(f"\n{'FAILED: ' + str(len(FAILURES)) if FAILURES else 'all passed'}")
sys.exit(1 if FAILURES else 0)
