"""`command-check` — what is tested and when, and a supervised nudge walk.

    rakhwala.py command-check --report [--house H] [--stale-days N] [--never]
                                         per device: the last PROVEN command, when, by what
    rakhwala.py command-check --house H [--yes] [--list]
                                         the walk, a person's: nudge, watch, restore
    rakhwala.py command-check --save-rows < lines
                                         a person's: save each rule's row that journal lines carry

It keeps track of what is tested and when, rather than sending a person around the home to test
it. The command ledger is fed by ORDINARY USE — every accepted act at the door is
a row — so the report is the deliverable and the walk the exception.

THE WALK IS A PERSON'S AND UNDECLARED: it requires a terminal and a person watching. It acts at
its instance's door by key like any rule, each act waiting for its verify — the door's settle and
read-back replace the old pause — and every device it meets is one decision row.

NOT TESTED, refused rather than risked: on/off toggles and open/close on a garage door or a drape —
a visible test there switches an appliance or moves an entrance. Those are NEEDS-A-PERSON.
"""
import datetime
import json
import sys

import homes
from logic import door, memory

RULE = memory.Rule("command-check", converges=False)

# type -> (verb, state_field, param_name, nudge_delta, lo, hi); the nudge is a small VISIBLE change.
VALUE_VERB = {
    "shade": ("set_position", "position", "primary", 0.10, 0.0, 1.0),
    "light": ("set_brightness", "brightness", "brightness", 0.30, 0.0, 1.0),
    "lighting-processor": ("set_level", "level", "level", 0.30, 0.0, 1.0),
    "audio": ("set_volume", "volume", "volume", 0.15, 0.0, 1.0),
    "hvac-minisplit": ("set_temperature", "setpoint_f", "fahrenheit", 2.0, 50.0, 90.0),
}
NEEDS_PERSON = {"garage-door", "drape", "fireplace", "coffee-machine", "oven"}
# Network gear and computers are registered so the population reconciles; nothing commands them.
INFRASTRUCTURE = "infrastructure"
ONE_WAY = {"drape"}   # RTS radio: no state read exists, commanded-only is the ceiling


def plan_for(t, value):
    """The visible nudge for one device: (verb, field, param, current, nudged) or None."""
    if t not in VALUE_VERB:
        return None
    verb, field, param, delta, lo, hi = VALUE_VERB[t]
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    up = value + delta
    nudged = up if up <= hi else value - delta
    nudged = max(nudged, lo)
    nudged = round(nudged, 3) if hi <= 1.0 else round(nudged)
    if nudged == value:
        return None
    return verb, field, param, value, nudged


class Walk:
    def __init__(self, book=None, act=None, out=print, ask=input):
        self.book = book or memory.Book(RULE)
        self.act = act or door.act
        self.out = out
        self.ask = ask

    def run(self, house, yes=False, listing=False):
        try:
            rows = door.composition()
        except (door.Unreachable, door.Refused) as e:
            self.out(f"command-check: the door's roster did not answer — {e}")
            return 1
        devs = sorted((d for d in rows if (d.get("house") or "").upper() == house
                       and d.get("type") != INFRASTRUCTURE), key=lambda d: d.get("name") or "")
        if not devs:
            self.out("no devices registered for " + house)
            return 0
        readings, read_error = None, None
        if not listing:
            try:
                readings = door.state()
            except (door.Unreachable, door.Refused) as e:
                read_error = str(e)
        self.out(f"command-check {house}: {len(devs)} device(s)")
        passed = failed = skipped = 0
        for d in devs:
            key, name, t = d["key"], d.get("name"), d.get("type")
            category = ("needs-a-person" if t in NEEDS_PERSON else "value" if t in VALUE_VERB
                        else "no-noop")
            if listing:
                if category == "needs-a-person":
                    self.out(f"  NEEDS-A-PERSON {name:<24} {t}: a visible test would switch/move "
                             f"it; a person does this")
                elif category == "value":
                    self.out(f"  would nudge    {name:<24} {t} {VALUE_VERB[t][0]} and restore")
                else:
                    self.out(f"  no visible test{name:<24} {t}")
                continue
            if category == "needs-a-person":
                self.out(f"  SKIP  {name:<34} {t}: a person does this one")
                skipped += 1
                self._row(key, {"outcome": "needs-a-person"})
                continue
            if read_error is not None:
                self.out(f"  READ-FAIL {name:<30} {read_error[:70]}")
                failed += 1
                self._row(key, {"outcome": "read-failed"}, non_act=memory.NO_READING,
                          reason=f"owner-unreachable: {read_error}", complete=False)
                continue
            field = VALUE_VERB[t][1] if t in VALUE_VERB else None
            cell = door.cell(readings, key, field) if field else None
            plan = plan_for(t, (cell or {}).get("value"))
            seen = [memory.reading(key, field, cell)] if field else []
            if plan is None:
                self.out(f"  SKIP  {name:<34} {t}: no reading to nudge from")
                skipped += 1
                self._row(key, {"outcome": "no-value"}, seen)
                continue
            verb, field, param, current, nudged = plan
            self.out(f"  {name:<34} {verb}: {field} {current} -> {nudged} (visible) then back to "
                     f"{current}")
            if not yes:
                try:
                    ans = self.ask(f"        WATCH {name}, press Enter to nudge it (s=skip): ")
                except EOFError:
                    sys.exit("command-check needs a terminal to supervise; re-run with --yes to "
                             "record without pausing, or run where a person can watch")
                if ans.strip().lower() == "s":
                    self.out("        skipped by the watcher")
                    skipped += 1
                    self._row(key, {"outcome": "watcher-skipped"}, seen)
                    continue
            r1 = self.act(key, verb, {param: nudged}, by="command-check")
            if not r1.get("accepted"):
                self.out(f"        REFUSED on nudge {r1.get('reason')} — nothing changed")
                failed += 1
                self._row(key, {"outcome": "refused-on-nudge"}, seen,
                          non_act=memory.NOT_TAKEN, reason=r1.get("reason"))
                continue
            self.out(f"        nudged: accepted=True verified={r1.get('verified')}")
            if not yes:
                try:
                    self.ask("        did you SEE it change? press Enter to restore it: ")
                except EOFError:
                    pass   # nobody is at the keyboard; the light is restored all the same
            r2 = self.act(key, verb, {param: current}, by="command-check")
            if not r2.get("accepted"):
                self.out(f"        RESTORE FAILED {r2.get('reason')}")
                self.out(f"        !!! {name} was nudged to {nudged} and did NOT return to "
                         f"{current} — LEFT CHANGED, fix by hand")
                failed += 1
                self._row(key, {"outcome": "restore-failed", "left_at": nudged,
                                "nudge": r1.get("ledger_ref")}, seen,
                          non_act=memory.NOT_TAKEN, reason=r2.get("reason"))
                continue
            ok = r1.get("verified") in (True, None) and r2.get("verified") is True
            self.out(f"        restored: accepted=True verified={r2.get('verified')}  "
                     f"{'BACK' if ok else 'NOT BACK'}")
            passed += 1 if ok else 0
            failed += 0 if ok else 1
            self._row(key, {"outcome": "ok" if ok else "check", "nudge": r1.get("ledger_ref"),
                            "watched": not yes}, seen, ledger_ref=r2.get("ledger_ref"))
        self.out(f"\ncommand-check {house}: {passed} took the command, {failed} did not, "
                 f"{skipped} skipped (a person or no safe no-op)")
        return 0 if failed == 0 else 1

    def _row(self, key, decision, seen=(), ledger_ref=None, non_act=None, reason=None,
             complete=True):
        return self.book.write(self.book.row(key, memory.on("request"), list(seen), decision,
                                             ledger_ref=ledger_ref, non_act=non_act,
                                             reason=reason, complete=complete))


# ── the report ──────────────────────────────────────────────────────────────────────────────────

def report(house, stale_days, list_never=False, out=print, rows=None, partial=None):
    """The command ledger, folded per device: what is tested, when, and by what.

    PROVEN: a command accepted AND read back true. COMMANDED-ONLY: the wire took it and no read-back
    exists. NEVER: no accepted command on record. Every walk act is a command-ledger row, so the
    ledger is the one source, aged by each act's OWN time — `at` — never by when a row landed."""
    ledger = memory.ledger
    proven: dict = {}
    commanded: dict = {}
    unread = None
    try:
        got = rows if rows is not None else ledger.read_rows()
    except ledger.StoreUnavailable as e:
        got, unread = [], f"the command ledger: {e}"
    for r in got:
        o = r.get("outcome") or {}
        if isinstance(o, str):
            try:
                o = json.loads(o)
            except ValueError:
                o = {}
        name, when = r.get("device"), r.get("at")
        if not name or not when:
            continue
        what = f"{r.get('verb')} by {r.get('by') or '?'}"
        target = proven if o.get("verified") is True else commanded
        target[name] = max(target.get(name, ("", "")), (str(when), what))
    try:
        devs_all, lost = partial if partial is not None else _partial()
    except (door.NotConfigured, door.Unreachable, door.Refused) as e:
        out(f"command-check report: the partial pair could not be read — {e}")
        return 1
    devs = [d for d in devs_all if not house or (d.get("house") or "").upper() == house]
    known = {d.get("name") for d in devs}
    now = datetime.datetime.now(datetime.UTC)

    def age_days(when):
        t = memory.parse_at(when)
        return None if t is None else (now - t).days

    out(f"command-check report{(' ' + house) if house else ''} — the command ledger, stale past "
        f"{stale_days}d")
    if unread:
        out("  UNREAD  " + unread)
    for f in lost:
        out(f"  LOST FAMILY  {f.get('family')}: {f.get('reason')} "
            f"(types {', '.join(f.get('types') or [])})")
    never, stale, lines = [], [], []
    for d in sorted(devs, key=lambda x: (x.get("type") or "", x.get("name") or "")):
        name, t = d.get("name"), d.get("type")
        p, c = proven.get(name), commanded.get(name)
        if p:
            days = age_days(p[0])
            mark = f"STALE {days}d" if days is not None and days > stale_days else f"{days}d"
            lines.append(f"  PROVEN         {name:<26} {t:<18} {p[0]}  ({p[1]}, {mark})")
            if days is not None and days > stale_days:
                stale.append(name)
        elif c:
            note = (f"one-way {t}: commanded-only is its ceiling, no read exists" if t in ONE_WAY
                    else "commanded, never read back true")
            lines.append(f"  COMMANDED-ONLY {name:<26} {t:<18} {c[0]}  ({c[1]} — {note})")
        else:
            never.append(f"  NEVER          {name:<26} {t:<18} no accepted command on record")
    for name in sorted((set(proven) | set(commanded)) - known):
        src = proven.get(name) or commanded[name]
        lines.append(f"  (not in register) {name:<24} last {src[0]} ({src[1]})")
    for line in lines:
        out(line)
    out(f"\n{len(devs)} device(s): {sum(1 for d in devs if d.get('name') in proven)} proven "
        f"({len(stale)} stale), "
        f"{sum(1 for d in devs if d.get('name') in commanded and d.get('name') not in proven)} "
        f"commanded-only, {len(never)} never")
    if never and not list_never:
        out(f"{len(never)} device(s) have no accepted command on record. `command-check --report "
            f"--never` names them; they are omitted because the run door caps its output.")
    elif never:
        out(f"\nNEVER PROVEN ({len(never)}):")
        for line in never:
            out(line)
    # A REPORT THAT COULD NOT READ THE LEDGER SAYS SO AND FAILS — after reporting everything it
    # could read, never instead of it.
    return 1 if unread else 0


def _partial():
    return door.partial()


# ── a row a rule left in the journal ─────────────────────────────────────────────────────────────

def rows_in(lines):
    """(rows, wrong): each whole decision row a `ledger-unwritten` or `ledger-lost` line carries, once,
    and what is wrong with every other such line. A line that only counts rows carries none."""
    rows, wrong, seen = [], [], set()
    for line in lines:
        mark = next((m for m in ("ledger-unwritten ", "ledger-lost ") if m in line), None)
        text = line.partition(mark)[2].strip() if mark else ""
        if not text or text.split(" ")[0].isdigit():
            continue
        try:
            r = json.loads(text)
        except ValueError as e:
            wrong.append(f"a line cut short or changed ({e}): {text[:80]}")
            continue
        if not isinstance(r, dict) or set(r) != set(memory.ledger.DECISION_COLUMNS) \
                or not memory.parse_at(r["at"]):
            wrong.append(f"not a rule's row: {text[:80]}")
            continue
        key = (r["rule"], r["at"], r["seq"])
        if key not in seen:
            seen.add(key)
            rows.append(r)
    return rows, wrong


def _saved(store, r):
    """The stored row of this row's rule, subject, time and number, or None."""
    from urllib.parse import urlencode
    got = store.get(urlencode({"rule": r["rule"], "subject": r["subject"], "at": r["at"],
                               "seq": r["seq"], "limit": 2}))["data"]
    return memory.ledger._decoded(dict(got[0])) if got else None


def _differ(a, b):
    """The columns in which two rows differ; one instant in two forms is one instant."""
    return [c for c in memory.ledger.DECISION_COLUMNS
            if (memory.parse_at(a[c]) != memory.parse_at(b.get(c)) if c == "at" else a[c] != b.get(c))]


def save_rows(lines, out=print, store=None):
    """Save the rows the lines carry, oldest first, and read each back. A row that is there is left
    as it is. rc 1 when a line is wrong, a row there differs, or a row could not be saved."""
    ledger = memory.ledger
    store = store or ledger.LOGIC
    rows, wrong = rows_in(lines)
    bad, saved = len(wrong), 0
    for w in wrong:
        out(f"FAIL  {w}")
    for r in sorted(rows, key=memory._key_of):
        name = f"{r['rule']} {r['subject']} at {r['at']} number {r['seq']}"
        try:
            there = _saved(store, r)
            if there is None:
                store.put(r)
                saved += 1
                there, word = _saved(store, r), "saved, and read back equal"
            else:
                word = "is there already; not saved again"
        except (ledger.StoreUnavailable, ledger.RowsRefused) as e:
            out(f"FAIL  {name}: {e}")
            bad += 1
            continue
        differ = ["the whole row"] if there is None else _differ(r, there)
        out(f"FAIL  {name}: the stored row differs in {', '.join(differ)}" if differ
            else f"ok    {name}: {word}")
        bad += bool(differ)
    if not rows and not wrong:
        out("FAIL  no line carries a rule's row")
        bad = 1
    out(f"{saved} saved, {len(rows)} row(s) read, {bad} wrong")
    return 1 if bad else 0


def run(argv, out=print):
    import argparse
    ap = argparse.ArgumentParser(prog="rakhwala.py command-check", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--house", choices=homes.NAMES)
    ap.add_argument("--yes", action="store_true")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--report", action="store_true",
                    help="the ledger, folded: per device, when it last provably took a command")
    ap.add_argument("--stale-days", type=int, default=30)
    ap.add_argument("--never", action="store_true",
                    help="with --report: also name every device with no command on record")
    ap.add_argument("--save-rows", action="store_true",
                    help="save the rules' rows that the journal lines on stdin carry")
    a = ap.parse_args(argv)
    if a.save_rows:
        return save_rows(sys.stdin, out=out)
    if a.report:
        return report(a.house, a.stale_days, a.never, out=out)
    if not a.house:
        ap.error("--house is required to run (only --report and --save-rows go without one)")
    walk = Walk(out=out)
    rc = 0
    try:
        rc = walk.run(a.house, yes=a.yes, listing=a.list)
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
        # A WALK INTERRUPTED BY A KEYBOARD flushes its rows before main's heartbeat.
        left = walk.book.finish()
        if left:
            rc = memory.unwritten_exit(left)
    return rc
