"""A rule's memory and its decision rows.

EVERY DECISION IS A ROW IN THE STORE, and a rule's memory is its newest row per subject, whoever wrote it.
This module is the one place the logic reaches `api/`: the decision ledger's writer and reader,
api/ledger.py, made per client — `rakhwala-logic`, `ha_decision_ledger`, the logic's token and a
depth of 100 — with the declared refusal tuple it carries.

THE ROW IS WRITTEN BEHIND THE ACT: queued in the process and re-sent until it lands; the rule never
waits on the store. Past the depth the oldest is journalled whole and counted `ledger-lost`. The
subcommand's own `finally` flushes under one budget — the row client's timeout — and a job that
cannot exits 1 naming `ledger-unwritten` with the count (`Book.finish`).

THE READ-BACK is one filtered read per subject under one budget, at start and before each decision,
from the database's writer, never from a copy: a copy may be behind, and a rule that misses its own
last row could act twice.

    once read     a process goes on with what it holds while the writer is away
    never read    the process is BLIND: it does only what needs no memory, says so on its journal
                  once and in its alerts, and reads again until it reads

THE ROWS A BLIND PROCESS MAKES WAIT IN IT until the last rows are read, so none hides an owed act,
and an unpaid act of those last rows is carried forward by the first of them that owes nothing. A
row that owes an act, or says one is paid, is handed over at once: it hides nothing, and a second
restart needs it. An exit still blind writes the waiting rows whole to the journal.

A SUBJECT IS SENT EVERY RUN AND WRITES A ROW ON CHANGE (`send_subject`): every row a subject
writes carries in its `decision` `alert_key`, the `reason` label standing in Alertmanager, and
`alert_summary`, the words it was sent in; an unjudged row copies its predecessor's. A change row
also carries `ended`, the key it sent ended; while the subject's newest row is `alerted: false`
each run sends that key ended again. A key that changed while the memory was unreadable is not
ended, and resolves at its hold.

`retry` IS `never`, `on-change` or `clock`, FROM THE REFUSAL'S NAME, over the declared tuple
(`RETRY`); the suite grades the table against the tuple both ways.
"""
import collections.abc
import datetime
import json
import os
import signal
import sys
import threading
import time
import typing

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                "api"))
import ledger

from logic import alert

# ── the retry classes ────────────────────────────────────────────────────────────────────

NEVER, ON_CHANGE, CLOCK = "never", "on-change", "clock"

# Instance refusals: re-evaluated at start alone.
_NEVER = {"not-owner", "wrong-world", "not-admitted"}
# Refusals that name the request: re-evaluated on a watched change and at start, never the clock.
_ON_CHANGE = {"driver-cannot", "out-of-range", "missing-param", "no-such-verb", "no-such-device",
              "ambiguous", "not-controllable", "inventory-only", "unknown-precondition",
              "confirmation-required", "no-such-param", "read-only-type", "no-such-type",
              "no-such-route", "no-device-named", "bad-parameter", "no-such-driver",
              "not-implemented-route", "no-address"}

RETRY = {name: (NEVER if name in _NEVER else ON_CHANGE if name in _ON_CHANGE else CLOCK)
         for name in ledger.REFUSALS}

# The closed list `on` is drawn from. A reading is {kind: reading, key, field, old, new}.
ON_KINDS = ("reading", "retry", "force", "request", "due", "schedule", "start")

# The non-acts.
NOT_TAKEN, STALE, NO_READING = "decided-and-not-taken", "stale-reading", "no-reading"
# The door's close with no mode to restore: written complete, `retry` null, nothing issued.
NO_RESTORE = "no-restore"

# The row client's timeout is the one budget of a read-back and of the exit's flush.
BUDGET_SECONDS = ledger.WRITE_TIMEOUT_SECONDS
# How often a process that has never read its last rows asks again.
BLIND_READ_SECONDS = 30


class UnknownRefusal(Exception):
    """A refusal named outside the declared tuple — the suite's red."""


def retry_of(outcome: dict[str, typing.Any] | None) -> str | None:
    """The retry class of one act's outcome, or None where it needs none (accepted and verified,
    or `wait: false` and accepted)."""
    if outcome is None:
        return None
    if outcome.get("accepted"):
        if outcome.get("verify_error") == "not-waited":
            return None
        return None if outcome.get("verified") is True else CLOCK
    if outcome.get("unanswered"):
        return CLOCK
    reason = outcome.get("reason")
    if outcome.get("refused"):
        if reason not in RETRY:
            raise UnknownRefusal(f"the door refused {reason!r}, a name outside the declared tuple")
        return RETRY[reason]
    # The vendor's own refusal after the wire carries a sentence, not a name: every other refusal.
    return CLOCK


def worst(classes: list[str | None]) -> str | None:
    """One row's retry from its acts': the clock where any act is owed one, then on-change."""
    got = [c for c in classes if c]
    for c in (CLOCK, ON_CHANGE, NEVER):
        if c in got:
            return c
    return None


def complete_of(outcome: dict[str, typing.Any] | None) -> bool:
    """An act is complete when it verified, or was issued `wait: false` and accepted."""
    if outcome is None:
        return True
    if not outcome.get("accepted"):
        return False
    if outcome.get("verify_error") == "not-waited":
        return True
    return outcome.get("verified") is True


# ── readings ────────────────────────────────────────────────────────────────────────────────────

def parse_at(s: str | None) -> datetime.datetime | None:
    if not s:
        return None
    try:
        t = datetime.datetime.fromisoformat(str(s))
    except ValueError:   # no time can be read
        return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=datetime.UTC)
    return t


def age_seconds(cell: dict[str, typing.Any] | None, now: datetime.datetime | None = None) -> float | None:
    at = parse_at((cell or {}).get("as_of"))
    if at is None:
        return None
    now = now or datetime.datetime.now(datetime.UTC)
    return (now - at).total_seconds()


def grade(cell: dict[str, typing.Any] | None, now: datetime.datetime | None = None) -> tuple[str | None, str | None]:
    """(non_act, reason) for one cell a rule decides on, or (None, None) where it may decide.

    A cell the door does not carry, or one served with no `as_of`, is `no-reading` with the
    source's words (a lost family's key reads `<family>: <reason>`); a cell older than its
    `max_age_seconds` is `stale-reading`."""
    if cell is None:
        return NO_READING, "no-owner-reading"
    if cell.get("as_of") is None:
        return NO_READING, cell.get("source") or "no-owner-reading"
    limit = cell.get("max_age_seconds")
    age = age_seconds(cell, now)
    if isinstance(limit, (int, float)) and age is not None and age > float(limit):
        return STALE, f"{int(age)} s old, past its max_age_seconds {limit:g}"
    return None, None


def reading(key: typing.Any, field: str, cell: dict[str, typing.Any] | None) -> dict[str, typing.Any]:
    cell = cell or {}
    return {"key": key, "field": field, "value": cell.get("value"), "as_of": cell.get("as_of"),
            "source": cell.get("source")}


def on_reading(key: str, field: str, old: bool | int | str | None, new: bool | int | str) -> dict[str, typing.Any]:
    return {"kind": "reading", "key": key, "field": field, "old": old, "new": new}


def on(kind: str) -> dict[str, str]:
    if kind not in ON_KINDS or kind == "reading":
        raise ValueError(f"{kind!r} is not a bare `on` of the closed list")
    return {"kind": kind}


# ── the rule's constants ───────────────────────────────────────────────────────────────────

class Rule:
    """A rule's constants — `converges`, `watch_seconds`, `retry_seconds` — printed by its
    entry's `--check`. `every_seconds` and `offset_seconds` are when its process runs it
    (logic/process.py). `reaches` are the reaches it acts on, equal to its entry's
    `acts_on_reaches` in the manifest, by which a ground that does not own them refuses it."""

    def __init__(self, name: str, converges: bool, watch_seconds: int | None = None, retry_seconds: int | None = None,
                 label: str | None = None,
                 every_seconds: int | None = None, offset_seconds: int = 0, reaches: list[str] | tuple[typing.Any, ...] = ()) -> None:
        self.name = name
        self.label = label or name
        self.converges = converges
        self.watch_seconds: typing.Any = watch_seconds
        self.retry_seconds: typing.Any = retry_seconds
        self.every_seconds = every_seconds
        self.offset_seconds = offset_seconds
        self.reaches = tuple(reaches)

    def line(self) -> str:
        def say(v: bool | int | None) -> str:
            return "none" if v is None else (str(v).lower() if isinstance(v, bool) else f"{v:g}")
        return (f"rule {self.label}: converges {say(self.converges)}, watch_seconds "
                f"{say(self.watch_seconds)}, retry_seconds {say(self.retry_seconds)}")


# ── the book: one rule's rows and memory in one process ─────────────────────────────────────────

class Book:
    """One process's decision rows for one rule: the writer, the read-back and the memory."""

    def __init__(self, rule: 'Rule', writer: typing.Any = None, store: typing.Any = None,
                 say: collections.abc.Callable[..., typing.Any] | None = None) -> None:
        self.rule = rule
        self.store = store or ledger.LOGIC
        self.writer = writer or ledger.Writer(put=self.store.put, depth=ledger.DECISION_DEPTH,
                                              name=f"decision-ledger:{rule.name}")
        self._seq = 0
        self._lock = threading.Lock()
        self.newest: dict[typing.Any, typing.Any] = {}
        self.readable: typing.Any = None            # None: not read yet; True/False after a read-back
        self.ready = False              # whether this process has ever read its last rows
        self._made: typing.Any = []                 # (row, handed over) of a blind process, in order
        self.said_unreadable = False
        self.last_read: float | None = None
        self._said = {"behind": 0, "lost": 0}
        self.say = say or (lambda line: print(line, file=sys.stderr, flush=True))

    # -- the read-back ----------------------------------------------------------------------
    def read_back(self, subjects: list[str], budget: float = BUDGET_SECONDS, now: float | None = None) -> bool:
        """One filtered read per subject, all under one budget. True when every subject read;
        False — said at most once — otherwise."""
        end = time.monotonic() + budget
        self.last_read = now if now is not None else time.monotonic()
        got = {}
        for s in subjects:
            left = end - time.monotonic()
            if left <= 0:
                return self._unreadable(f"the read-back's budget of {budget:g} s ran out")
            try:
                got[s] = ledger.read_newest(self.rule.name, s, timeout=left, store=self.store)
            except ledger.StoreUnavailable as e:
                # ONE BUDGET, NOT ONE PER READ: a store that is down costs this read-back once.
                return self._unreadable(str(e))
        for s, row in got.items():
            mine = self.newest.get(s)
            if row is not None and (mine is None or _key_of(row) >= _key_of(mine)):
                self.newest[s] = row
            elif row is None and s not in self.newest:
                self.newest[s] = None
        self.readable = self.ready = True
        if self.said_unreadable:
            self.said_unreadable = False
            self.say("memory read again")
        self._release(got)
        return True

    @property
    def blind(self) -> bool:
        """Whether a read was tried and none has ever succeeded in this process."""
        return self.readable is False and not self.ready

    def _release(self, last: dict[str, typing.Any]) -> None:
        """Hand over the rows made while blind, in order; an unpaid act of the last rows read goes
        onto each that owes nothing, until one that was handed over took its place."""
        with self._lock:
            made, self._made = self._made, []
        owed = {s: row["owed"] for s, row in last.items() if is_owed_unpaid(row)}
        for r, handed in made:
            if handed:
                owed.pop(r["subject"], None)
                continue
            if r["subject"] in owed:
                r["owed"] = owed[r["subject"]]
            self.writer.enqueue(r)

    def _unreadable(self, why: str) -> bool:
        self.readable = False
        if not self.said_unreadable:
            self.said_unreadable = True
            self.say(f"memory unreadable — {why}; "
                     + ("going on with what this process holds" if self.ready else
                        "doing only what needs no memory until it reads"))
        return False

    def read_due(self, now: float | None = None) -> bool:
        """Whether an unreadable memory is due its next read: every `retry_seconds`, and sooner
        while the process is blind."""
        if self.readable is not False or not self.rule.retry_seconds:
            return False
        now = now if now is not None else time.monotonic()
        wait = self.rule.retry_seconds
        if self.blind:
            wait = min(wait, BLIND_READ_SECONDS)
        return self.last_read is None or now - self.last_read >= wait

    # -- rows -------------------------------------------------------------------------------
    def row(self, subject: str, on: dict[str, str], readings: list[dict[str, typing.Any]] | tuple[typing.Any, ...] = (),
            decision: dict[str, typing.Any] | None = None, ledger_ref: str | None = None, non_act: str | None = None,
            reason: typing.Any = None, complete: bool | None = True, alerted: bool | None = None, retry: str | None = None,
            owed: dict[str, typing.Any] | None = None, pays: dict[str, typing.Any] | None = None) -> dict[str, typing.Any]:
        """One decision row, whole — every column, so a re-send writes what the first did."""
        with self._lock:
            self._seq += 1
            seq = self._seq
        at = datetime.datetime.now(datetime.UTC).isoformat(timespec="microseconds")
        r = {"rule": self.rule.name, "at": at, "seq": seq, "subject": subject, "on": on,
             "readings": list(readings), "decision": decision, "ledger_ref": ledger_ref,
             "non_act": non_act, "reason": reason, "complete": bool(complete), "alerted": alerted,
             "retry": retry, "owed": owed, "pays": pays}
        assert set(r) == set(ledger.DECISION_COLUMNS)
        if on.get("kind") not in ON_KINDS:
            raise ValueError(f"`on` {on!r} is not of the closed list")
        return r

    def write(self, r: dict[str, typing.Any]) -> dict[str, typing.Any]:
        """Queue the row behind the act and make it this subject's memory. While the process is
        blind a row waits here, unless it owes an act or pays one."""
        with self._lock:
            blind = self.blind
            hand = not blind or bool(r.get("owed") or r.get("pays"))
            if blind:
                self._made.append((r, hand))
        if hand:
            self.writer.enqueue(r)
        self.newest[r["subject"]] = r
        self.journal_changes()
        return r

    def write_now(self, r: dict[str, typing.Any]) -> str | None:
        """Store the row before the act it allows, not behind it. None once it is stored and is this
        subject's memory; else why not, and the memory is as it was."""
        try:
            self.store.put(r)
        except (ledger.StoreUnavailable, ledger.RowsRefused) as e:
            return str(e)
        self.newest[r["subject"]] = r
        return None

    def journal_changes(self) -> None:
        """`ledger-behind` and `ledger-lost` on the journal when they change — a logic process
        has no health body. Behind is said once the store has refused a row (a row in flight to a
        store that answers is not behind), and again when the queue drains."""
        behind, lost = self.writer.behind(), self.writer.lost
        said = self._said["behind"]
        if self.writer.last_error and behind and behind != said:
            self.say(f"ledger-behind {behind} — {self.writer.last_error}")
            self._said["behind"] = behind
        elif not behind and said:
            self.say("ledger-behind 0")
            self._said["behind"] = 0
        if lost != self._said["lost"]:
            self.say(f"ledger-lost {lost}")
            self._said["lost"] = lost

    # -- the exit ---------------------------------------------------------------------------
    def finish(self, budget: typing.Any = BUDGET_SECONDS) -> int:
        """The flush in the subcommand's `finally`: rows still queued after one budget are
        written to the journal; returns how many (the caller exits 1 naming
        `ledger-unwritten` when it is not zero). Rows a blind process made wait for the last rows
        inside the same budget."""
        end = time.monotonic() + budget
        waiting = [r for r, handed in self._made if not handed]
        while waiting:
            left = end - time.monotonic()
            if self.read_back(sorted({r["subject"] for r in waiting}), max(0.1, left)):
                waiting = []
            elif left <= 1:
                break
            else:
                time.sleep(1)
        left = self.writer.flush(max(0.0, end - time.monotonic())) + waiting
        for r in left:
            self.say("ledger-unwritten " + json.dumps(r, sort_keys=True, default=str))
        if left:
            self.say(f"ledger-unwritten {len(left)}")
        return len(left)


def _key_of(row: dict[str, typing.Any]) -> tuple[float, int]:
    # AS TIMES, NOT AS TEXT: the store may write one instant in another form than this process did.
    at = parse_at(row.get("at"))
    return (at.timestamp() if at else 0.0, int(row.get("seq") or 0))


# ── a subject's send ────────────────────────────────────────────────────────────────────

UNREADABLE = "memory unreadable: this run knew nothing of the runs before it"


def _description(book: 'Book', *more: str) -> str:
    return "\n".join([m for m in more if m]
                     + ([UNREADABLE] if book.blind else []))


def _end_again(book: 'Book', subject: str, check: str, summary: str, description: str) -> tuple[str | None, bool]:
    """The newest row's `ended` key, sent ended again while that row is `alerted: false`.
    (key or None, landed)."""
    newest = book.newest.get(subject) or {}
    key = (newest.get("decision") or {}).get("ended")
    if newest.get("alerted") is not False or not key:
        return None, True
    ok, _ = alert.end_again(check, key, summary, description)
    return key, ok


def send_subject(book: 'Book', subject: str, check: str, word: str, key: str, summary: str, decision: dict[str, typing.Any],
                 readings: list[dict[str, typing.Any]], on: dict[str, str], out: collections.abc.Callable[..., typing.Any] = print,
                 person: bool = False, **row: typing.Any) -> dict[str, typing.Any] | None:
    """One judged subject's run: sent every run; a row when its key changed, or always for a
    person's run. Returns the row written, or None."""
    newest = book.newest.get(subject)
    standing = ((newest or {}).get("decision") or {}).get("alert_key")
    description = _description(book)
    re_ended, re_ok = _end_again(book, subject, check, summary, description)
    ok, why, ended = alert.send_subject(check, word, key, summary, description, standing)
    if not ok:
        out(f"    [{check}] ALERT-DELIVERY-FAILED: {why} — the next run sends it again")
    if standing == key and not person:
        out(f"    [{check}] unchanged — no row, sent")
        return None
    d = dict(decision, alert_key=key, alert_summary=summary)
    if ended is not None:
        d["ended"] = ended
    elif re_ended is not None and not re_ok:
        d["ended"] = re_ended
    return book.write(book.row(subject, on, readings, d, complete=True,
                               alerted=bool(ok and re_ok), **row))


def resend_subject(book: 'Book', subject: str, check: str, why: str,
                   out: collections.abc.Callable[..., typing.Any] = print) -> tuple[dict[str, str] | None, bool | None]:
    """A subject the run could not judge: its newest row's verdict and `alert_key` re-sent,
    `not read this run`. Returns (copied decision fields, landed) — what an unjudged row carries
    — or (None, None) with no newest row, journalled."""
    newest = book.newest.get(subject)
    d = (newest or {}).get("decision") or {}
    key, summary = d.get("alert_key"), d.get("alert_summary")
    if not key or not summary:
        out(f"    [{check}] not judged ({why}) and no verdict to re-send — journal only")
        return None, None
    description = _description(book, f"{alert.NOT_READ} — {why}")
    re_ended, re_ok = _end_again(book, subject, check, summary, description)
    ok, detail = alert.fire(alert.SUBJECT, check, summary, description, reason=key,
                            ends=0 if key.split(":")[0] == "OK" else None)
    if not ok:
        out(f"    [{check}] ALERT-DELIVERY-FAILED: {detail} — the next run sends it again")
    copied = {"alert_key": key, "alert_summary": summary}
    if re_ended is not None and not re_ok:
        copied["ended"] = re_ended
    return copied, bool(ok and re_ok)


def is_owed_unpaid(row: typing.Any) -> typing.TypeGuard[dict]:
    """An owed row that is its subject's newest row is unpaid, whatever its age."""
    return bool(row) and bool(row.get("owed"))


def key_of_row(row: typing.Any) -> dict[str, typing.Any]:
    """The key an act's row names when it pays an owed row: (rule, at, seq)."""
    return {"rule": row.get("rule"), "at": row.get("at"), "seq": row.get("seq")}


def install_sigterm() -> None:
    """A stop takes the `finally`'s path: SIGTERM raises SystemExit."""
    def _stop(signum: int, frame: typing.Any) -> None:
        raise SystemExit(0)
    signal.signal(signal.SIGTERM, _stop)


def unwritten_exit(n: int) -> int:
    """The job's red when rows could not be written: rc 1, naming `ledger-unwritten`."""
    print(f"FAIL  ledger-unwritten {n} decision row(s) did not land and are in the journal",
          file=sys.stderr, flush=True)
    return 1
