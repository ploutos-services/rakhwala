"""The devices that say "look at me".

A device calls when its own reading says so: a fault it reports, a battery it says is low, a wash that
is done. Nothing is asked of a device for this. The answer is made from the readings already held, so
it costs no vendor a call and is as new as they are.

A CALL IS NEVER A GUESS. A reading that is absent, or older than its field allows, calls nothing: "not
known" is not "in need". A gateway that does not answer is named once, beside the devices, and not
once for each device behind it. A lamp that does not answer calls nothing: it is off at the wall.

THE UPS AND THE SHADES ARE JUDGED BY THEIR OWN RULES (logic/ups.py, logic/shades.py), so this list and
#alerts cannot differ about them. This sends nothing and alerts nobody.
"""
import datetime
import importlib
import typing

from logic import memory, settings


# A HOME THAT DOES NOT RUN A RULE says nothing of it in rules.json, and has no such device to judge.
# A rule the file half tells stops this program, by name.
def _rule(name: str) -> typing.Any:
    try:
        return importlib.import_module(f"logic.{name}")
    except settings.NoSuchRule:   # this home has no such rule
        return None


shades, ups = _rule("shades"), _rule("ups")

BATTERY_FLOOR = 20      # percent, for a device that reports its battery in percent

UPS_SAYS = {
    "on-battery": "The power is out here: it is running on its battery.",
    "low-battery": "Its battery is nearly empty.",
    "not-online": "It is not on mains power and not on battery.",
    "alarm": "Its own alarm is on.",
    "charge": "Its battery is low although the power is on.",
    "runtime": "It has only minutes of battery left.",
    "health": "It says its battery is not healthy.",
    "disagree": "Its two readings disagree about the power.",
}
SHADE_SAYS = {"low-battery": "Its battery is low.",
              "no-contact": "Its gateway cannot reach it."}


def _value(cells: dict[str, dict[str, typing.Any]], field: str) -> typing.Any:
    """(value, as_of) of a reading that may be judged; (None, None) for one absent or too old."""
    cell = (cells or {}).get(field)
    non_act, _why = memory.grade(cell)
    return (None, None) if non_act or cell is None else (cell.get("value"), cell.get("as_of"))


def _call(code: str, says: str, as_of: typing.Any, detail: str | None = None) -> dict[str, typing.Any]:
    return {"code": code, "says": says, "detail": detail, "as_of": as_of}


def _ups(key: str, cells: dict[str, dict[str, typing.Any]]) -> list[dict[str, str]]:
    judge = next((u[3] for u in (ups.UNITS if ups else ()) if u[0] == key), None)
    if judge is None:
        return []
    # A reading that is not there is this list's "not known"; the rule itself tells it in #alerts.
    at = (cells.get("status") or {}).get("as_of")
    return [_call(c, UPS_SAYS[c], at, said) for c, said in judge(cells)[1] if c in UPS_SAYS]


def _shade(key: str, cells: dict[str, dict[str, typing.Any]]) -> list[dict[str, str]]:
    if shades is None:
        return []
    word, cls, said = shades.classify(cells)
    return [_call(cls, SHADE_SAYS[cls], (cells.get("position") or {}).get("as_of"), said)] \
        if word == "BAD" else []


def _coffee(key: str, cells: dict[str, dict[str, typing.Any]]) -> list[dict[str, typing.Any]]:
    got, at = _value(cells, "signals")
    got = got if isinstance(got, dict) else {}
    return ([_call("fault", "It reports a fault.", at)] if got.get("failure") is True else []) + \
        ([_call("message", "It has a message on its display.", at)] if got.get("info") is True
         else [])


def _charger(key: str, cells: dict[str, dict[str, typing.Any]]) -> list[dict[str, str]]:
    got, at = _value(cells, "alerts")
    return [_call("fault", "It reports a fault.", at, ", ".join(str(x) for x in got))] \
        if isinstance(got, list) and got else []


def _eero(key: str, cells: dict[str, dict[str, typing.Any]]) -> list[dict[str, typing.Any]]:
    online, at = _value(cells, "online")
    if online is False:
        return [_call("offline", "It is offline.", at)]
    status, at = _value(cells, "status")
    return [_call("status", "Its light is not green.", at, str(status))] \
        if status not in (None, "green") else []


def _laundry(key: str, cells: dict[str, dict[str, typing.Any]]) -> list[dict[str, typing.Any]]:
    got, at = _value(cells, "run_state")
    if got == "ERROR":
        return [_call("fault", "It stopped with an error.", at)]
    return [_call("finished", "It is done and can be emptied.", at)] if got == "END" else []


def _oven(key: str, cells: dict[str, dict[str, typing.Any]]) -> list[dict[str, str]]:
    got, at = _value(cells, "online")
    return [_call("offline", "It is offline.", at, str(got))] if got not in (None, "ONLINE") else []


def _pool(key: str, cells: dict[str, dict[str, typing.Any]]) -> list[dict[str, str]]:
    got, at = _value(cells, "alarm")
    return [_call("fault", "It reports an alarm.", at, str(got))] if got else []


def _thermostat(key: str, cells: dict[str, dict[str, typing.Any]]) -> list[dict[str, typing.Any]]:
    got, at = _value(cells, "reachable")
    return [_call("offline", "Its maker's service cannot reach it.", at)] if got is False else []


def _doorbell(key: str, cells: dict[str, dict[str, typing.Any]]) -> list[dict[str, typing.Any]]:
    connected, at = _value(cells, "connected")
    out = [_call("offline", "It is offline.", at)] if connected is False else []
    pct, at = _value(cells, "battery_pct")
    if isinstance(pct, (int, float)) and not isinstance(pct, bool) and pct < BATTERY_FLOOR:
        out.append(_call("low-battery", "Its battery is low.", at, f"{pct:g}%"))
    return out


# The register's device type -> (what judges it, every code it can give).
WATCHES = {
    "ups": (_ups, sorted(UPS_SAYS)),
    "shade": (_shade, sorted(SHADE_SAYS)),
    "coffee-machine": (_coffee, ["fault", "message"]),
    "ev-charger": (_charger, ["fault"]),
    "mesh-node": (_eero, ["offline", "status"]),
    "laundry": (_laundry, ["fault", "finished"]),
    "oven": (_oven, ["offline"]),
    "pool-controller": (_pool, ["fault"]),
    "thermostat": (_thermostat, ["offline"]),
    "doorbell": (_doorbell, ["low-battery", "offline"]),
}


def calls(rows: typing.Any, state: dict[str, typing.Any]) -> dict[str, typing.Any]:
    """The answer, from the register's rows and a keyless `state()`. Pure: it reads no clock but the
    readings' age and asks nobody."""
    readings, devices = (state or {}).get("readings") or {}, []
    for d in rows:
        judge = WATCHES.get(d.get("type"))
        cells = readings.get(d.get("key"))
        reasons = judge[0](d["key"], cells) if judge and cells else []
        if reasons:
            devices.append({"key": d["key"], "name": d.get("name"), "house": d.get("house"),
                            "room": d.get("room"), "type": d.get("type"), "reasons": reasons})
    devices.sort(key=lambda d: (d["house"] or "", d["name"] or "", d["key"]))
    return {"generated_at": datetime.datetime.now(datetime.UTC).isoformat(
                timespec="seconds"),
            "devices": devices,
            "gateways": [{"family": u.get("family"), "reason": u.get("reason"),
                          "types": u.get("types") or []} for u in (state or {}).get("lost") or []],
            "another_servers": (state or {}).get("another_servers") or [],
            "watches": {t: codes for t, (_f, codes) in sorted(WATCHES.items())}}
