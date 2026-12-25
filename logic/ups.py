"""`ups` — a home's UPS, read as a HOUSE fact.

    rakhwala.py ups            one run: read its units at the door, judge, record a change
    rakhwala.py ups --watch    a process of its own: a run every hour (logic/process.py)
    rakhwala.py ups --check    read the units at the door; print cells and constants

WHY THE HOUSE WATCHES A UPS. In a home office a UPS backs a ROOM, not a rack — its runtime is shared
with whatever else is plugged in there. A fact about the house.

THE UNITS ARE REGISTER DEVICES ON LAN REACHES, read through one of two arrangements: a unit composed
from two routes — NUT over USB (`tcp-nut`: status, charge, alarm) and the WattBox in front of it
(`telnet-wattbox`: runtime, battery health, mains lost) — or a unit that an upsd on its own host
serves alone (`tcp-nut-runtime`: status, charge, runtime, alarm).
The rule reads them by keyless `state()` at its instance's door and opens nothing.

UPS_UNIT_KEYS names the units this server judges, by register key: each server its own homes' units. One server that owns both names both.

EVERY FAILING CONDITION, NEVER THE FIRST ONE: one subject per UPS, and within it every
reason, so a mains failure while an alarm stands is not invisible. NO DATA IS RED, NEVER GREEN. The
a unit's two doors witness each other: the WattBox is fed from the wall and the USB reader sits behind
the UPS, so a disagreement about mains is its own reason.

A ROW ON CHANGE, A SEND EVERY RUN: the change key is the verdict word and the set of
its reasons' classes, numbers dropped. An unchanged subject gets no row; its send is the retry, and
Alertmanager says a BAD once and its resolution once.
"""
import os

from logic import alert
from logic import door
from logic import memory
from logic import process
from logic import settings

# It commands nothing, so it acts on no reach.
RULE = memory.Rule("ups", converges=True, every_seconds=3600, offset_seconds=24 * 60)

SAID = settings.of("ups", "units", "charge_floor_percent", "runtime_floor_minutes")
CHARGE_FLOOR = SAID["charge_floor_percent"]
RUNTIME_FLOOR = SAID["runtime_floor_minutes"]

# WHICH DOOR CARRIES WHICH FIELD (the drivers' `carries`): a field with no reading is that
# door's `no-data`.
TWO_DOORS = {"status": "tcp-nut", "charge_percent": "tcp-nut", "alarm": "tcp-nut",
             "runtime_minutes": "telnet-wattbox", "battery_health": "telnet-wattbox",
             "mains_lost": "telnet-wattbox"}
ONE_DOOR = {"status": "tcp-nut-runtime", "charge_percent": "tcp-nut-runtime",
            "runtime_minutes": "tcp-nut-runtime", "alarm": "tcp-nut-runtime"}

CLASSES = ("not-online", "on-battery", "low-battery", "alarm", "charge", "runtime", "health",
           "disagree", "no-data:tcp-nut", "no-data:telnet-wattbox", "no-data:tcp-nut-runtime")


def _value(cell):
    """A cell's value where it is a reading the rule may decide on, else the door is dark."""
    non_act, _why = memory.grade(cell)
    return (False, None) if non_act else (True, (cell or {}).get("value"))


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def judge_two_doors(cells):
    """(word, [(class, sentence)], [note]) for a unit read over USB and through its WattBox."""
    reasons, notes = [], []
    got = {f: _value(cells.get(f)) for f in TWO_DOORS}
    nut_dark = not got["status"][0] or got["status"][1] is None
    status = got["status"][1] if not nut_dark else None
    if nut_dark:
        src = (cells.get("status") or {}).get("source")
        reasons.append(("no-data:tcp-nut", f"NO DATA over USB — {src or 'no reading held'}. "
                                           f"The NUT driver is dead, the USB cable is out or upsd "
                                           f"is not answering; this is not health"))
    charge = _num(got["charge_percent"][1]) if got["charge_percent"][0] else None
    if not nut_dark:
        alarm = got["alarm"][1] if got["alarm"][0] else None
        if alarm:
            reasons.append(("alarm", f"the UPS alarm is set — {alarm} (red on its own, whatever "
                                     f"the status says; status is {status})"))
        if "ON_BATTERY" in status:
            reasons.append(("on-battery", f"on battery — status {status}"))
        if "LOW_BATTERY" in status:
            reasons.append(("low-battery", f"LOW BATTERY — status {status}"))
        if "ONLINE" not in status and "ON_BATTERY" not in status:
            reasons.append(("not-online", f"not on line and not on battery — status {status}"))
        if charge is None:
            reasons.append(("no-data:tcp-nut", "NO DATA — no battery charge in the reading"))
        elif charge < CHARGE_FLOOR and "ON_BATTERY" not in status:
            reasons.append(("charge", f"battery charge {charge:g}% while on line (floor "
                                      f"{CHARGE_FLOOR}%) — battery fault or deep drain"))
    watt_dark = not (got["runtime_minutes"][0] and got["battery_health"][0]
                     and got["mains_lost"][0])
    if watt_dark:
        src = next(((cells.get(f) or {}).get("source") for f in
                    ("runtime_minutes", "battery_health", "mains_lost")
                    if not got[f][0]), None)
        reasons.append(("no-data:telnet-wattbox",
                        f"NO DATA from the WattBox — {src or 'no reading held'}. Runtime and "
                        f"battery health are unread; the USB door reports no runtime on this "
                        f"unit"))
    else:
        runtime, health = _num(got["runtime_minutes"][1]), got["battery_health"][1]
        on_battery = status is not None and "ON_BATTERY" in status
        if runtime is None:
            reasons.append(("no-data:telnet-wattbox", "NO DATA — the WattBox gave no runtime"))
        elif runtime < RUNTIME_FLOOR:
            # A RUNTIME BELOW THE FLOOR IS BELIEVED ONLY WHEN THE REST OF THE READING AGREES
            #: a full battery on line does not have three minutes left.
            corroborated = [w for w in (
                f"status {status}" if on_battery else None,
                f"battery charge {charge:g}%" if charge is not None
                and charge < CHARGE_FLOOR else None,
                f"WattBox health {health}" if health is not None and health != "Good" else None)
                if w]
            if corroborated:
                reasons.append(("runtime", f"runtime {runtime:g} min left (floor {RUNTIME_FLOOR} "
                                           f"min) — corroborated by {', '.join(corroborated)}"))
            else:
                notes.append(f"runtime read {runtime:g} min (floor {RUNTIME_FLOOR}) is NOT "
                             f"CREDIBLE and was not alarmed: the same reading has status "
                             f"{status}, battery charge {charge}% and WattBox health {health}")
        if health is not None and health != "Good":
            reasons.append(("health", f"WattBox battery health {health}"))
        # EACH DOOR WITNESSES THE OTHER: the WattBox is fed from the wall and the USB reader sits
        # behind the UPS.
        lost = got["mains_lost"][1]
        if lost is False and on_battery:
            reasons.append(("disagree", "the two doors DISAGREE — USB says on battery, the WattBox "
                                        "says mains present"))
        if lost is True and status is not None and "ONLINE" in status and not on_battery:
            reasons.append(("disagree", "the two doors DISAGREE — the WattBox says mains lost, "
                                        "USB says on line"))
    return ("BAD" if reasons else "OK"), reasons, notes


def judge_one_door(cells):
    """(word, [(class, sentence)], [note]) for a unit upsd alone reads — the USB arms over its one
    door, every failing condition collected, plus the corroboration rule on runtime."""
    reasons, notes = [], []
    dark = "no-data:tcp-nut-runtime"
    got = {f: _value(cells.get(f)) for f in ONE_DOOR}
    if not got["status"][0] or got["status"][1] is None:
        src = (cells.get("status") or {}).get("source")
        return "BAD", [(dark, f"NO DATA from upsd — {src or 'no reading held'}. The NUT driver is "
                              f"dead, the USB cable is out or upsd is not answering; this is not "
                              f"health")], []
    status = got["status"][1]
    on_battery = "ON_BATTERY" in status
    alarm = got["alarm"][1] if got["alarm"][0] else None
    if alarm:
        reasons.append(("alarm", f"the UPS alarm is set — {alarm} (red on its own, whatever the "
                                 f"status says; status is {status})"))
    if on_battery:
        reasons.append(("on-battery", f"on battery — status {status}"))
    if "LOW_BATTERY" in status:
        reasons.append(("low-battery", f"LOW BATTERY — status {status}"))
    if "ONLINE" not in status and not on_battery:
        reasons.append(("not-online", f"not on line and not on battery — status {status}"))
    charge = _num(got["charge_percent"][1]) if got["charge_percent"][0] else None
    if charge is None:
        reasons.append((dark, "NO DATA — no battery charge in the reading"))
    elif charge < CHARGE_FLOOR and not on_battery:
        reasons.append(("charge", f"battery charge {charge:g}% while on line (floor "
                                  f"{CHARGE_FLOOR}%) — battery fault or deep drain"))
    runtime = _num(got["runtime_minutes"][1]) if got["runtime_minutes"][0] else None
    if runtime is None:
        reasons.append((dark, "NO DATA — no runtime in the reading"))
    elif runtime < RUNTIME_FLOOR:
        # BELIEVED ONLY WHEN THE REST OF THE READING AGREES, as with two doors.
        corroborated = [w for w in (
            f"status {status}" if on_battery else None,
            f"battery charge {charge:g}%" if charge is not None and charge < CHARGE_FLOOR
            else None) if w]
        if corroborated:
            reasons.append(("runtime", f"runtime {runtime:g} min left (floor {RUNTIME_FLOOR} "
                                       f"min) — corroborated by {', '.join(corroborated)}"))
        else:
            notes.append(f"runtime read {runtime:g} min (floor {RUNTIME_FLOOR}) is NOT CREDIBLE "
                         f"and was not alarmed: the same reading has status {status} and battery "
                         f"charge {charge}%")
    return ("BAD" if reasons else "OK"), reasons, notes


# HOW A UNIT IS READ, by the word `rules.json` uses for it.
READ_BY = {"usb-and-wattbox": (TWO_DOORS, judge_two_doors), "nut-alone": (ONE_DOOR, judge_one_door)}


def known(said):
    """((key, name, doors, judge), …) for every unit the file names."""
    for u in said:
        lacks = [c for c in ("key", "name", "doors") if not u.get(c)]
        if lacks:
            raise settings.BadSettings(f"the rule ups: the unit {u} says no " + ", ".join(lacks))
        if u["doors"] not in READ_BY:
            raise settings.BadSettings(f"the rule ups: the unit {u['name']} is read by {u['doors']!r}, "
                                       f"not one of " + ", ".join(sorted(READ_BY)))
    return tuple((u["key"], u["name"], *READ_BY[u["doors"]]) for u in said)


UNITS = known(SAID["units"])


class NotConfigured(Exception):
    """UPS_UNIT_KEYS is not handed to this process, or names a unit this rule does not know."""


def units():
    """The units this server judges, of those the rule knows."""
    raw = os.environ.get("UPS_UNIT_KEYS") or ""
    keys = [k.strip() for k in raw.split(",") if k.strip()]
    if not keys:
        raise NotConfigured("UPS_UNIT_KEYS is not set — the register keys of the units this server "
                            "judges")
    strange = sorted(set(keys) - {u[0] for u in UNITS})
    if strange:
        raise NotConfigured(f"UPS_UNIT_KEYS names {', '.join(strange)}, no unit this rule knows")
    return tuple(u for u in UNITS if u[0] in keys)


class Ups:
    def __init__(self, book=None, out=print):
        self.book = book or memory.Book(RULE)
        self.out = out
        self.units = units()

    def subjects(self):
        return [u[0] for u in self.units]

    def run(self, readings):
        """One scheduled run: judge each unit and send it; record a change of its key."""
        for key, name, doors, judge in self.units:
            fields = ((readings or {}).get("readings") or {}).get(key) or {}
            cells = {f: fields.get(f) for f in doors}
            word, reasons, notes = judge(cells)
            classes = sorted({c for c, _ in reasons})
            detail = "; ".join([s for _, s in reasons] + notes)
            self.out(f"{name}  {word}" + (f" — {detail}" if detail else ""))
            for f, c in cells.items():
                c = c or {}
                self.out(f"    {f}={c.get('value')!r} as_of={c.get('as_of')} "
                         f"source={c.get('source')}")
            seen = [memory.reading(key, f, c) for f, c in cells.items()]
            summary = f"{name} {word}" + (f": {detail}" if detail else "")
            decision = {"verdict": word, "classes": classes, "detail": detail}
            memory.send_subject(self.book, key, name, word, alert.subject_key(word, classes),
                                summary, decision, seen, memory.on("schedule"), out=self.out)

    def unjudged(self, why):
        """A run whose door raised: each unit's newest verdict re-sent, `not read this run`."""
        for key, name, _doors, _judge in self.units:
            memory.resend_subject(self.book, key, name, why, out=self.out)


def check(out=print):
    """Read the units by keyless `state()` at the door and nothing else; rc 1 on the ground's
    faults, rc 0 holding every cell the door serves."""
    out(RULE.line())
    # THE SOCKET ROW: one GET /actuator/health at the identity socket, graded
    # on admission alone; never an act and never a fresh read.
    sock = door.socket_row(out)
    process.last_run(RULE, out)
    try:
        mine = units()
    except NotConfigured as e:
        out(f"FAIL  env:UPS_UNIT_KEYS  {e}")
        return 1
    try:
        readings = door.state()
    except door.NotConfigured as e:
        out(f"FAIL  env:RAKHWALA_API_BIND  {e}")
        return 1
    except (door.Unreachable, door.Refused) as e:
        out(f"FAIL  door  {e}")
        return 1
    bad = []
    for key, _name, doors, _judge in mine:
        fields = ((readings or {}).get("readings") or {}).get(key)
        if fields is None:
            out(f"FAIL  {key}  the door's answer carries no such key")
            bad.append(key)
            continue
        for f in doors:
            c = fields.get(f) or {}
            reason = "" if c.get("as_of") else f" — no reading: {c.get('source')}"
            out(f"ok    {key}.{f}  value={c.get('value')!r} as_of={c.get('as_of')} "
                f"source={c.get('source')}{reason}")
    return 1 if bad or not sock else 0


def cycle(rule, out=print):
    """One run inside the process."""
    rule.book.read_back(rule.subjects())
    try:
        readings = door.state()
    except (door.NotConfigured, door.Unreachable, door.Refused) as e:
        out(f"FAIL  door  {e}")
        rule.unjudged(f"the door raised: {e}")
        return 1
    rule.run(readings)
    return 0


def run(argv, out=print):
    import argparse
    ap = argparse.ArgumentParser(prog="rakhwala.py ups", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true", help="read the units at the door")
    ap.add_argument("--watch", action="store_true", help="the process: a run at each of its times")
    a = ap.parse_args(argv)
    if a.check:
        return check(out=out)
    try:
        rule = Ups(out=out)
    except NotConfigured as e:
        out(f"FAIL  env:UPS_UNIT_KEYS  {e}")
        return 1
    if a.watch:
        return process.forever(RULE, lambda: cycle(rule, out), rule.book, out=out)
    rc = 0
    try:
        rule.book.read_back(rule.subjects())
        rule.run(door.state())
    except (door.NotConfigured, door.Unreachable, door.Refused) as e:
        out(f"FAIL  door  {e}")
        rule.unjudged(f"the door raised: {e}")
        rc = 1
    except SystemExit as e:
        # A STOP TAKES THE SAME PATH: SIGTERM raises SystemExit, and the flush below runs
        # before main's heartbeat; the exit code is the stop's unless rows were left unwritten.
        rc = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
        if e.code not in (None, 0) and not isinstance(e.code, int):
            out(str(e.code))
    except KeyboardInterrupt:
        out("interrupted — the rows decided so far are flushed before the exit")
        rc = 130
    finally:
        left = rule.book.finish()
        if left:
            rc = memory.unwritten_exit(left)
    return rc

