#!/usr/bin/env python3
"""THE FIREPLACE'S SETPOINT AND SECONDARY HEAT, GRADED ON A STAND-IN WIRE: set_temperature on DP 14
within the device's own 67..86 F, set_heater on DP 107 and DP 108 together, and the read's
`setpoint_f` and `secondary_heat`, served only where their data points are.

The data points below are the ones a fireplace answers. The wire is a stand-in that keeps what was
sent; nothing reaches a network.

    python3 tests-tuya-commands.py
"""
import json
import os
import sys

sys.path.insert(0, "api")

import act        # noqa: E402
import entry      # noqa: E402
import ownership  # noqa: E402
import register   # noqa: E402
import tuya       # noqa: E402
import wire       # noqa: E402

FAILURES = []
KEY = b"0123456789abcdef"
GW = "suite-fireplace"
ADDR = "192.0.2.26"
REACH = "lan:cottage:tuya"
FIREPLACE = {"1": False, "101": "6", "102": "1", "103": "2", "104": "9", "105": "3", "107": False,
             "108": False, "13": "f", "14": 68, "15": 70, "2": 20, "3": 21, "5": "0"}
PLUG = {"1": True, "18": 120, "19": 98, "20": 1199, "38": "memory"}


def check(label, ok, detail=""):
    print(f"{'ok  ' if ok else 'FAIL'}  {label}" + (f"  — {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(label)


class Stand:
    """A Tuya device that answers a DP_QUERY with its dps and applies a CONTROL's dps."""

    def __init__(self, dps):
        self.dps = dict(dps)
        self.sent = []
        self.secrets = wire.Secrets()

    def talk(self, cls, address, key, cmd, obj, version="3.3"):
        self.sent.append((cls, cmd, json.loads(json.dumps(obj))))
        if cmd == tuya.CONTROL:
            self.dps.update(obj["dps"])
            return {}
        return {"dps": dict(self.dps)}


os.environ["RAKHWALA_ENVIRONMENT"] = "production"
os.environ["RAKHWALA_OWNS_REACHES"] = json.dumps([REACH])
os.environ["RAKHWALA_REACH_DIRECTORY"] = "{}"
ownership.reset()
entry.pin("api")


def controls(w):
    return [o["dps"] for cls, cmd, o in w.sent if cmd == tuya.CONTROL]


print("the read")
got = tuya.status(Stand(FIREPLACE), ADDR, KEY, GW)
check("the fireplace reads setpoint_f from DP 14 and secondary_heat from DP 107 and DP 108",
      got["setpoint_f"] == 68 and got["secondary_heat"] is False and got["on"] is False
      and got["dps"] == FIREPLACE, got)
got = tuya.status(Stand(dict(FIREPLACE, **{"107": True})), ADDR, KEY, GW)
check("secondary_heat is null when the two elements differ", got["secondary_heat"] is None, got)
got = tuya.status(Stand(PLUG), ADDR, KEY, GW)
check("the plug, with no DP 14 and no DP 107, still reads on and dps alone",
      set(got) == {"on", "dps"}, sorted(got))

print("\nset_temperature")
w = Stand(FIREPLACE)
with ownership.reach_of_call(REACH):
    status, payload = act._tuya("set_temperature", ADDR,
                                {"key": KEY, "gw_id": GW, "fahrenheit": 72, "session": w})
check("one CONTROL writing DP 14 alone", controls(w) == [{"14": 72}] and status == 200, w.sent)
check("the read then serves setpoint_f 72", tuya.status(w, ADDR, KEY, GW)["setpoint_f"] == 72)
for bad in (66, 87, 72.5, True):
    w = Stand(FIREPLACE)
    try:
        with ownership.reach_of_call(REACH):
            act._tuya("set_temperature", ADDR, {"key": KEY, "gw_id": GW, "fahrenheit": bad,
                                                "session": w})
        check(f"{bad!r} F is refused, never clamped", False)
    except register.Refused as e:
        check(f"{bad!r} F is refused out-of-range before the wire, never clamped",
              e.reason == "out-of-range" and not w.sent, (e.reason, w.sent))

print("\nset_heater")
w = Stand(FIREPLACE)
with ownership.reach_of_call(REACH):
    act._tuya("set_heater", ADDR, {"key": KEY, "gw_id": GW, "on": True, "session": w})
check("one CONTROL writing DP 107 and DP 108 together",
      controls(w) == [{"107": True, "108": True}], w.sent)
check("the read then serves secondary_heat true", tuya.status(w, ADDR, KEY, GW)["secondary_heat"] is True)
with ownership.reach_of_call(REACH):
    act._tuya("set_heater", ADDR, {"key": KEY, "gw_id": GW, "on": False, "session": w})
check("off writes both false", controls(w)[-1] == {"107": False, "108": False}, w.sent)

print("\nthe gate")
os.environ["RAKHWALA_OWNS_REACHES"] = json.dumps(["cloud:eero"])
ownership.reset()
for verb, values in (("set_temperature", {"fahrenheit": 70}), ("set_heater", {"on": True})):
    w = Stand(FIREPLACE)
    try:
        with ownership.reach_of_call(REACH):
            act._tuya(verb, ADDR, dict(values, key=KEY, gw_id=GW, session=w))
        check(f"{verb} is gated: a process that does not own {REACH} writes nothing", False)
    except Exception as e:                                       # noqa: BLE001
        check(f"{verb} is gated: a process that does not own {REACH} writes nothing",
              not controls(w), f"{type(e).__name__}: {e}")
os.environ["RAKHWALA_OWNS_REACHES"] = json.dumps([REACH])
ownership.reset()

print("\nthe register's rows")
import register_publish  # noqa: E402
sys.path.insert(0, "tests-fixtures")
import shipped  # noqa: E402
decl = register_publish.declared_corrections() + shipped.shipped_rows()
t = next(c for c in decl if c["table"] == "haDeviceType" and (c.get("match") or {}).get("type") == "fireplace")
acts = {a["verb"]: a for a in t["columns"]["actions"]}
fields = {f["field"] for f in t["columns"]["state"]}
check("the fireplace type takes set_temperature 67..86 F verified on setpoint_f",
      acts.get("set_temperature", {}).get("params", [{}])[0].get("range") == "67..86"
      and acts["set_temperature"]["verify"] == {"field": "setpoint_f", "expect_from_param": "fahrenheit"},
      acts.get("set_temperature"))
check("the fireplace type takes set_heater(on) verified on secondary_heat",
      acts.get("set_heater", {}).get("verify") == {"field": "secondary_heat", "expect_from_param": "on"},
      acts.get("set_heater"))
check("no flame verb and no generic set_dp: DP 101..105 carry no stated meaning",
      not any("flame" in v or v == "set_dp" for v in acts), sorted(acts))
d = next(c for c in decl if c["table"] == "haDriver" and (c.get("match") or {}).get("driver") == "tuya")
calls = {c["verb"]: c for c in json.loads(d["columns"]["calls"])}
check("the tuya driver calls set_temperature on DP 14 and set_heater on DP 107 and 108",
      calls.get("set_temperature", {}).get("body", {}).get("dps") == {"14": "{fahrenheit}"}
      and calls.get("set_heater", {}).get("body", {}).get("dps") == {"107": "{on}", "108": "{on}"},
      sorted(calls))
carried = set(d["columns"]["carries"]["fireplace"])
check("the driver carries the two verify fields, and the type declares them",
      {"setpoint_f", "secondary_heat"} <= carried and carried <= fields, carried)
check("the plug's carries are unchanged", d["columns"]["carries"]["plug"] == ["on", "dps"])

print(f"\nstatus: {'ok' if not FAILURES else 'FAILED (' + str(len(FAILURES)) + ')'}")
sys.exit(1 if FAILURES else 0)
