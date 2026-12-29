"""`presence` — a home's thermostats follow the alarm panel.

    rakhwala.py presence --watch          the daemon: watch held state, decide on a change
    rakhwala.py presence --once           one evaluation, a person's run
    rakhwala.py presence --once --force   act on both subjects whatever memory and devices say —
                                          save a close, owed only after an open
    rakhwala.py presence --check          read the devices at the door; print cells and constants

THE RULE. Away is a safe minimum, and the alarm panel already knows whether the house is away.
Armed away, the thermostat is set for safety and minimum expense; on disarm it follows its own
normal programming — so HOME RELEASES THE HOLD (the schedule is the household's comfort setting,
set on the thermostat) and AWAY HOLDS THE AWAY NUMBER FOR THE MODE. Only ARMED_AWAY is away;
ARMED_STAY and ARMED_NIGHT mean people are inside. Nothing here decides policy — the numbers are
settings.

THE DOOR. An open door turns its unit off. The open that turns the unit off records the unit's mode
(`restore`) in its row; the close restores that mode, then takes the hold the house's regime owns.
No season, date or outdoor reading decides it. A close is owed on the door's last USABLE reading
(`last_door`), so a reading the rule could not grade between the open and the close costs nothing.

READ → DECIDE → ACT, AT THE INSTANCE'S DOOR. The rule reads every reading it decides on by keyless
`state()` every `watch_seconds` and acts by key; it holds no vendor credential and opens nothing.
Two subjects — the house's regime (the partition) and the door's unit (the sensor) — each acted on
only at a transition, so a setpoint moved by hand stays moved between transitions. Its memory is
its newest decision row per subject, read at start and before each evaluation. A process that
has never read it waits with every act: it cannot tell a transition from a restart.
"""
import os
import sys
import threading
import time

import fault_log
from logic import door, memory, process, settings

logger = fault_log.logger

SAID = settings.of("presence", "home", "reaches", "panel", "away")
RULE = memory.Rule("presence", converges=True, watch_seconds=2, retry_seconds=300,
                   reaches=SAID["reaches"])

PARTITION = SAID["panel"]
HOUSE, DOOR = "house", "door"

# The away numbers are the home's own, in `rules.json`, reviewed as a commit is. HOME HAS NO NUMBER — home
# releases the hold and the thermostat's own schedule runs. A mode with no away number
# (`auto`, `emheat`, `off`) takes no hold.
REGIME = {
    "away": SAID["away"],
}
AWAY_STATES = {"ARMED_AWAY"}
HOME_STATES = {"DISARMED", "ARMED_STAY", "ARMED_NIGHT"}
DOOR_MODE = {"OPEN": "off"}
CLOSED = "CLOSED"


def thermostat_keys():
    raw = os.environ.get("PRESENCE_THERMOSTAT_KEYS") or ""
    return [k.strip() for k in raw.split(",") if k.strip()]


def door_climate_key():
    return (os.environ.get("PRESENCE_DOOR_CLIMATE_KEY") or "").strip() or None


def door_sensor_key():
    return (os.environ.get("PRESENCE_DOOR_SENSOR_KEY") or "").strip() or None


def regime_for(state):
    if state in AWAY_STATES:
        return "away"
    if state in HOME_STATES:
        return "home"
    return None


def watched(readings, keys):
    """The values the daemon watches: what it decides on, and each thermostat's `reachable`."""
    out = {(PARTITION, "state"): (door.cell(readings, PARTITION, "state") or {}).get("value")}
    if keys["sensor"]:
        out[(keys["sensor"], "state")] = (door.cell(readings, keys["sensor"], "state")
                                          or {}).get("value")
    for k in keys["thermostats"] + ([keys["climate"]] if keys["climate"] else []):
        for f in ("mode", "reachable"):
            out[(k, f)] = (door.cell(readings, k, f) or {}).get("value")
    return out


class Presence:
    """The rule: one evaluation per trigger, serial acts, one row per subject evaluated."""

    def __init__(self, book=None, act=None, out=print):
        self.book = book or memory.Book(RULE)
        self.act = act or door.act
        self.out = out
        self.keys = {"thermostats": thermostat_keys(), "climate": door_climate_key(),
                     "sensor": door_sensor_key()}

    def subjects(self):
        return [HOUSE] + ([DOOR] if self.keys["sensor"] and self.keys["climate"] else [])

    # -- whether a subject is evaluated ------------------------------------------------------
    def due(self, subject, value, trigger, force=False):
        """Whether this trigger evaluates this subject."""
        if force:
            return True
        newest = self.book.newest.get(subject)
        if newest is None:
            return True                       # converges once
        if _decided(newest) != value:
            return True                       # a transition
        if newest.get("complete"):
            return False                      # a setpoint moved by hand stays moved
        retry = newest.get("retry")
        if trigger == "start":
            return True
        if trigger == "change":
            return retry in (memory.ON_CHANGE, memory.CLOCK)
        if trigger == "clock":
            return retry == memory.CLOCK
        return trigger == "request"

    # -- one evaluation ----------------------------------------------------------------------
    def evaluate(self, readings, on, trigger, force=False, person=False):
        """Evaluate each due subject on these readings; returns the rows written. A person's run
        writes a row for a subject that is not due, issuing nothing."""
        rows: list = []
        if self.book.blind:
            self.out("    waits for its last rows: nothing decided")
            return rows
        subjects = [(HOUSE, PARTITION, self._house)]
        if DOOR in self.subjects():
            subjects.append((DOOR, self.keys["sensor"], self._door))
        for subject, key, decide in subjects:
            value = (door.cell(readings, key, "state") or {}).get("value")
            if self.due(subject, value, trigger, force):
                rows.append(decide(readings, on, force))
            elif person:
                rows.append(self._record_only(subject, readings, on))
        return rows

    def _record_only(self, subject, readings, on):
        """A person's run that finds nothing due writes its row, issuing nothing."""
        newest = self.book.newest.get(subject) or {}
        key = PARTITION if subject == HOUSE else self.keys["sensor"]
        c = door.cell(readings, key, "state")
        r = self.book.row(subject, on, readings=[memory.reading(key, "state", c)],
                          decision=dict(newest.get("decision") or {}, acts=[]),
                          complete=True)
        self.out(f"    {subject}: nothing to do — memory and devices agree; row written")
        return self.book.write(r)

    def _house(self, readings, on, force):
        part = door.cell(readings, PARTITION, "state")
        seen = [memory.reading(PARTITION, "state", part)]
        non_act, why = memory.grade(part)
        if non_act:
            self.out(f"    house: {non_act} — {why}")
            return self.book.write(self.book.row(HOUSE, on, seen, {"state": None},
                                                 non_act=non_act, reason=why, complete=False,
                                                 retry=memory.CLOCK))
        state = part.get("value")
        regime = regime_for(state)
        if regime is None:
            # UNKNOWN IS NEVER GUESSED: nothing is written to a house on a state this rule
            # does not map.
            why = f"the partition reads {state!r}, a state this rule does not map"
            self.out(f"    house: {why}")
            return self.book.write(self.book.row(HOUSE, on, seen, {"state": state},
                                                 non_act=memory.NO_READING, reason=why,
                                                 complete=False, retry=memory.CLOCK))
        self.out(f"    house: panel {state} -> {regime}")
        acts, problems = [], []
        for key in self.keys["thermostats"]:
            got = self._thermostat(key, regime, readings, seen, force)
            if got is None:
                continue
            if isinstance(got, tuple):
                problems.append(got)
            else:
                acts.append(got)
        return self.book.write(self._row(HOUSE, on, seen, {"state": state, "regime": regime},
                                         acts, problems))

    def _thermostat(self, key, regime, readings, seen, force):
        """One thermostat's act: issued and its outcome, None for needed none, or a
        (non_act, reason) the rule could not decide past."""
        cells = {f: door.cell(readings, key, f) for f in ("mode", "setpoint", "permanent_hold")}
        for f, c in cells.items():
            seen.append(memory.reading(key, f, c))
        non_act, why = memory.grade(cells["mode"])
        if non_act:
            self.out(f"      {key}: {non_act} — {why}")
            return (non_act, f"{key}.mode: {why}")
        mode = cells["mode"].get("value")
        held = {f: (c or {}).get("value") for f, c in cells.items()}
        return self._hold(key, regime, mode, held, force)

    def _hold(self, key, regime, mode, held, force):
        """The hold a regime owns on one unit in `mode`: `release` at home, `set_and_hold` at the
        away number away; None for needed none. `held` is the unit's setpoint and permanent_hold,
        raw."""
        if regime == "home":
            if not force and held.get("permanent_hold") is False:
                self.out(f"      {key}: home, hold already released — needed none")
                return None
            return self._issue(key, "release", {})
        want = REGIME["away"].get(mode)
        if want is None:
            self.out(f"      {key}: mode {mode!r} has no away number — needed none")
            return None
        if not force and held.get("setpoint") == want and held.get("permanent_hold") is True:
            self.out(f"      {key}: already {want}, permanent hold — needed none")
            return None
        return self._issue(key, "set_and_hold", {"temperature": want})

    def _door(self, readings, on, force):
        key, unit = self.keys["sensor"], self.keys["climate"]
        newest = self.book.newest.get(DOOR)
        kept = ((newest or {}).get("decision") or {}).get("restore")
        last = _last_door(newest)
        sensor = door.cell(readings, key, "state")
        mode_cell = door.cell(readings, unit, "mode")
        seen = [memory.reading(key, "state", sensor), memory.reading(unit, "mode", mode_cell)]
        for c, name in ((sensor, f"{key}.state"), (mode_cell, f"{unit}.mode")):
            non_act, why = memory.grade(c)
            if non_act:
                self.out(f"    door: {non_act} — {why}")
                return self.book.write(self.book.row(DOOR, on, seen,
                                                     {"door": (sensor or {}).get("value"),
                                                      "restore": kept, "last_door": last},
                                                     non_act=non_act, reason=f"{name}: {why}",
                                                     complete=False, retry=memory.CLOCK))
        state, mode = sensor.get("value"), mode_cell.get("value")
        if state == CLOSED:
            return self._close(readings, on, force, kept, last, seen, mode)
        want = DOOR_MODE.get(state)
        if want is None:
            self.out(f"    door: reads {state!r}, not OPEN or CLOSED — nothing written")
            return self.book.write(self.book.row(DOOR, on, seen,
                                                 {"door": state, "acts": [], "restore": kept,
                                                  "last_door": last},
                                                 complete=True))
        # THE OPEN REMEMBERS THE MODE: from a usable read that is not `off`, and only
        # where nothing is remembered yet — a retry open whose reading differs keeps the first.
        restore = kept if kept is not None else (mode if mode != "off" else None)
        if not force and mode == want:
            self.out(f"    door: {state}, already {want} — needed none")
            return self.book.write(self.book.row(DOOR, on, seen,
                                                 {"door": state, "mode": want, "acts": [],
                                                  "restore": restore, "last_door": state},
                                                 complete=True))
        got = self._issue(unit, "set_mode", {"mode": want})
        return self.book.write(self._row(DOOR, on, seen, {"door": state, "mode": want,
                                                          "restore": restore,
                                                          "last_door": state}, [got], []))

    def _close(self, readings, on, force, kept, last, seen, mode):
        """The close: owed when the door's last usable reading was OPEN, or was
        CLOSED with a mode still to restore (an incomplete close); restores the remembered mode,
        then the hold the house's regime owns."""
        unit = self.keys["climate"]
        owed = last == "OPEN" or (last == CLOSED and kept is not None)
        if not owed:
            # A START, `--force`, A LOST STORE, A COMPLETE CLOSE: nothing says the door was
            # opened, so the unit's mode and setpoint are a person's or the schedule's, whatever
            # they read.
            self.out(f"    door: {CLOSED}, no close owed — needed none")
            return self.book.write(self.book.row(DOOR, on, seen,
                                                 {"door": CLOSED, "acts": [], "restore": None,
                                                  "last_door": CLOSED},
                                                 complete=True))
        target = kept
        if target is None:
            target, why = self._other_mode(readings, seen)
            if target is None:
                self.out(f"    door: {memory.NO_RESTORE} — {why}")
                return self.book.write(self.book.row(DOOR, on, seen,
                                                     {"door": CLOSED, "acts": [], "restore": None,
                                                      "last_door": CLOSED},
                                                     non_act=memory.NO_RESTORE, reason=why,
                                                     complete=True, retry=None))
        cells = {f: door.cell(readings, unit, f) for f in ("setpoint", "permanent_hold")}
        for f, c in cells.items():
            seen.append(memory.reading(unit, f, c))
        held = {f: (c or {}).get("value") for f, c in cells.items()}
        regime = ((self.book.newest.get(HOUSE) or {}).get("decision") or {}).get("regime")
        decision = {"door": CLOSED, "mode": target, "last_door": CLOSED}
        acts = []
        if force or mode != target:
            acts.append(self._issue(unit, "set_mode", {"mode": target}))
        # THE SECOND ACT WAITS ON THE FIRST'S VERIFY: the TCC arm picks the setpoint key from the
        # held mode, which the verify read refreshes; an unverified `set_mode` leaves the row
        # incomplete, and its retry, finding the unit in the mode, issues the hold.
        if regime in ("home", "away") and (not acts
                                            or acts[0]["outcome"].get("verified") is True):
            got = self._hold(unit, regime, target, held, force or bool(acts))
            if got is not None:
                acts.append(got)
        elif regime not in ("home", "away"):
            self.out("    door: the house's newest row carries no regime — the mode alone")
        if not acts:
            self.out(f"    door: {CLOSED}, already {target} with the {regime} hold — needed none")
        r = self._row(DOOR, on, seen, decision, acts, [])
        r["decision"]["restore"] = None if r["complete"] else target
        return self.book.write(r)

    def _other_mode(self, readings, seen):
        """The other thermostat's held mode, or (None, why): `PRESENCE_THERMOSTAT_KEYS` less the
        door's climate key must leave exactly one key, its `mode` usable and not `off`."""
        others = [k for k in self.keys["thermostats"] if k != self.keys["climate"]]
        if len(others) != 1:
            return None, (f"nothing remembered, and PRESENCE_THERMOSTAT_KEYS less the door's unit "
                          f"leaves {len(others)} keys, not one")
        c = door.cell(readings, others[0], "mode")
        seen.append(memory.reading(others[0], "mode", c))
        non_act, why = memory.grade(c)
        if non_act:
            return None, f"nothing remembered, and {others[0]}.mode is {non_act}: {why}"
        if c.get("value") == "off":
            return None, f"nothing remembered, and {others[0]} is off"
        return c.get("value"), None

    def _issue(self, key, verb, params):
        out = self.act(key, verb, params, by="presence")
        self.out(f"      {key}: {verb} {params} -> accepted={out.get('accepted')} "
                 f"verified={out.get('verified')}"
                 + (f" reason={out.get('reason')}" if not out.get("accepted") else ""))
        return {"key": key, "verb": verb, "params": params, "outcome": out}

    def _row(self, subject, on, seen, decision, acts, problems):
        """The subject's row from its acts and the non-acts it could not decide past."""
        decision = dict(decision, acts=[{"key": a["key"], "verb": a["verb"], "params": a["params"],
                                         "accepted": a["outcome"].get("accepted"),
                                         "verified": a["outcome"].get("verified"),
                                         "reason": a["outcome"].get("reason"),
                                         "ledger_ref": a["outcome"].get("ledger_ref")}
                                        for a in acts])
        refs = [a["outcome"].get("ledger_ref") for a in acts if a["outcome"].get("ledger_ref")]
        complete = all(memory.complete_of(a["outcome"]) for a in acts) and not problems
        classes = [memory.retry_of(a["outcome"]) for a in acts]
        refused = next((a["outcome"] for a in acts if not a["outcome"].get("accepted")), None)
        non_act = reason = None
        if refused is not None:
            non_act = memory.NOT_TAKEN
            reason = refused.get("reason")
        elif problems:
            non_act, reason = problems[0]
        if problems:
            classes.append(memory.CLOCK)
        return self.book.row(subject, on, seen, decision, ledger_ref=" ".join(refs) or None,
                             non_act=non_act, reason=reason, complete=complete,
                             retry=None if complete else memory.worst(classes))


def _decided(row):
    """The reading a subject's row decided on: the partition's or the sensor's value."""
    d = (row or {}).get("decision") or {}
    return d.get("state", d.get("door"))


def _last_door(row):
    """The door's last USABLE reading, from the newest door row: what a close is owed
    on. A row that carries no `last_door` reads OPEN when it still holds a
    mode to restore or saw the door OPEN, whatever its non-act (a stale OPEN is the sensor's
    last report, and a complete close needs a usable CLOSED after it); CLOSED when it saw CLOSED
    on usable cells; else null."""
    if row is None:
        return None
    d = row.get("decision") or {}
    if "last_door" in d:
        return d["last_door"]
    if d.get("restore") is not None or d.get("door") == "OPEN":
        return "OPEN"
    if d.get("door") == CLOSED and row.get("non_act") not in (memory.STALE, memory.NO_READING):
        return CLOSED
    return None


# ── the entry ───────────────────────────────────────────────────────────────────────────────────

def watch(rule=None, stop=None, out=print, sleep=time.sleep, now=time.monotonic):
    """The daemon: read held state every `watch_seconds`, evaluate on a change of value in any
    watched reading, re-evaluate an incomplete subject by its row's `retry`, on a thread of its
    own; a change seen while an evaluation runs is queued as the next, never dropped. On exit —
    a stop, SystemExit from SIGTERM, KeyboardInterrupt — the running evaluation is joined before
    the caller's flush."""
    rule = rule or Presence(out=out)
    rule.book.read_back(rule.subjects())
    queue: list = []
    cv = threading.Condition()
    busy = {"on": False, "raised": False}
    beat = None
    try:
        beat = process.Beat(RULE.name, process.BEAT_SECONDS, process.late_seconds())
        beat.started()
    except process.NotConfigured as e:
        out(f"        no last run is recorded: {e}")

    def worker():
        while True:
            with cv:
                while not queue:
                    cv.wait()
                readings, on, trigger = queue.pop(0)
                busy["on"] = True
            try:
                # THE LAST ROWS BEFORE EACH DECISION: a person's run is seen, and while the
                # writer is away the process goes on with what it holds.
                rule.book.read_back(rule.subjects())
                rule.evaluate(readings, on, trigger)
                busy["raised"] = False
            except Exception as e:   # journalled
                logger.exception("presence: worker")
                busy["raised"] = True
                out(f"        DECISION FAILED: {type(e).__name__}: {e}")
            finally:
                with cv:
                    busy["on"] = False
                    cv.notify_all()

    threading.Thread(target=worker, name="presence-evaluate", daemon=True).start()

    def post(readings, on, trigger):
        with cv:
            queue.append((readings, on, trigger))
            cv.notify_all()

    seen, said, last_clock = None, None, now()
    try:
        while stop is None or not stop.is_set():
            try:
                readings = door.state()
            except (door.Unreachable, door.Refused) as e:
                if str(e) != said:
                    out(f"        watch: the door did not serve state(): {e}")
                    said = str(e)
                sleep(RULE.watch_seconds)
                continue
            said = None
            if beat and beat.due():
                beat.ran(1 if busy["raised"] else 0)
            if rule.book.blind:
                if rule.book.read_due():
                    rule.book.read_back(rule.subjects())
                if rule.book.blind:
                    sleep(RULE.watch_seconds)
                    continue
            values = watched(readings, rule.keys)
            if seen is None:
                post(readings, memory.on("start"), "start")
            elif values != seen:
                changed = next(k for k in values if values[k] != seen.get(k))
                post(readings, memory.on_reading(changed[0], changed[1], seen.get(changed),
                                                 values[changed]), "change")
            elif now() - last_clock >= RULE.retry_seconds:
                last_clock = now()
                if any(r and not r.get("complete") and r.get("retry") == memory.CLOCK
                       for r in rule.book.newest.values()):
                    post(readings, memory.on("retry"), "clock")
            seen = values
            sleep(RULE.watch_seconds)
    finally:
        with cv:
            while busy["on"]:
                cv.wait(1)


# THE ACCEPTANCE RUNS THIS CHECK THE MOMENT THE UNITS RESTART. An api still starting is not the
# ground's fault: wait for its socket to answer, up to this long, before grading it.
API_WAIT_SECONDS = 90


def _socket_row_waiting(out, wait=None, sleep=None):
    """The socket row, retried while the socket is owner-unreachable, up to `wait` seconds: one
    health read when the api is up. Returns (green, seconds waited); prints the last row."""
    import time
    wait = API_WAIT_SECONDS if wait is None else wait
    sleep = sleep or time.sleep
    waited = 0
    while True:
        rows: list = []
        green = door.socket_row(rows.append)
        if green or not any("owner-unreachable" in r for r in rows) or waited >= wait:
            for r in rows:
                out(r)
            return green, waited
        sleep(2)
        waited += 2


def _state_waiting(wait=None, sleep=None):
    """Keyless `state()`, retried while the door answers 503, up to `wait` seconds: a 503 is the
    api's store still warming after a restart, not the ground's fault. Any other refusal,
    and the last 503 after the wait, is raised. Returns (readings, seconds waited)."""
    import time
    wait = API_WAIT_SECONDS if wait is None else wait
    sleep = sleep or time.sleep
    waited = 0
    while True:
        try:
            return door.state(), waited
        except door.Refused as e:
            if e.status != 503 or waited >= wait:
                raise
        sleep(2)
        waited += 2


def _faults_twice(say):
    """`say`, with each FAIL line on stderr as well: the deploy's failure message carries stderr and cuts stdout."""
    def out(line):
        say(line)
        if str(line).startswith("FAIL") and say is print:
            print(line, file=sys.stderr)
    return out


def check(out=print):
    """Read the devices by keyless `state()` at the door and nothing else; rc 1 on the ground's
    faults, rc 0 holding every cell the door serves."""
    out = _faults_twice(out)
    out(RULE.line())
    # THE SOCKET ROW: one GET /actuator/health at the identity socket, graded
    # on admission alone; never an act and never a fresh read. Retried only while the api is
    # still starting (owner-unreachable), up to API_WAIT_SECONDS; then state(), retried on its
    # warming 503 for what is left of that wait.
    sock, waited = _socket_row_waiting(out)
    process.last_run(RULE, out)
    if waited:
        out(f"ok    api  its socket answered after {waited}s — the api was still starting")
    try:
        readings, warmed = _state_waiting(wait=max(0, API_WAIT_SECONDS - waited))
        if warmed:
            out(f"ok    door  state() answered after {warmed}s — the api's store was warming")
    except door.NotConfigured as e:
        out(f"FAIL  env:RAKHWALA_API_BIND  {e}")
        return 1
    except door.Unreachable as e:
        out(f"FAIL  door  {e}")
        return 1
    except door.Refused as e:
        out(f"FAIL  door  refused state(): {e}")
        return 1
    bad = []
    keys = thermostat_keys()
    if not keys:
        out("FAIL  env:PRESENCE_THERMOSTAT_KEYS  not set — the thermostats' `tcc:` keys")
        bad.append("PRESENCE_THERMOSTAT_KEYS")
    rows = [(PARTITION, "state")]
    if door_sensor_key():
        rows.append((door_sensor_key(), "state"))
    else:
        out("ok    env:PRESENCE_DOOR_SENSOR_KEY  not set — the open-door rule is off")
    for k in keys + ([door_climate_key()] if door_climate_key() else []):
        rows += [(k, f) for f in ("mode", "setpoint", "permanent_hold", "reachable")]
    for key, field in rows:
        fields = ((readings or {}).get("readings") or {}).get(key)
        if fields is None:
            out(f"FAIL  {key}  the door's answer carries no such key")
            bad.append(key)
            continue
        c = fields.get(field) or {}
        reason = "" if c.get("as_of") else f" — no reading: {c.get('source')}"
        out(f"ok    {key}.{field}  value={c.get('value')!r} as_of={c.get('as_of')} "
            f"source={c.get('source')}{reason}")
    return 1 if bad or not sock else 0


def run(argv, out=print):
    """The subcommand: parse, run, and in its own `finally` flush the rows."""
    import argparse
    ap = argparse.ArgumentParser(prog="rakhwala.py presence", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--watch", action="store_true", help="the daemon")
    ap.add_argument("--once", action="store_true", help="one evaluation, a person's run")
    ap.add_argument("--force", action="store_true", help="with --once: act whatever memory says")
    ap.add_argument("--check", action="store_true", help="read the devices at the door")
    a = ap.parse_args(argv)
    if a.check:
        return check(out=out)
    if not (a.watch or a.once):
        ap.print_help()
        return 2
    memory.install_sigterm()
    rule = Presence(out=out)
    rc = 0
    try:
        if a.watch:
            watch(rule=rule, out=out)
        else:
            why = process.person_refused(RULE, rule.book, rule.subjects())
            if why:
                out(f"FAIL  refused  {why}")
                rc = 1
            else:
                rule.evaluate(door.state(), memory.on("force" if a.force else "request"),
                              "request", force=a.force, person=True)
    except (door.NotConfigured, door.Unreachable, door.Refused) as e:
        out(f"FAIL  door  {e}")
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
