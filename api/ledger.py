"""The ledgers: every command that may have reached a device and every decision, one row each, written behind.

THE DOOR MINTS THE REFERENCE AND THE TIME. `ledger_ref` and `at` — the act's own time — are
minted before the driver is called (`Command`), and an accepted act's outcome carries the
reference whether or not the row has landed. A report ages a device by `at`, never by the store's
`created`, which is when the row landed: behind a store that was down they differ by the outage.

ONE DESTINATION: the owner's acts (entry `api`) are rows of `ha_command_ledger`, queued on a writer
of the door's own and re-sent until each is saved. A row is write-once, so a re-send lands once.

THE LOGIC'S DECISION ROWS are the same writer over another table (`Store`, `LOGIC`), and its
read-back with the same key. How a row is kept is keep.py's (design rakhwala-khajana).

A ROW THE STORE CAN NEVER KEEP is written whole to the journal, counted lost and dropped, so one bad
row holds up nothing (`RowsRefused`). A store that is away refuses nobody: the row waits.

THE QUEUE HAS A NAMED DEPTH and a full queue loses the OLDEST row: the act is still answered,
that row is written whole to the journal and counted `ledger-lost`. 1,000 rows is the author's
number, stated as that — no act rate is declared to derive one from. `ledger-behind` is
the queue's length, served on the health body and read by `api --check`.
"""

import collections
import collections.abc
import datetime
import functools
import json
import sys
import threading
import time
import typing
import urllib.parse
import uuid

import keep
import keep_once
import keep_wire
import refusals

import request_trace

# THE DECLARED REFUSAL NAMES, served here so the logic's one `api/` import carries them.
REFUSALS = refusals.NAMES

QUEUE_DEPTH = 1000
TABLE = "ha_command_ledger"
RETRY_SECONDS = 30
WRITE_TIMEOUT_SECONDS = 15

# The columns of a ledger row.
COLUMNS = ("ledger_ref", "at", "identity", "by", "device", "verb", "params", "outcome",
           "verified_by")


def now() -> typing.Any:
    return datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds")


def mint() -> tuple[str, str]:
    """(ledger_ref, at) — minted by the door before the driver is called, never by the store."""
    return uuid.uuid4().hex, now()


def verified_by(result: dict[str, typing.Any]) -> str | None:
    """What verified the act: the verify read's as_of, `not-waited`, or None."""
    if result.get("verify_error") == "not-waited":
        return "not-waited"
    if result.get("verified") is not None:
        return result.get("verified_at")
    return None


def outcome_of(result: dict[str, typing.Any]) -> dict[str, typing.Any]:
    """The outcome as the row keeps it — the door's own answer, minus the wire's raw payload,
    which can carry a vendor's echo of a credential-shaped value and proves nothing the verdict
    does not already say."""
    keep = ("accepted", "reason", "reason_means", "verified", "verify_error", "verify",
            "requires", "state", "route")
    return {k: result.get(k) for k in keep if k in result}


def row_for(result: dict[str, typing.Any], ledger_ref: str, at: str, identity: str, by: str) -> dict[str, typing.Any]:
    return {
        "ledger_ref": ledger_ref,
        "at": at,
        "identity": identity,
        "by": by,
        "device": result.get("device"),
        "verb": result.get("verb"),
        "params": result.get("params") or {},
        "outcome": outcome_of(result),
        "verified_by": verified_by(result),
    }


# ── THE STORE, PER TABLE ─────────────────────────────────────────────────────────────────────
#
# Each table has the role that writes it and the role that reads it, and a role its own key, so a
# key that leaks from one process writes only that process's table.

class StoreUnavailable(Exception):
    """The store did not take or serve this request this time; the caller tries again."""


class RowsRefused(Exception):
    """These rows can never be kept: `rows`, [(row, why)]. Every other row of the call was saved."""

    def __init__(self, rows: list[tuple[dict[str, typing.Any], str]]) -> None:
        self.rows = rows
        super().__init__("; ".join(why for _row, why in rows[:3]))


def give_up(refused: 'RowsRefused') -> int:
    """A refused row's one trace: whole on the journal, where someone can still import it."""
    for row, why in refused.rows:
        print(request_trace.prefix() + f"ledger-refused {why} " + json.dumps(row, sort_keys=True),
              file=sys.stderr, flush=True)
    return len(refused.rows)


# The conditions a query may carry beside `column=value`, in khajana's words.
_BOUNDS = {"from.": ">=", "to.": "<="}


class Store:
    """One table: its writer's save and its reader's get."""

    def __init__(self, table: str, writes: str, reads: str | None = None, timeout: int = WRITE_TIMEOUT_SECONDS) -> None:
        self.table = table
        self.writes = writes
        self.reads = reads or writes
        self.timeout: typing.Any = timeout

    def _asked(self, act: collections.abc.Callable[..., typing.Any], *a: typing.Any, **k: int | str) -> typing.Any:
        import environment
        try:
            return act(*a, **k)
        except (keep_wire.KeepError, environment.StoreWorldRefusal) as e:
            raise StoreUnavailable(str(e)) from e

    def put(self, row: typing.Any, timeout: typing.Any = None) -> typing.Any:
        """Save one write-once row, or a list in one call. Raises RowsRefused, after the rest are
        saved, for the rows that can never be."""
        rows = row if isinstance(row, list) else [row]
        bad = self._asked(keep_once.once, self.table, rows, self.writes, timeout=timeout or self.timeout)
        if bad:
            raise RowsRefused(bad)

    def put_day(self, row: dict[str, typing.Any], timeout: typing.Any = None) -> dict[str, typing.Any]:
        """Save one row of a table that changes, whole, over the one with its key."""
        return self._asked(keep.upsert, self.table, row, role=self.writes,
                           timeout=timeout or self.timeout)

    def get(self, query: str, timeout: float | None = None) -> dict[str, typing.Any]:
        """{"data": rows, "total": how many are known of} for a query: `column=value`,
        `from.column=v`, `to.column=v`, `order` (comma between, `-` for descending), `limit`,
        `offset`."""
        where, order, limit, skip = [], [], 1000, 0
        for k, v in urllib.parse.parse_qsl(query, keep_blank_values=True):
            if k == "order":
                order = v.split(",")
            elif k == "limit":
                limit = int(v)
            elif k == "offset":
                skip = int(v)
            else:
                bound = next((b for b in _BOUNDS if k.startswith(b)), None)
                where.append([k.removeprefix(bound or ""), _BOUNDS.get(bound or "", "="), v])
        rows, more = self._asked(self._page, where, order, limit, skip, timeout or self.timeout)
        return {"data": rows, "total": skip + len(rows) + (1 if more else 0)}

    def _page(self, where: list[list[str]], order: list[str], limit: int, skip: int,
              timeout: float) -> tuple[list[dict[str, typing.Any]], bool]:
        return keep.page(self.table, where, order, limit, skip, role=self.reads, timeout=timeout)


def _cell_text(name: str, row: dict[str, typing.Any]) -> str:
    return str(row.get(name) or "")


class _Devices(Store):
    """The register's devices, for `solar-day`: a device's type may be a person's word, which lies
    over the row, so the rows are got whole and chosen from here. READ ONLY: a device is saved by
    `register_publish.py`, which grades it first."""

    def put(self, row: typing.Any, timeout: typing.Any = None) -> typing.Any:
        raise StoreUnavailable(f"{self.table} is saved by the register alone")

    put_day = put

    def _page(self, where: list[list[str]], order: list[str], limit: int, skip: int, timeout: float) -> tuple[typing.Any, bool]:
        rows = keep.rows({"d": self.table}, role=self.reads, timeout=timeout)["d"]
        rows = [r for r in rows if all(str(r.get(c)) == v for c, _op, v in where)]
        for c in reversed(order):
            name = c.lstrip("-")
            rows.sort(key=functools.partial(_cell_text, name), reverse=c.startswith("-"))
        return rows[skip:skip + limit], len(rows) > skip + limit


# The api writes the command ledger; `command-check --report`, a logic entry, reads it.
OWNER = Store(TABLE, writes="api", reads="logic")

# HISTORY: the owner's reach writers save many rows a call; `solar-day` reads it.
HISTORY_TABLE = "ha_history"
HISTORY = Store(HISTORY_TABLE, writes="api", reads="jobs")

# The two tables `solar-day` touches beside it: its own, and the register's CT rows.
SOLAR_DAYS = Store("solar_day", writes="jobs")
REGISTER_DEVICES = _Devices("ha_device", writes="jobs")

# THE LOGIC'S: its key writes the decision ledger and reads its own rows back.
DECISION_TABLE = "ha_decision_ledger"
DECISION_DEPTH = 100
LOGIC = Store(DECISION_TABLE, writes="logic")

# The decision row's columns.
DECISION_COLUMNS = ("rule", "at", "seq", "subject", "on", "readings", "decision", "ledger_ref",
                    "non_act", "reason", "complete", "alerted", "retry", "owed", "pays")


def _put(row: dict[str, typing.Any], timeout: int = WRITE_TIMEOUT_SECONDS) -> typing.Any:
    """The owner's command-ledger PUT."""
    return OWNER.put(row, timeout=timeout)


PAGE = 1000


def read_rows(timeout: int = WRITE_TIMEOUT_SECONDS, fetch: typing.Any = None) -> list[typing.Any]:
    """Every row of the command ledger, in the order the acts were made — the read
    `command-check --report` makes. Raises StoreUnavailable by name; `fetch(query) -> body`
    replaces the store for the suite."""
    fetch = fetch or (lambda query: OWNER.get(query, timeout=timeout))
    rows: list = []
    offset = 0
    while True:
        body = fetch(f"order=at,ledger_ref&limit={PAGE}&offset={offset}")
        page = body.get("data") or []
        rows.extend(page)
        offset += len(page)
        if not page or offset >= int(body.get("total") or 0):
            return rows


# THE READ-BACK'S ONE QUERY: `rule` and `subject` equal, the newest first. Two decisions of
# one instant are told apart by `seq`. It asks for TWO rows so the answer can be checked.
def newest_query(rule: str, subject: str) -> str:
    return urllib.parse.urlencode({"rule": rule, "subject": subject, "order": "-at,-seq",
                                   "limit": 2})


def _decoded(row: dict[str, typing.Any]) -> dict[str, typing.Any]:
    for k in ("on", "readings", "decision", "owed", "pays"):
        v = row.get(k)
        if isinstance(v, str):
            try:
                row[k] = json.loads(v)
            except ValueError:
                pass   # a cell that is no JSON is given as the text it is
    return row


def read_newest(rule: str, subject: str, timeout: float = WRITE_TIMEOUT_SECONDS, store: 'Store | None' = None) -> dict[str,
                typing.Any] | None:
    """The newest decision row of one subject of one rule, or None where it has none.

    AN ANSWER THE STORE DID NOT FILTER IS REFUSED, never taken as memory: a row of another rule or
    subject, more rows than asked, or rows not newest-first is `StoreUnavailable` by name — so a
    store without the filter reads as memory unreadable, and the rule acts as with none."""
    body = (store or LOGIC).get(newest_query(rule, subject), timeout=timeout)
    rows = body.get("data") or []
    if len(rows) > 2 or any(r.get("rule") != rule or r.get("subject") != subject for r in rows):
        raise StoreUnavailable(f"the store did not filter on rule {rule!r} and subject "
                               f"{subject!r}: {len(rows)} row(s), not this "
                               f"subject's — refused as memory")
    if len(rows) == 2 and (str(rows[0].get("at")), int(rows[0].get("seq") or 0)) < \
            (str(rows[1].get("at")), int(rows[1].get("seq") or 0)):
        raise StoreUnavailable(f"the store did not order {rule!r}/{subject!r} by `at` "
                               f"descending — refused as memory")
    return _decoded(rows[0]) if rows else None


class Writer:
    """A ledger writer: a bounded queue, one thread, re-sent until each row lands. The owner's is
    `WRITER`; the logic makes its own with the logic's store and a depth of 100."""

    def __init__(self, put: collections.abc.Callable[..., typing.Any] | None = None, depth: int = QUEUE_DEPTH,
                 retry_seconds: int = RETRY_SECONDS,
                 name: str = "command-ledger") -> None:
        self._put = put or _put
        self.name = name
        self.depth = depth
        self.retry_seconds = retry_seconds
        self._q: collections.deque = collections.deque()
        self._cv = threading.Condition()
        self.lost = 0
        self.landed = 0
        self.last_error: str | None = None
        self._thread: typing.Any = None
        # ONE SENDER AT A TIME. The thread and an exit's flush() both drain this queue; each took
        # the head row and sent it, so a row was written twice and the second copy could land
        # after flush() had returned: tests-arrive-rule counted one row more than was decided.
        self._send = threading.Lock()

    def enqueue(self, row: dict[str, typing.Any]) -> None:
        with self._cv:
            if len(self._q) >= self.depth:
                oldest = self._q.popleft()
                self.lost += 1
                # THE ROW IS WRITTEN WHOLE TO THE JOURNAL, so a lost row is a line someone can
                # still import — never a silent gap in the ledger.
                print(request_trace.prefix() + "ledger-lost "
                      + json.dumps(oldest, sort_keys=True), file=sys.stderr, flush=True)
            self._q.append(row)
            self._cv.notify()
        self._start()

    def behind(self) -> int:
        with self._cv:
            return len(self._q)

    def _start(self) -> None:
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._run, name=self.name, daemon=True)
            self._thread.start()

    def flush_once(self) -> int:
        """Try every queued row once, in order; stop at the first the store does not take.
        Returns how many landed. The thread calls this; the suite calls it directly. A second
        caller waits for the first, so a row is sent by one of them and once."""
        with self._send:
            return self._flush_once()

    def _flush_once(self) -> int:
        n = 0
        while True:
            with self._cv:
                if not self._q:
                    return n
                row = self._q[0]
            try:
                self._put(row)
            except StoreUnavailable as e:
                self.last_error = str(e)
                return n
            except RowsRefused as e:
                self.lost += give_up(e)
                with self._cv:
                    if self._q and self._q[0] is row:
                        self._q.popleft()
                continue
            with self._cv:
                if self._q and self._q[0] is row:
                    self._q.popleft()
            self.landed += 1
            self.last_error = None
            n += 1

    def flush(self, budget: float, pause: float = 1.0) -> list[dict[str, typing.Any]]:
        """Try until the queue is empty or `budget` seconds have passed — a logic process's exit
. Returns the rows still queued: the caller journals them and names the count."""
        end = time.monotonic() + budget
        while True:
            self.flush_once()
            if not self.behind() or time.monotonic() >= end:
                return self.queued()
            time.sleep(min(pause, max(0.0, end - time.monotonic())))

    def queued(self) -> list[dict[str, typing.Any]]:
        with self._cv:
            return list(self._q)

    def _run(self) -> None:
        while True:
            self.flush_once()
            with self._cv:
                if self._q:
                    self._cv.wait(self.retry_seconds)
                else:
                    self._cv.wait()

    def health(self) -> dict[str, typing.Any]:
        return {"ledger-behind": self.behind(), "ledger-lost": self.lost,
                "ledger-error": self.last_error}


WRITER = Writer()


class Command:
    """One command, from before its driver is called to its one row.

        with Command(identity, by) as command:      the row is queued where the block ends

    `accepted` in the row's outcome: true, the device or its vendor took it; false, it said no; null, no answer
    came or the call failed, and THE DEVICE MAY HAVE ACTED. What this program refused itself leaves no row, and
    the refusal's mark says which that is (refusals.NAMES)."""

    def __init__(self, identity: str = "", by: str = "") -> None:
        self.identity, self.by = identity, by
        self.dest: str | None = None
        self.ref = self.at = ""
        self.result: dict[str, typing.Any] = {}

    def leaves(self, dest: str, device: str, verb: str, params: dict[str, typing.Any], route: dict[str, typing.Any]) -> None:
        """Called just before the driver is. The line is all that is left by a server that dies while it waits."""
        self.dest = dest
        self.ref, self.at = mint()
        self.result = {"device": device, "verb": verb, "params": params, "route": route, "accepted": None}
        print(request_trace.prefixed(f"{self.at} act sent {self.ref}: {verb} on {device!r}, asked by "
                                     f"{self.identity!r} as {self.by!r}"), file=sys.stderr, flush=True)

    def answered(self, result: dict[str, typing.Any]) -> None:
        """The driver's answer. The read-back is graded in the same dict, so the row has it too."""
        self.result = result

    def __enter__(self) -> typing.Self:
        return self

    def __exit__(self, _kind: object, e: BaseException | None, _tb: object) -> None:
        if not self.ref or (e is not None and not self._ended_by(e)):
            return
        if self.result["accepted"]:
            self.result["ledger_ref"] = self.ref
        if self.dest == "ledger":
            WRITER.enqueue(row_for(self.result, self.ref, self.at, self.identity, self.by))

    def _ended_by(self, e: BaseException) -> bool:
        """The failure, put into the outcome. False where this program refused the command and sent nothing.
        An unforeseen failure gives its type and none of its text, which nobody has read for a secret."""
        if self.result["accepted"] is not None:
            self.result["verify_error"] = f"the read-back failed ({type(e).__name__})"
        elif isinstance(e, refusals.Refused):
            if refusals.NAMES.get(e.reason) == refusals.NEVER:
                return False
            self.result["reason"] = e.reason
            if e.reason == "device-declined":
                self.result.update(accepted=False, reason_means=e.detail)
        elif isinstance(e, refusals.NotConfigured):
            return False
        else:
            self.result["reason"] = type(e).__name__
        return True
