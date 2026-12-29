"""History: readings a consumer needs over time, written behind the reach's loop.

    what a cycle queues   the rows of that cycle's own answered members read, keyed by each
                          member's key — never held readings or the composition. A key's row is
                          queued on the first cycle whose START is at least its type's
                          `history_seconds` after the start of the cycle that last queued it: the
                          cycle-start clock, the clock `tz` is aged by, never `as_of`, which is the
                          members read's end and moves with how long the read took.
    tz                    each row carries the gateway row's `tz` held when the rows are queued,
                          after the cycle's gateway read; a cycle whose `tz` is past its
                          `max_age_seconds` there queues nothing, and `--check` names the reach
                          and since when. A queued row is never dropped for `tz`'s age.
    the writer            one per reach whose devices declare `history_seconds`: a bounded queue
                          of CYCLES, each cycle its own many-row save, never merged with another. Depth `ceil(write timeout ÷ period) +
                          1`, the cycle in flight counted against it, or HISTORY_QUEUE_CYCLES
                          where that is larger; a full queue drops the
                          oldest cycle and counts it `history-lost`. A failed call is re-sent on
                          the next drain — the next cycle's, or one period later when none
                          comes — with the same rows, which are write-once by
                          `(key, as_of)` — and never dropped by a store that is away. A row
                          that can never be kept goes whole to the journal and is counted
                          lost; the other rows of its cycle are kept. `history-behind` is the
                          queue's length. The ledger's names, served per reach.

The thread is the writer's own, so a store that hangs costs the reach's loop nothing: one hang to
the timeout drops no cycle and ages no reading.
"""
import collections
import collections.abc
import datetime
import math
import os
import threading
import typing

import ledger

# THE WRITE TIMEOUT IS THE LEDGER'S, 15 s: at period 60 the depth is 2.
WRITE_TIMEOUT_SECONDS = ledger.WRITE_TIMEOUT_SECONDS


def _iso(t: float) -> str:
    return datetime.datetime.fromtimestamp(t, datetime.UTC).isoformat(timespec="seconds")


def depth_for(period: float | None, timeout: int = WRITE_TIMEOUT_SECONDS) -> int | None:
    """`ceil(write timeout ÷ period) + 1` — derived, never a number of the author's."""
    if not period:
        return None
    return math.ceil(timeout / period) + 1


def queue_cycles(raw: str | None) -> int | None:
    """The setting HISTORY_QUEUE_CYCLES as a number, or None when it is unset.

    Raises ValueError, by the setting's name, on anything but a whole number of at least 1."""
    raw = (raw or "").strip()
    if not raw:
        return None
    if not (raw.isascii() and raw.isdigit()) or int(raw) < 1:
        raise ValueError(f"HISTORY_QUEUE_CYCLES is {raw!r} — it is how many cycles of readings "
                         f"wait for the store, a whole number of at least 1")
    return int(raw)


def _put(rows: typing.Any) -> typing.Any:
    return ledger.HISTORY.put(rows, timeout=WRITE_TIMEOUT_SECONDS)


class Writer:
    """One reach's history writer."""

    def __init__(self, reach_key: str, put: collections.abc.Callable[..., typing.Any] | None = None,
                 timeout: int = WRITE_TIMEOUT_SECONDS) -> None:
        self.reach = reach_key
        self._put = put or _put
        self.timeout = timeout
        self.depth: int | None = None                # what the queue may hold
        self.derived: int | None = None              # the depth one hang to the timeout needs
        self.period: float | None = None
        self._q: collections.deque = collections.deque()
        self._cv = threading.Condition()
        self._thread: typing.Any = None
        self._kick = False
        self.lost = 0
        self.landed = 0
        self.last_error: str | None = None
        self.last_queued: dict[typing.Any, typing.Any] = {}            # key -> (cycle start, as_of) of the cycle that queued it
        self.tz_past_age_since: float | None = None    # when the held tz went past its age, while it is
        self.tz_problem: str | None = None           # the sentence `--check` prints, while it holds

    def set_period(self, period: float | None) -> None:
        d = depth_for(period, self.timeout)
        if d is not None:
            self.period = period
            self.derived = d
            self.depth = max(d, queue_cycles(os.environ.get("HISTORY_QUEUE_CYCLES")) or 0)

    def due(self, key: str, started: float, every: int) -> bool:
        """Is `key` due on the cycle that started at `started`? — the cycle-start clock."""
        last = self.last_queued.get(key)
        return last is None or started - last[0] >= every

    def queue(self, rows: list[dict[str, typing.Any]], started: float) -> int:
        """Queue one cycle's rows as one call. Returns how many rows were queued."""
        fresh = []
        for r in rows:
            last = self.last_queued.get(r["key"])
            if last is not None and last[1] == r["as_of"]:
                continue                 # a held as_of is never queued twice
            fresh.append(r)
        if not fresh:
            return 0
        for r in fresh:
            self.last_queued[r["key"]] = (started, r["as_of"])
        with self._cv:
            depth = self.depth or 1
            while len(self._q) >= depth:
                self._q.popleft()
                self.lost += 1
            self._q.append(fresh)
            self._kick = True
            self._cv.notify()
        self._start()
        return len(fresh)

    def tz_aged(self, since: float | None, why: str) -> None:
        self.tz_past_age_since = since
        self.tz_problem = why

    def tz_ok(self) -> None:
        self.tz_past_age_since = None
        self.tz_problem = None

    def behind(self) -> int:
        with self._cv:
            return len(self._q)

    def _start(self) -> None:
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._run, name=f"history-{self.reach}",
                                            daemon=True)
            self._thread.start()

    def flush_once(self) -> int:
        """Send every queued cycle once, oldest first; stop at the first the store does not
        take, which stays queued for the next drain. Returns how many cycles landed."""
        n = 0
        while True:
            with self._cv:
                if not self._q:
                    return n
                rows = self._q[0]
            try:
                self._put(rows)
            except ledger.StoreUnavailable as e:
                self.last_error = str(e)
                return n
            except ledger.RowsRefused as e:
                self.lost += ledger.give_up(e)
            with self._cv:
                if self._q and self._q[0] is rows:
                    self._q.popleft()
            self.landed += 1
            self.last_error = None
            n += 1

    def _run(self) -> None:
        # THE NEXT DRAIN IS THE NEXT CYCLE'S QUEUE, or one period later while cycles wait: a
        # gateway that went silent queues nothing, and the backlog must still reach the store.
        while True:
            self.flush_once()
            with self._cv:
                while not self._kick:
                    waiting = bool(self._q)
                    if not self._cv.wait(self.period if waiting else None) and waiting:
                        break
                self._kick = False

    def health(self) -> dict[str, typing.Any]:
        return {"history-behind": self.behind(), "history-depth": self.depth,
                "history-depth-derived": self.derived, "history-lost": self.lost,
                "history-error": self.last_error,
                "history-tz-past-age-since": (_iso(self.tz_past_age_since)
                                              if self.tz_past_age_since is not None else None),
                **({"history-tz": self.tz_problem} if self.tz_problem else {})}
