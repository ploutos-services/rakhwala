"""Rows held from a slow store, warmed and refreshed by a thread of the hold's own.

WHY THIS EXISTS AS ONE FILE. Every hold in this application asks the same store the same
way — the register's six tables, the estate's tables, the lease table, the outbound-door probe —
and a copy each of "if the TTL expired, go and read it now" is the wrong shape: with a store that
takes seconds per table, a caller who arrives after a TTL expired pays the whole read and every
other caller queues behind it.

THE RULES:

    the thread    started by the serving process's startup hook with nothing held, never by a
                  caller. One attempt per period, the budget per attempt, until the first hold
                  lands; then one attempt per period for the process's life.
    a held read   the rows in hand, at once. A hold is served past its `ttl` only when the
                  loop's last attempt failed. Nothing held: refused at once, `nothing held,
                  attempt N` — never a wait in front of a caller.
    fresh         `fresh()` never serves held rows: it joins the flight in progress, or starts
                  one under the budget, and the loop's next attempt is timed from it. A failed
                  fresh read is the module's own `unavailable`, by name.
    the budget    the attempt's deadline. The reader is handed it and honours it between
                  requests; its thread is joined at it and the attempt is failed by name. A
                  landing from an abandoned flight is dropped and counted (its generation).
    one-shots     a process with no started thread. One that calls a hold for itself reads it
                  once, under the budget, and holds what it read; one that calls a hold with
                  nothing seeded and must not read (the `register` job's reach read) calls
                  `wait_until_held(budget)`: one flight, refused by name past the budget.
    seeded        a hold seeded at `inf` (the seeded-store tests) starts no thread.

EVERY HOLD DECLARES FOUR NUMBERS of its own module: `ttl`, `budget`, a period `floor` at least the
reader's request timeout, and a requests-a-day `ceiling`. period = ttl − budget − the reader's
request timeout. A period at or under the floor, or a budget over the ttl, is red at start by
name; `--check` prints the numbers and is red by name over the ceiling.
"""

import collections.abc
import logging
import math
import threading
import time
import typing

import fault_log

logger = fault_log.logger


# Serving mode: set by the serving process's startup hook before any hold is started. In a
# one-shot process (the default) a hold with nothing held reads once for its caller.
SERVING = {"on": False}


class Held:
    """Rows from one store, held and refreshed by a thread of its own.

    `read(budget, on_table)` does the paging read and raises the owner's own error type;
    `unavailable(message)` builds the exception handed back when there is nothing to serve.
    Both belong to the module that owns the rows; this file is a policy, not a reader.
    """

    def __init__(self, name: str, read: collections.abc.Callable[..., typing.Any],
                 unavailable: collections.abc.Callable[..., typing.Any] | type, log: logging.Logger, ttl: float,
                 budget: float, floor: float, ceiling: int,
                 request_timeout: float, requests_per_attempt: int = 1, slow_read: float = 3.0, slow_table: float = 5.0,
                 reraise: bool = False) -> None:
        self.name = name
        self._read = read
        self._unavailable = unavailable
        self._log = log
        self.ttl = ttl
        self.budget = budget
        self.floor = floor
        self.ceiling = ceiling
        self.request_timeout = request_timeout
        self.requests_per_attempt = requests_per_attempt
        self.slow_read = slow_read
        self.slow_table = slow_table
        self.reraise = reraise
        self._lock = threading.Lock()
        self._landed = threading.Condition(self._lock)
        self.clear()

    # ── the numbers ──────────────────────────────────────────────────────────────────────
    @property
    def period(self) -> float:
        return self.ttl - self.budget - self.request_timeout

    def numbers(self) -> dict[str, typing.Any]:
        """What `--check` prints for this hold."""
        period = self.period
        a_day = (math.ceil(86400 / period) * self.requests_per_attempt) if period > 0 else None
        return {"hold": self.name, "ttl": self.ttl, "budget": self.budget, "floor": self.floor,
                "period": period, "requests_per_period": self.requests_per_attempt,
                "requests_a_day": a_day, "ceiling": self.ceiling}

    def problems(self) -> list[str]:
        """Red by name: the start-time reds and the ceiling."""
        n, out = self.numbers(), []
        if self.budget > self.ttl:
            out.append(f"{self.name}: its budget {self.budget}s exceeds its ttl {self.ttl}s")
        if n["period"] <= self.floor:
            out.append(f"{self.name}: its period {n['period']}s is at or under its floor "
                       f"{self.floor}s")
        if n["requests_a_day"] is not None and n["requests_a_day"] > self.ceiling:
            out.append(f"{self.name}: {n['requests_a_day']} requests a day exceeds its ceiling "
                       f"{self.ceiling}")
        return out

    # ── state ────────────────────────────────────────────────────────────────────────────
    def clear(self) -> None:
        with self._lock:
            self.at = 0.0
            self.rows: typing.Any = None
            self.last_error: Exception | None = None
            self.last_error_at, self.last_ok_at = 0.0, 0.0
            self.attempt = 0
            self.generation = 0
            self.abandoned_landings = 0
            self._flight: typing.Any = None            # (generation, started_at, done Event, box)
            self._next_at = 0.0
            self._seeded_inf = False
            self._thread: typing.Any = None
            self._stop = False

    def state(self) -> typing.Any:
        """What is held and what the last attempt did — a verdict, never the rows."""
        now = time.time()
        return {
            "hold": self.name,
            "held": self.rows is not None,
            "attempt": self.attempt,
            "age_seconds": None if self.rows is None else (
                None if math.isinf(self.at) else int(now - self.at)),
            "last_error": None if self.last_error is None else str(self.last_error),
            "last_error_seconds_ago": (None if self.last_error is None
                                       else int(now - self.last_error_at)),
            "last_ok_seconds_ago": (None if not self.last_ok_at
                                    else int(now - self.last_ok_at)),
            "abandoned_landings": self.abandoned_landings,
        }

    def warming_object(self) -> dict[str, typing.Any]:
        """The `{hold, attempt, last_error}` object health and a 503 body carry."""
        return {"hold": self.name, "attempt": self.attempt,
                "last_error": None if self.last_error is None else str(self.last_error)}

    def hold(self, rows: typing.Any, at: float | None = None) -> None:
        """Put rows in hand without a read. With at=inf the hold never reads and starts no
        thread — the seeded-store tests' arm."""
        with self._lock:
            self.rows = rows
            self.at = time.time() if at is None else at
            self._seeded_inf = at is not None and math.isinf(at)
            self._landed.notify_all()

    # ── the flight ───────────────────────────────────────────────────────────────────────
    def _timed(self, budget: float) -> typing.Any:
        started = time.time()
        slow = []

        def on_table(table: str, took: float) -> None:
            if took >= self.slow_table:
                slow.append((table, took))

        rows = self._read(budget, on_table)
        took = time.time() - started
        if took >= self.slow_read:
            self._log.warning("%s: %d set(s) read in %.1fs%s", self.name,
                              len(rows) if hasattr(rows, "__len__") else 0, took,
                              "" if not slow else " — slow table(s): " +
                              ", ".join(f"{t} {s:.1f}s" for t, s in slow))
        return rows

    def _fly(self, budget: float | None = None) -> tuple[bool, typing.Any]:
        """Join the flight in progress, or start one; wait for it to land or its deadline.

        Returns (ok, error). One flight at a time: a second caller joins the first."""
        budget = self.budget if budget is None else budget
        with self._lock:
            flight = self._flight
            if flight is None:
                self.generation += 1
                self.attempt += 1
                box: dict = {}
                done = threading.Event()
                flight = (self.generation, time.time(), done, box)
                self._flight = flight
                threading.Thread(target=self._run_flight, args=(flight, budget), daemon=True,
                                 name=f"{self.name}-flight-{self.generation}").start()
        _gen, started, done, box = flight
        if not done.wait(max(0.0, started + budget - time.time())):
            with self._lock:
                if self._flight is flight:
                    # THE DEADLINE: the attempt is failed by name and its generation abandoned;
                    # a landing after this is dropped and counted.
                    self._flight = None
                    self._next_at = time.time() + self.period
                    err = TimeoutError(f"did not finish within its {budget}s budget "
                                       f"(attempt {self.attempt})")
                    self.last_error, self.last_error_at = err, time.time()
                    box.setdefault("abandoned", True)
                    self._landed.notify_all()
            return False, self.last_error
        return box.get("ok", False), box.get("error")

    def _run_flight(self, flight: typing.Any, budget: float) -> None:
        _gen, started, done, box = flight
        try:
            rows = self._timed(budget)
            err = None
        except Exception as e:   # recorded, named
            logger.exception("store_cache: run_flight")
            rows, err = None, e
        with self._lock:
            if box.get("abandoned") or self._flight is not flight:
                self.abandoned_landings += 1
                done.set()
                return
            self._flight = None
            self._next_at = started + self.period
            if err is None:
                self.at, self.rows = time.time(), rows
                self.last_error, self.last_ok_at = None, time.time()
                box["ok"] = True
            else:
                self.last_error, self.last_error_at = err, time.time()
                box["ok"], box["error"] = False, err
                self._log.warning("%s: attempt %d failed (%s)%s", self.name, self.attempt, err,
                                  "" if self.rows is None else
                                  f" — the rows read {int(time.time() - self.at)}s ago stay in "
                                  f"service")
            self._landed.notify_all()
            done.set()

    # ── the loop ─────────────────────────────────────────────────────────────────────────
    def start(self) -> bool:
        """Start the warm thread — the serving process's startup hook calls this, and nothing
        else does. A hold seeded at inf starts nothing."""
        with self._lock:
            if self._seeded_inf or self._thread is not None:
                return False
            self._stop = False
            self._thread = threading.Thread(target=self._loop, daemon=True,
                                            name=f"{self.name}-loop")
            self._thread.start()
            return True

    def stop(self) -> None:
        with self._lock:
            self._stop = True

    def _loop(self) -> None:
        while True:
            with self._lock:
                if self._stop:
                    return
                wait = self._next_at - time.time()
            if wait > 0:
                time.sleep(min(wait, 1.0))
                continue
            self._fly()

    @property
    def started(self) -> bool:
        return self._thread is not None

    # ── reads ────────────────────────────────────────────────────────────────────────────
    def _refuse(self, why: typing.Any) -> None:
        if self.reraise and self.last_error is not None and why is self.last_error:
            raise why
        raise self._unavailable(why if isinstance(why, str) else str(why))

    def get(self) -> typing.Any:
        """The held rows, at once. Nothing held: refused at once in a serving process; read
        once for its own caller in a one-shot one."""
        rows = self.rows
        if rows is not None:
            return rows
        if self._seeded_inf:
            return rows
        if not self.started and not SERVING["on"]:
            _ok, err = self._fly()
            if self.rows is not None:
                return self.rows
            if self.reraise and err is not None:
                raise err
            raise self._unavailable(f"did not answer: {err}")
        raise self._unavailable(
            f"holds nothing yet: nothing held, attempt {self.attempt}"
            + (f" — {self.last_error}" if self.last_error else ""))

    def fresh(self) -> typing.Any:
        """A fresh read: never the held rows. Joins the flight in progress or starts one."""
        if self._seeded_inf:
            return self.rows
        ok, err = self._fly()
        if not ok:
            if self.reraise and err is not None:
                raise err
            raise self._unavailable(f"did not answer a fresh read: {err}")
        return self.rows

    def newest(self, read: collections.abc.Callable[..., typing.Any]) -> dict[str, list[dict[str, typing.Any]]] | None:
        """Rows got now by `read(budget)`, the caller's own read that takes no copy's answer, and
        held. A flight in progress began earlier and may bring a copy's rows, so its landing is
        dropped."""
        if self._seeded_inf:
            return self.rows
        try:
            rows = read(self.budget)
        except Exception as e:
            logger.exception("store_cache: newest")
            if self.reraise:
                raise
            raise self._unavailable(f"did not answer a read of its newest rows: {e}") from e
        with self._lock:
            self.at, self.rows = time.time(), rows
            self.last_error, self.last_ok_at = None, time.time()
            if self._flight is not None:
                _gen, _started, done, box = self._flight
                self._flight = None
                box.update(abandoned=True, ok=True)
                done.set()
            self._landed.notify_all()
        return rows

    def wait_until_held(self, budget: float | None = None) -> dict[str, list[dict[str, typing.Any]]]:
        """For a one-shot that calls a hold with nothing seeded: one flight, refused by name
        past the budget."""
        rows = self.rows
        if rows is None:
            _ok, err = self._fly(budget)
            rows = self.rows
            if rows is None:
                raise self._unavailable(f"was not held within {budget or self.budget}s: {err}")
        return rows
