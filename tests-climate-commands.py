#!/usr/bin/env python3
"""THE CLIMATE COMMANDS.

The GREE mini-splits' fan, swing, light, turbo and quiet; the Nexia thermostat's set_and_hold,
release and set_fan; the TCC thermostats' set_fan. Each wire is a stand-in that keeps what was
sent and answers in the shape the device answers; nothing reaches a network.

    python3 tests-climate-commands.py
"""

import copy
import json
import os
import sys

sys.path.insert(0, "api")

import act          # noqa: E402
import entry        # noqa: E402
import gree         # noqa: E402
import nexia        # noqa: E402
import ownership    # noqa: E402
import register     # noqa: E402
import tcc          # noqa: E402
import wire         # noqa: E402

FAILURES = []


def check(label, ok, detail=""):
    print(f"{'ok  ' if ok else 'FAIL'}  {label}" + (f"  — {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(label)


def refused(fn, *args):
    """The refusal's reason (register.Refused) or exception class name, or None when it ran."""
    try:
        fn(*args)
    except register.Refused as e:
        return e.reason
    except Exception as e:                                       # noqa: BLE001
        return type(e).__name__
    return None


os.environ["RAKHWALA_ENVIRONMENT"] = "production"
os.environ["RAKHWALA_OWNS_REACHES"] = json.dumps(["lan:cottage:gree", "cloud:nexia", "cloud:tcc"])
os.environ["RAKHWALA_REACH_DIRECTORY"] = "{}"
ownership.reset()
entry.pin("api")


# ── GREE ──────────────────────────────────────────────────────────────────────────────────────
print("gree")
# A unit's answer, one value per column the read asks for.
UNIT = dict(zip(gree.COLUMNS, [1, 1, 24, 0, 64, 0, 0, 1, 0, 0]))


class Gree:
    def __init__(self):
        self.sent = []
        self.secrets = wire.Secrets()

    def talk(self, cls, address, key, pack):
        self.sent.append((cls, pack))
        if pack["t"] == "status":
            return {"cols": pack["cols"], "dat": [UNIT[c] for c in pack["cols"]]}
        return {"t": "res", "opt": pack["opt"], "p": pack["p"], "r": 200}


st = gree.status(Gree(), "unit", b"k" * 16, "AA")
check("the read asks for Tur and Quiet and serves turbo and quiet",
      {"Tur", "Quiet"} <= set(gree.COLUMNS) and st["turbo"] == 0 and st["quiet"] == 0, st)

V = {"key": b"k" * 16, "mac": "00:00:5E:00:53:10"}
for verb, values, opt, p in (("set_fan", {"speed": 3}, ["WdSpd"], [3]),
                             ("set_fan", {"speed": 0}, ["WdSpd"], [0]),
                             ("set_swing", {"vertical": 11}, ["SwUpDn"], [11]),
                             ("set_light", {"on": False}, ["Lig"], [0]),
                             ("set_turbo", {"on": True}, ["Tur"], [1]),
                             ("set_quiet", {"on": True}, ["Quiet"], [1])):
    w = Gree()
    with ownership.reach_of_call("lan:cottage:gree"):
        status, _ = act._gree(verb, "unit", dict(V, session=w, **values))
    check(f"{verb} {values} writes {opt}={p} in one exchange and the unit's r is the status",
          status == 200 and w.sent == [("write", {"opt": opt, "p": p, "t": "cmd",
                                                  "mac": V["mac"]})], w.sent)

for verb, values in (("set_fan", {"speed": 6}), ("set_fan", {"speed": -1}),
                     ("set_fan", {"speed": True}), ("set_fan", {"speed": "3"}),
                     ("set_swing", {"vertical": 12}), ("set_light", {"on": 1}),
                     ("set_turbo", {"on": "true"}), ("set_quiet", {"on": None})):
    w = Gree()
    with ownership.reach_of_call("lan:cottage:gree"):
        why = refused(act._gree, verb, "unit", dict(V, session=w, **values))
    check(f"{verb} {values} is refused out-of-range before the wire, never clamped",
          why == "out-of-range" and not w.sent, (why, w.sent))

w = Gree()
check("a GREE write outside the owner of the reach is refused by the gate in command()",
      refused(gree.command, w, "unit", b"k" * 16, "AA", gree.fan(2)) == "NotOwner" and not w.sent)


# ── NEXIA ─────────────────────────────────────────────────────────────────────────────────────
print("\nnexia")
H = "https://www.mynexia.com/mobile"


def options(name, *values):
    return [{"id": name, "label": name, "value": name, "header": True}] + [
        {"value": v, "label": v} for v in values]


# A zone's features in the shape the account serves them, trimmed to what is read.
ITEM = {"id": 1000001, "features": [
    {"name": "thermostat", "temperature": 75, "setpoint_delta": 4, "setpoint_increment": 1.0,
     "setpoint_heat_min": 55, "setpoint_heat_max": 90, "setpoint_cool_min": 60,
     "setpoint_cool_max": 99, "setpoint_heat": 65, "setpoint_cool": 77,
     "system_status": "System Idle", "operating_state": "idle",
     "actions": {"set_heat_setpoint": {"href": f"{H}/xxl_zones/1/setpoints"},
                 "set_cool_setpoint": {"href": f"{H}/xxl_zones/1/setpoints"}}},
    {"name": "thermostat_mode", "value": "AUTO",
     "options": options("thermostat_mode", "AUTO", "COOL", "HEAT", "OFF"),
     "actions": {"update_thermostat_mode": {"method": "POST", "href": f"{H}/xxl_zones/1/zone_mode"}}},
    {"name": "thermostat_run_mode", "value": "run_schedule",
     "options": options("thermostat_run_mode", "permanent_hold", "run_schedule")
     + [{"id": "info_text", "label": "x", "value": "info_text", "info": True}],
     "actions": {"update_thermostat_run_mode": {"method": "POST",
                                                "href": f"{H}/xxl_zones/1/run_mode"}}},
    {"name": "thermostat_fan_mode", "value": "auto",
     "options": options("thermostat_fan_mode", "auto", "on", "circulate"),
     "actions": {"update_thermostat_fan_mode": {"method": "POST",
                                                "href": f"{H}/xxl_thermostats/1000001/fan_mode"}}},
]}


def item(mode="AUTO", run="run_schedule", drop=None):
    it = copy.deepcopy(ITEM)
    for f in it["features"]:
        if f["name"] == "thermostat_mode":
            f["value"] = mode
        if f["name"] == "thermostat_run_mode":
            f["value"] = run
        if drop and f["name"] == drop[0]:
            f["actions"].pop(drop[1])
    return it


class Cloud:
    def __init__(self, status=200):
        self.sent = []
        self.status = status
        self.secrets = wire.Secrets()

    def safe(self, s):
        return s

    def send(self, cls, method, url, json=None, **_):
        self.sent.append((cls, method, url.replace(H, ""), json))
        return wire.Answer(self.status, {}, b'{"success": true}', url)


def nexia_act(verb, it, **values):
    w = Cloud()
    with ownership.reach_of_call("cloud:nexia"):
        try:
            act._nexia(verb, None, dict(values, session=w, gateway_id="1000001", row=it))
            return None, w.sent
        except register.Refused as e:
            return e.reason, w.sent


st = nexia.state_of(item())
check("auto: no setpoint, the schedule runs, the fan mode and the modes the zone offers are read",
      st["setpoint"] is None and st["permanent_hold"] is False and st["fan_mode"] == "auto"
      and st["fan_modes"] == ["auto", "on", "circulate"], st)
st = nexia.state_of(item("COOL", "permanent_hold"))
check("cool under a permanent hold: the setpoint is the cool one and the hold is read",
      st["setpoint"] == 77 and st["permanent_hold"] is True, st)

why, sent = nexia_act("set_fan", item(), mode="on")
check("set_fan posts the value to the zone's own fan action, one request",
      why is None and sent == [("write", "POST", "/xxl_thermostats/1000001/fan_mode",
                                {"value": "on"})], (why, sent))
why, sent = nexia_act("set_fan", item(), mode="follow_schedule")
check("a fan mode the zone does not offer is refused out-of-range before the wire",
      why == "out-of-range" and not sent, (why, sent))

why, sent = nexia_act("set_and_hold", item("COOL"), temperature=76)
check("set_and_hold in cool: the permanent hold first, then both setpoints with heat as read",
      why is None and sent == [("write", "POST", "/xxl_zones/1/run_mode", {"value": "permanent_hold"}),
                               ("write", "POST", "/xxl_zones/1/setpoints", {"heat": 65, "cool": 76})],
      (why, sent))
why, sent = nexia_act("set_and_hold", item("HEAT", "permanent_hold"), temperature=70)
check("set_and_hold under a hold already: only the setpoints, cool as read",
      why is None and sent == [("write", "POST", "/xxl_zones/1/setpoints", {"heat": 70, "cool": 77})],
      (why, sent))
for mode, temp, want, what in (("AUTO", 70, "driver-cannot", "auto has no setpoint"),
                               ("OFF", 70, "driver-cannot", "off has no setpoint"),
                               ("COOL", 59, "out-of-range", "below the cool bound 60"),
                               ("COOL", 100, "out-of-range", "above the cool bound 99"),
                               ("HEAT", 74, "out-of-range", "inside the 4F gap to cool 77"),
                               ("COOL", 68, "out-of-range", "inside the 4F gap to heat 65")):
    why, sent = nexia_act("set_and_hold", item(mode), temperature=temp)
    check(f"set_and_hold {temp} in {mode.lower()} is refused {want}: {what}; nothing is sent",
          why == want and not sent, (why, sent))
why, sent = nexia_act("set_and_hold", item("COOL", drop=("thermostat", "set_cool_setpoint")),
                      temperature=76)
check("an action the zone is not offering refuses the whole act unreachable before the hold",
      why == "unreachable" and not sent, (why, sent))

why, sent = nexia_act("release", item("COOL", "permanent_hold"))
check("release posts run_schedule to the zone's run-mode action",
      why is None and sent == [("write", "POST", "/xxl_zones/1/run_mode", {"value": "run_schedule"})],
      (why, sent))

w = Cloud()
check("a Nexia write outside the owner of the reach is refused by the gate",
      refused(nexia.set_fan, w, item(), "on") == "NotOwner" and not w.sent)


# ── TCC ───────────────────────────────────────────────────────────────────────────────────────
print("\ntcc")
FAN = {"fanMode": 0, "fanModeAutoAllowed": True, "fanModeOnAllowed": True,
       "fanModeCirculateAllowed": True, "fanModeFollowScheduleAllowed": False,
       "fanIsRunning": False}
UI = {"SystemSwitchPosition": 1, "StatusCool": 2, "StatusHeat": 2, "CoolSetpoint": 78.0,
      "HeatSetpoint": 55.0, "DispTemperature": 58.0, "HeatLowerSetptLimit": 40,
      "HeatUpperSetptLimit": 90, "CoolLowerSetptLimit": 50, "CoolUpperSetptLimit": 99}


class Portal:
    def __init__(self, fan=FAN):
        self.sent = []
        self.fan = fan

    def credentials(self, user, password):
        pass

    def exchange(self, cls, method, url, json_body=None, **_):
        self.sent.append((cls, method, url.rsplit("/portal", 1)[-1], json_body))
        if "CheckDataSession" in url:
            latest = {"uiData": UI}
            if self.fan is not None:
                latest["fanData"] = self.fan
            return {"latestData": latest, "deviceLive": True, "communicationLost": False}
        return {"success": 1}


c = tcc.TCC("u", "p", Portal())
f = tcc.fields(c, "2000001")
check("the read serves the fan mode and the modes fanData allows, in the register's words",
      f["fan_mode"] == "auto" and f["fan_modes"] == ["auto", "on", "circulate"], f)
f2 = tcc.fields(tcc.TCC("u", "p", Portal(fan=None)), "2000001")
check("no fanData reads both null, never a guessed auto",
      f2["fan_mode"] is None and f2["fan_modes"] is None, f2)

p = Portal()
c = tcc.TCC("u", "p", p)
with ownership.reach_of_call("cloud:tcc"):
    status, _ = act._tcc("set_fan", None, {"session": c, "gateway_id": "2000001", "mode": "circulate",
                                           act._DOOR_READING: f})
body = p.sent[-1][3]
check("set_fan submits FanMode as the portal's index and nothing else set",
      status == 200 and len(p.sent) == 1 and body["FanMode"] == 2
      and all(v is None for k, v in body.items() if k not in ("DeviceID", "FanMode")), p.sent)
for mode, reading, want in (("follow_schedule", f, "out-of-range"),
                            ("on", dict(f, fan_modes=None), "stale-precondition"),
                            ("on", None, "stale-precondition")):
    p = Portal()
    with ownership.reach_of_call("cloud:tcc"):
        why = refused(act._tcc, "set_fan", None, {"session": tcc.TCC("u", "p", p),
                                                  "gateway_id": "2000001", "mode": mode,
                                                  act._DOOR_READING: reading})
    check(f"set_fan {mode} with offered {(reading or {}).get('fan_modes')} is refused {want} "
          f"before the wire", why == want and not p.sent, (why, p.sent))


# ── the register's rows ───────────────────────────────────────────────────────────────────────
print("\nthe register's rows")
sys.path.insert(0, "tests-fixtures")
import shipped  # noqa: E402
import register_publish  # noqa: E402
rows = (register_publish.declared_corrections() + shipped.shipped_rows())


def row(table, key, value):
    return next(r["columns"] for r in rows if r["table"] == table and r.get("door") == "row"
                and r["match"].get(key) == value)


hvac = row("haDeviceType", "type", "hvac-minisplit")
thermo = row("haDeviceType", "type", "thermostat")
for drv, typ, verbs in (("gree", hvac, ["set_fan", "set_swing", "set_light", "set_turbo",
                                        "set_quiet"]),
                        ("nexia", thermo, ["set_and_hold", "release", "set_fan"]),
                        ("https-tcc", thermo, ["set_fan"])):
    d = row("haDriver", "driver", drv)
    calls = {c["verb"] for c in json.loads(d["calls"])}
    actions = {a["verb"]: a for a in typ["actions"]}
    state = {s["field"] for s in typ["state"]}
    carried = set(next(iter(d["carries"].values())))
    check(f"{drv}: every new verb is a type action and a driver call",
          all(v in actions and v in calls for v in verbs), sorted(calls))
    fields = {e["field"] for v in verbs for e in act.verify_entries(actions[v])}
    check(f"{drv}: every verify field is declared on the type and carried by the driver",
          fields <= state and fields <= carried, sorted(fields - carried))
fan = {a["verb"]: a for a in thermo["actions"]}["set_fan"]["params"][0]["range"].split("|")
check("the thermostat's set_fan is declared once, its range covering both vendors' words",
      [a["verb"] for a in thermo["actions"]].count("set_fan") == 1
      and set(nexia.fan_modes_of(ITEM)) <= set(fan) and set(tcc.TCC.FAN) <= set(fan), fan)

print()
if FAILURES:
    print(f"{len(FAILURES)} FAILED")
    sys.exit(1)
print("all passed")
