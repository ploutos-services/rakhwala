"""`timed` — one device on and off by the clock, every day.

    rakhwala.py timed            one run
    rakhwala.py timed --watch    a process of its own: a run every 5 minutes (logic/process.py)
    rakhwala.py timed --check    the rule's constants, the device's cell at the door, the socket row

WHAT IT DOES. The device runs from the window's `on` to its `off` (settings, local time), every
day, for example in place of a vendor's cloud schedule that does not always fire. `name` (settings)
is what the rule is called in its rows, its ledger and its alerts.

ONLY FOR A DEVICE THAT IS SAFE ON WITH NOBODY LOOKING, such as a light or an electric fire that is a
picture of one: a debt can stand unpaid while the device cannot be reached.

EACH RUN, IN ORDER: take the run lock; read the memory; pay a due debt; decide the window. Nothing
else. The memory is the subject's newest decision row, and THE DEBT IS THE NEWEST ROW: while
an `off` is owed, every row this rule writes carries the `owed` unchanged, and a row stops carrying
it only where it pays it.

THE DEBT RULES: a debt is paid only by an `off` that VERIFIED; the debt row is
written and flushed BEFORE the `on`; with no row the rule still decides the window; and a memory
this process never read is never acted on as no memory: the `on` waits, and only the `off` after the
window is sent. A process that has read it goes on with what it holds.

AN `on` ACCEPTED AND NOT VERIFIED IS READ AGAIN BEFORE IT IS RED. The act's verify read
comes 3 s after the write; the run that sent it is not red for it, and the next run in the window
reads the held `on` cell: `true`, fresh, and read after the `on` was sent, and the morning is proven
by a row that says so.

AN `on` THE DEVICE TOOK AND DID NOT DO IS SENT ONCE MORE. A device may acknowledge the
morning's first `on` and stay off, and do the next one at once. Where that read-back is a
plain, fresh `false`, the run
sends one more `on`, once in a day; `decision.again` says so and is written before it. This `on` never
read true, so nobody can have switched it off since. Any other read-back is `on-unverified`.

WHAT THE HOME IS TOLD: a morning that went wrong, once its outcome is final — its `on` never
verified when its debt settled (`morning-not-proven`), no morning run at all (`morning-missed`), or
its `off` still unpaid 30 minutes past its due (`off-unpaid`) — each once per day, remembered in
the rows' `decision.said`. A morning that recovers inside its window is not said.

THE HOUSE'S CLOCK is the machine's UTC clock in the home's zone (`logic/clock.py`), read
after the debt is paid and only for the window. A debt names its local `day`; today's debt is
matched by `day`, never by instant, so a daylight-saving change within a day moves neither. This job
reads no gateway and runs no other rule.
"""
import datetime
import errno
import fcntl
import os

import homes
from logic import alert
from logic import clock
from logic import door
from logic import memory
from logic import process
from logic import settings

SAID = settings.of("timed", "name", "home", "reaches", "device", "on", "off")
NAME = SAID["name"]                          # what its rows, its ledger and its alerts call it
RULE = memory.Rule(NAME, converges=False, retry_seconds=300, every_seconds=300,
                   reaches=SAID["reaches"])

DEVICE = SAID["device"]                      # its register key, the one subject
ZONE = homes.zone_of(SAID["home"])           # the home's zone


def window(said):
    """(the on, the off, the end of the hour after the off), local. The off follows the on, and that
    hour ends, within one day: the rule's debt and its morning are each a day's."""
    on, off = (settings.hour("timed", n, said[n]) for n in ("on", "off"))
    if not on < off or off.hour >= 23:
        raise settings.BadSettings(f"the rule timed: on {on:%H:%M} and off {off:%H:%M} — the off "
                                   f"follows the on, and comes before 23:00")
    return on, off, off.replace(hour=off.hour + 1)


ON_AT, OFF_AT, HOUR_AFTER = window(SAID)
WINDOW = (ON_AT, OFF_AT)                     # half-open, local
UNREADABLE_OFF = (OFF_AT, HOUR_AFTER)        # the off with no memory
TIMEOUT_SECONDS = 183                        # where `door.ceiling()` serves none
LOCK_FILE = f"{NAME}.lock"
OFF_LATE = datetime.timedelta(minutes=30)    # an `off` verified within this of its `due` went right
SAID_DAYS = 2                                # `said` and `morning-missed` reach back this far (UTC)

ON_PENDING, ON_SENT, ON_NOT_SENT = "on-pending", "on-sent", "on-not-sent"
OFF_PAID, OFF_FAILED = "off-paid", "off-failed"
NOT_SENT_DECISIONS = (ON_PENDING, ON_NOT_SENT)
HOW = (ON_PENDING, ON_NOT_SENT, ON_SENT)     # a morning's `how`, else `unrecorded`

# WHAT THE HOME IS TOLD: a morning once its outcome is final, never a run's first red.
NOT_PROVEN, MISSED, OFF_UNPAID = "morning-not-proven", "morning-missed", "off-unpaid"
MEANS = {NOT_PROVEN: f"the {NAME} was not confirmed on that morning",
         MISSED: f"the {NAME}'s morning did not run",
         OFF_UNPAID: f"the {NAME}'s {OFF_AT:%H:%M} off is not confirmed — it may still be on"}

# THE NAMES THE DOOR RAISES BEFORE THE WIRE, graded against `refusals.NAMES` by the suite:
# `deadline` is in (the owner's drop before the send); `unreachable` is out — the tuya wire raises
# it after the send — as are the other wire verdicts and `device-declined`.
PRE_WIRE = frozenset({
    "ambiguous", "bad-parameter", "confirmation-required", "credential-lost", "driver-cannot",
    "family-lost", "inventory-only", "missing-param", "no-address", "no-device-named",
    "no-such-device", "no-such-driver", "no-such-param", "no-such-route", "no-such-type",
    "no-such-verb", "not-carried", "not-controllable", "not-implemented-route", "out-of-range",
    "read-only-type", "unknown-precondition", "warming", "not-owner", "wrong-world",
    "not-admitted", "stale-precondition", "precondition-unmet", "busy", "deadline",
})
CONNECT_FAILED = "connect-failed"            # the tuya wire's failed connect (api/act.py)
NOT_CONNECTED = "owner-not-connected"        # the door client's failed connect
NO_REASON_503 = "http-503"                   # a 503 naming no reason: the register composing

class Busy(Exception):
    """Another run holds the lock — `run-in-flight`."""


class LockFailed(Exception):
    """The lock file could not be opened or locked — `run-lock-failed`."""


def take_lock():
    """The run lock: an `flock` on a file under RAKHWALA_VERDICT_DIR, held for the process's life
    and never unlinked. Returns the open descriptor."""
    d = (os.environ.get("RAKHWALA_VERDICT_DIR") or "").strip()
    if not d:
        raise LockFailed("RAKHWALA_VERDICT_DIR is not set — the run lock's directory")
    path = os.path.join(d, LOCK_FILE)
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError as e:
        raise LockFailed(f"{path} could not be opened: {e}") from e
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as e:
        os.close(fd)
        if e.errno in (errno.EWOULDBLOCK, errno.EAGAIN):
            raise Busy(f"{path} is held by another run") from e
        raise LockFailed(f"{path} could not be locked: {e}") from e
    return fd


def release_lock(fd):
    try:
        fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def not_sent(outcome):
    """Whether nothing reached the device: read from the reason of every `accepted: false`."""
    if outcome.get("accepted"):
        return False
    reason = outcome.get("reason")
    return (reason in PRE_WIRE or reason in (CONNECT_FAILED, NOT_CONNECTED)
            or (reason == NO_REASON_503 and outcome.get("status") == 503))


def debt_day(row):
    """The local day a row's debt names: the day it carries, or the day it paid."""
    if not row:
        return None
    owed = row.get("owed") or {}
    if owed.get("day"):
        return owed["day"]
    return (((row.get("decision") or {}).get("paid")) or {}).get("day")


def _decision(row):
    return ((row or {}).get("decision") or {}).get("decision")


def _on_verified(row):
    return bool(((row or {}).get("decision") or {}).get("on_verified"))


def _taken_once(row):
    """Whether the row's one `on` was accepted by the device, and none was sent after it."""
    d = (row or {}).get("decision") or {}
    acts = d.get("acts") or []
    return not d.get("again") and bool(acts) and acts[-1].get("accepted") is True


def _said(row):
    return list(((row or {}).get("decision") or {}).get("said") or [])


def _morning(row):
    return ((row or {}).get("decision") or {}).get("morning")


class Timed:
    """One run of the rule. `now` is the UTC clock; `act` and `state` are the door's."""

    def __init__(self, book=None, act=None, state=None, now=None, out=print,
                 flush_budget=memory.BUDGET_SECONDS, zone=ZONE):
        self.book = book or memory.Book(RULE)
        self.act = act or door.act
        self.state = state or door.state
        self.now = now or (lambda: datetime.datetime.now(datetime.timezone.utc))
        self.zone = zone
        self.out = out
        self.flush_budget = flush_budget
        self.red = []

    def fail(self, name, detail=""):
        self.red.append(name)
        self.out(f"FAIL  {name}" + (f"  {detail}" if detail else ""))

    def _issue(self, verb):
        got = self.act(DEVICE, verb, {}, by=NAME, timeout=TIMEOUT_SECONDS)
        self.out(f"    {DEVICE}: {verb} -> accepted={got.get('accepted')} "
                 f"verified={got.get('verified')}"
                 + (f" reason={got.get('reason')}" if not got.get("accepted") else ""))
        return got

    @staticmethod
    def _act_of(verb, got):
        return {"key": DEVICE, "verb": verb, "accepted": got.get("accepted"),
                "verified": got.get("verified"), "reason": got.get("reason"),
                "ledger_ref": got.get("ledger_ref")}

    # -- the house's clock --------------------------------------------------------------------
    def local_now(self, now):
        """(local datetime, None), or (None, why) where the house's zone does not load."""
        return clock.local(now, self.zone)

    # -- one run ------------------------------------------------------------------------------
    def run(self):
        """Read the memory, pay a due debt, decide the window. Returns the red names."""
        self.red = []
        now = self._now = self.now()
        if not self.book.read_back([DEVICE]) and not self.book.ready:
            self._unreadable(now)
            return self.red
        self._pay(now)
        # THE CONDITIONS ARE READ HERE: after `_pay`, before `_window` writes.
        base = self.book.newest.get(DEVICE)
        local, why = self.local_now(now)
        if local is None:
            self.fail("zone-unknown", why)
        else:
            self._window(now, local)
        self._say(now, base, local)
        return self.red

    def _unreadable(self, now):
        """No row and no act — except the `off`, in the hour after the window."""
        local, why = self.local_now(now)
        if local is not None and UNREADABLE_OFF[0] <= local.time() < UNREADABLE_OFF[1]:
            self._issue("off")
        elif local is None:
            self.out(f"    no off: {why}")
        self.fail("memory-unreadable", "no row written, no on issued")

    def _pay(self, now):
        """Pay a due debt with no clock but UTC, by an `off` that verified."""
        newest = self.book.newest.get(DEVICE)
        if not memory.is_owed_unpaid(newest):
            return
        owed = newest["owed"]
        due = memory.parse_at(owed.get("due"))
        if due is not None and due > now:
            return
        got = self._issue("off")
        paid = got.get("accepted") and got.get("verified") is True
        if paid:
            self.out(f"    the {owed.get('day')} debt paid")
            self._write(self.book.row(
                DEVICE, memory.on("due"),
                decision={"decision": OFF_PAID, "paid": {"day": owed.get("day"),
                                                         "due": owed.get("due")},
                          "on_verified": _on_verified(newest),
                          "morning": self._settled(newest, owed),
                          "acts": [self._act_of("off", got)]},
                ledger_ref=got.get("ledger_ref"), complete=True, pays=memory.key_of_row(newest)))
            return
        name = got.get("reason") if not got.get("accepted") else "off-unverified"
        if _decision(newest) == OFF_FAILED and newest.get("reason") == name:
            self.out(f"    refused again under {name!r} — no row")
        else:
            self._write(self.book.row(
                DEVICE, memory.on("due"),
                decision={"decision": OFF_FAILED, "day": owed.get("day"),
                          "on_verified": _on_verified(newest),
                          "morning": self._settled(newest, owed),
                          "acts": [self._act_of("off", got)]},
                ledger_ref=got.get("ledger_ref"), non_act=memory.NOT_TAKEN, reason=name,
                complete=False, retry=memory.retry_of(got) or memory.CLOCK, owed=owed))
        self.fail("off-unpaid", name)

    def _window(self, now, local):
        today = local.date()
        newest = self.book.newest.get(DEVICE)
        closed = today if local.time() >= WINDOW[1] else today - datetime.timedelta(days=1)
        day = debt_day(newest)
        if newest is not None and (day is None or day < closed.isoformat()):
            self.fail("morning-missed", f"no debt of {closed.isoformat()} or later on the newest "
                                        f"row")
        if not WINDOW[0] <= local.time() < WINDOW[1]:
            return
        if memory.is_owed_unpaid(newest) and (day or "") < today.isoformat():
            self.fail("window-held-shut", f"the {day} debt stands — no on")
            return
        if day == today.isoformat() and _decision(newest) not in NOT_SENT_DECISIONS:
            if not _on_verified(newest):
                self._read_back(now, newest)
            return
        if day == today.isoformat():
            owed = newest["owed"]                        # a re-issue copies, never recomputes
            on = memory.on("retry")
        else:
            owed = self._owed(today, local)
            on = memory.on("schedule")
            pending = self._write(self.book.row(
                DEVICE, on, decision={"decision": ON_PENDING, "on_verified": False},
                complete=False, retry=memory.CLOCK, owed=owed))
            left = self.book.writer.flush(self.flush_budget)
            if any(r is pending for r in left):
                self.fail("ledger-unwritten", "the on-pending row did not land — no on issued")
                return
        got = self._issue("on")
        verified = got.get("accepted") is True and got.get("verified") is True
        decision = ON_NOT_SENT if not_sent(got) else ON_SENT
        self._write(self.book.row(
            DEVICE, on, decision={"decision": decision, "on_verified": verified,
                                     "sent_at": now.isoformat(timespec="seconds"),
                                     "acts": [self._act_of("on", got)]},
            ledger_ref=got.get("ledger_ref"),
            non_act=None if got.get("accepted") else memory.NOT_TAKEN,
            reason=None if got.get("accepted") else got.get("reason"),
            complete=False, retry=memory.CLOCK, owed=owed))
        if decision == ON_NOT_SENT:
            self.fail("on-not-sent", got.get("reason"))
        elif not verified and got.get("accepted") is True:
            self.out("    accepted, not verified — the next run reads it back")
        elif not verified:
            self.fail("on-unverified", got.get("reason") or "accepted, not verified")

    def _read_back(self, now, newest):
        """Today's `on` was sent and not verified: the held `on` cell proves it when it is
        `true`, fresh and read after the `on` was sent. Proven, a row says so; otherwise red."""
        sent = memory.parse_at((newest.get("decision") or {}).get("sent_at"))
        # THE ONE state() READ OF A RUN: here, where the held `on` cell proves a morning.
        try:
            readings, unserved = self.state(), None
        except (door.NotConfigured, door.Unreachable, door.Refused) as e:
            readings, unserved = None, f"the door did not serve state(): {e}"
        c = door.cell(readings, DEVICE, "on")
        non_act, why = memory.grade(c, now)
        read_at = memory.parse_at((c or {}).get("as_of"))
        if unserved:
            why = unserved
        elif sent is None:
            why = "the on row names no sent_at"
        elif non_act:
            why = f"{DEVICE}.on is {non_act}: {why}"
        elif read_at is None or read_at <= sent:
            why = f"{DEVICE}.on was read at {c.get('as_of')}, not after the on at {sent.isoformat()}"
        elif c.get("value") is False and _taken_once(newest):
            self._again(now, newest, c)
            return
        elif c.get("value") is not True:
            why = f"{DEVICE}.on reads {c.get('value')!r} at {c.get('as_of')}"
        else:
            d = dict(newest.get("decision") or {})
            d.update(on_verified=True, read_back={"value": True, "as_of": c.get("as_of")})
            self._write(self.book.row(
                DEVICE, memory.on("retry"), readings=[memory.reading(DEVICE, "on", c)],
                decision=d, ledger_ref=newest.get("ledger_ref"), complete=False,
                retry=memory.CLOCK, owed=newest.get("owed")))
            self.out(f"    today's on read back true at {c.get('as_of')} — proven")
            return
        self.fail("on-unverified", f"today's on was sent and not verified — not sent again; {why}")

    def _again(self, now, newest, c):
        """The day's one more `on`: a row saying it is sent lands first, so no restart sends a third."""
        self.out(f"    today's on was taken and {DEVICE}.on reads False at {c.get('as_of')} — "
                 f"sent once more")

        def row(**k):
            return self._write(self.book.row(
                DEVICE, memory.on("retry"), readings=[memory.reading(DEVICE, "on", c)],
                complete=False, retry=memory.CLOCK, owed=newest.get("owed"), **k))
        d = dict(newest.get("decision") or {}, again=True, sent_at=now.isoformat(timespec="seconds"))
        pending = row(decision=dict(d), ledger_ref=newest.get("ledger_ref"))
        if any(r is pending for r in self.book.writer.flush(self.flush_budget)):
            self.fail("ledger-unwritten", "the row of the second on did not land — it is not sent")
            return
        got = self._issue("on")
        taken = got.get("accepted") is True
        verified = taken and got.get("verified") is True
        row(decision=dict(d, on_verified=verified, acts=list(d.get("acts") or []) + [self._act_of("on", got)]),
            ledger_ref=got.get("ledger_ref"), non_act=None if taken else memory.NOT_TAKEN,
            reason=None if taken else got.get("reason"))
        if not taken:
            self.fail("on-unverified", f"the second on: {got.get('reason')}")
        elif not verified:
            self.out("    accepted, not verified — the next run reads it back")

    # -- what the home is told ---------------------------------------------------------
    @staticmethod
    def _settled(newest, owed):
        """The morning a settling row carries: the newest row's where it names this debt's day
        (a second settling row), else computed from the debt row."""
        kept = _morning(newest)
        if kept and kept.get("day") == owed.get("day"):
            return kept
        how = _decision(newest)
        return {"day": owed.get("day"), "proven": _on_verified(newest),
                "how": how if how in HOW else "unrecorded"}

    def _horizon(self):
        return ((getattr(self, "_now", None) or self.now()).date()
                - datetime.timedelta(days=SAID_DAYS)).isoformat()

    def _write(self, r):
        """Write a row with `said` copied forward and `morning` carried until a later debt's day,
        `said` trimmed to the horizon, the row's unpaid owed day and its morning day."""
        prev = self.book.newest.get(DEVICE)
        d = r["decision"] = dict(r.get("decision") or {})
        if "said" not in d:
            d["said"] = _said(prev)
        kept = _morning(prev)
        mine = debt_day(r)
        if "morning" not in d and kept and (mine is None or mine <= kept.get("day")):
            d["morning"] = kept
        owed_day = (r.get("owed") or {}).get("day")
        morning_day = (d.get("morning") or {}).get("day")
        horizon = self._horizon()
        d["said"] = [e for e in d["said"]
                     if e.rpartition(":")[2] >= horizon
                     or e.rpartition(":")[2] in (owed_day, morning_day)]
        return self.book.write(r)

    def _conditions(self, now, base, local):
        """(name, day) for each thing the home is to be told, read against `base`."""
        if base is None:
            return []
        got = []
        m = _morning(base)
        if m and not m.get("proven"):
            got.append((NOT_PROVEN, m.get("day")))
        if memory.is_owed_unpaid(base):
            owed = base["owed"]
            due = memory.parse_at(owed.get("due"))
            if due is not None and now - due >= OFF_LATE:
                got.append((OFF_UNPAID, owed.get("day")))
        if local is not None:
            today = local.date()
            closed = today if local.time() >= WINDOW[1] else today - datetime.timedelta(days=1)
            day = debt_day(base)
            if day is None or day < closed.isoformat():
                first = (closed if day is None
                         else datetime.date.fromisoformat(day) + datetime.timedelta(days=1))
                horizon = datetime.date.fromisoformat(self._horizon())
                d = max(first, horizon)
                while d <= closed:
                    got.append((MISSED, d.isoformat()))
                    d += datetime.timedelta(days=1)
        return got

    def _say(self, now, base, local):
        """Post each condition not yet said, behind a flush; a copy row records what landed."""
        left = self.book.writer.flush(self.flush_budget)
        if left:
            self.out(f"    {len(left)} row(s) still queued — nothing said this run")
            return
        said = set(_said(base))
        delivered = []
        for name, day in self._conditions(now, base, local):
            entry = f"{name}:{day}"
            if entry in said:
                continue
            ok, detail = alert.notice(NAME, f"{NAME}: {name} — {MEANS[name]} ({day})")
            self.out(f"    said {entry}: {detail}")
            if ok:
                delivered.append(entry)
        if not delivered:
            return
        newest = self.book.newest.get(DEVICE)
        d = dict(newest.get("decision") or {})
        d["said"] = _said(newest) + delivered
        self._write(self.book.row(
            DEVICE, memory.on("retry"), readings=newest.get("readings") or (), decision=d,
            ledger_ref=newest.get("ledger_ref"), non_act=newest.get("non_act"),
            reason=newest.get("reason"), complete=newest.get("complete"),
            alerted=newest.get("alerted"), retry=newest.get("retry"), owed=newest.get("owed"),
            pays=newest.get("pays")))

    @staticmethod
    def _owed(today, local):
        """Today's debt: `off` at the window's local end today, its `day` and its UTC `due`."""
        due = datetime.datetime.combine(today, WINDOW[1], tzinfo=local.tzinfo)
        return {"device": DEVICE, "verb": "off", "params": {}, "day": today.isoformat(),
                "due": due.astimezone(datetime.timezone.utc).isoformat(timespec="seconds")}


# ── the entry ───────────────────────────────────────────────────────────────────────────────────

def check(out=print):
    """The rule's constants, the device's cell at the door by name, and the socket row; rc 1 on the
    ground's faults."""
    out(RULE.line())
    out(f"rule {NAME}: window [{WINDOW[0]:%H:%M}, {WINDOW[1]:%H:%M}) local, subject "
        f"{DEVICE}, clock the machine's in {ZONE}, act timeout {TIMEOUT_SECONDS} s where no ceiling is "
        f"served")
    sock = door.socket_row(out)
    process.last_run(RULE, out)
    try:
        readings = door.state()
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
    for key, field in ((DEVICE, "on"),):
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


def cycle(rule, out=print):
    """One run inside the process, under the lock a run of the plain command takes; its rows are
    handed over before the lock is let go, so the next run of either sees them."""
    try:
        fd = take_lock()
    except Busy as e:
        out(f"ok    run-in-flight  {e} — nothing done")
        return 0
    except LockFailed as e:
        out(f"FAIL  run-lock-failed  {e}")
        return 1
    try:
        rc = 1 if rule.run() else 0
        rule.book.writer.flush(rule.flush_budget)
        return rc
    finally:
        release_lock(fd)


def run(argv, out=print, rule=None):
    """The subcommand: lock, one run, and in its own `finally` flush the rows."""
    import argparse
    ap = argparse.ArgumentParser(prog=f"rakhwala.py {NAME}", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true", help="read the device's cell at the door")
    ap.add_argument("--watch", action="store_true", help="the process: a run at each of its times")
    a = ap.parse_args(argv)
    if a.check:
        return check(out=out)
    if a.watch:
        rule = rule or Timed(out=out)
        return process.forever(RULE, lambda: cycle(rule, out), rule.book, out=out)
    try:
        fd = take_lock()
    except Busy as e:
        out(f"ok    run-in-flight  {e} — nothing done")
        return 0
    except LockFailed as e:
        out(f"FAIL  run-lock-failed  {e}")
        return 1
    memory.install_sigterm()
    rule = rule or Timed(out=out)
    rc = 0
    try:
        red = rule.run()
        rc = 1 if red else 0
    except SystemExit as e:
        rc = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
    except KeyboardInterrupt:
        out("interrupted — the rows decided so far are flushed before the exit")
        rc = 130
    finally:
        try:
            left = rule.book.finish()
            if left:
                rc = memory.unwritten_exit(left)
        finally:
            release_lock(fd)
    return rc
