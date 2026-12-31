"""One process, and per owned reach one session, one lock, one loop thread and one bounded queue
.

    the loop      one refresh thread per owned reach. Each cycle reads, on the reach's one
                  session and under its lock one exchange at a time: the gateway's `members`
                  where the reach is a routed gateway's, then every route on the reach of every
                  device the composition puts there. It holds per device a reading per route —
                  each field `(value, as_of, source)` — and measures the cycle it achieves.
    the lock      covers one wire exchange: a loop's read, an act's `requires` read, its write,
                  its verify. Released for an act's settle.
    the queue     `fresh=true` reads and acts in flight on the reach, bounded by the depth: the
                  reach's device count plus one, derived from the reach's own held inputs when
                  they first hold and re-derived after. Past it an entry is `busy`; before the
                  depth exists it is `warming`, naming the reach. Compared at admission alone.
    the pool      the threads a handler hands a wire exchange to. Its tokens are the sum of the
                  derived depths, plus one per store hold, plus one per front hold, re-set at
                  every derivation. Loops, warm threads, history and mirror threads take none.
    history       where a type on the reach declares `history_seconds`, a writer of the reach's
                  own behind its loop (history.py).
    the session   a reach whose driver row declares `session: held` holds the object its
                  driver's sign-in arm returns, handed to every call on the reach until a
                  re-login replaces it. `per-exchange` holds nothing.

Drivers stay synchronous; the thread per reach makes that safe. A held read is served from
memory on the event loop and never touches a reach lock.
"""
import asyncio
import collections.abc
import concurrent.futures
import datetime
import logging
import re
import threading
import time
import typing

import wire

import fault_log
import redact
import request_trace

logger = fault_log.logger
went_on_logger = fault_log.went_on_logger

_log = logging.getLogger("rakhwala")

# The first cycle of a reach that does not end inside this is `failed`, never `warming` after it.
FIRST_CYCLE_TIMEOUT_SECONDS = 180
# A reach whose period cannot be derived (every field `meta`, or no device) still cycles its
# members reading at this pace, so a gateway's composition input stays in date.
UNDERIVED_PERIOD_SECONDS = 300
# A reach that cannot cycle yet (its composition has not held) asks again after this, not after a
# period. Memory only: the composition is a read of held inputs, so asking costs no vendor.
NOT_YET_RETRY_SECONDS = 2

# The pool's thread count is its tokens; this is only the executor's ceiling.
POOL_THREADS_CEILING = 256


def now_iso(t: float | None = None) -> str:
    return datetime.datetime.fromtimestamp(time.time() if t is None else t,
                                           datetime.UTC).isoformat(timespec="seconds")


class Busy(Exception):
    """The reach's queue is at its depth."""


class Warming(Exception):
    """The reach's depth does not exist yet."""


# ── the fair lock ─────────────────────────────────────────────────────────────────────

class FairLock:
    """The reach's lock, taken in arrival order: N waiters take it in the order they came, so a
    take waits behind at most the entries ahead of it — the bound the ceiling is computed on."""

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._next = 0
        self._serving = 0
        self.order: list[typing.Any] = []                  # the tickets in the order they took the lock

    def acquire(self) -> bool:
        with self._cond:
            ticket = self._next
            self._next += 1
            while ticket != self._serving:
                self._cond.wait()
            self.order.append(ticket)
            return True

    def release(self) -> None:
        with self._cond:
            self._serving += 1
            self._cond.notify_all()

    def locked(self) -> bool:
        with self._cond:
            return self._serving != self._next

    def __enter__(self) -> bool:
        return self.acquire()

    def __exit__(self, *a: object) -> None:
        self.release()


# ── the pool ─────────────────────────────────────────────────────────────────────────────────

class Pool:
    """The handler pool: tokens set from the derived depths, taken on the event loop before a
    wire exchange is handed to a thread. Never the loop's default executor."""

    def __init__(self) -> None:
        self.tokens = 0
        self.in_use = 0
        self.executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=POOL_THREADS_CEILING, thread_name_prefix="rakhwala-pool")
        self._cond: asyncio.Condition | None = None
        self._loop: asyncio.AbstractEventLoop | None = None

    def set_tokens(self, n: int) -> None:
        """Called from any thread; waiters on the loop are woken to see the new number."""
        self.tokens = n
        if self._loop is not None and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._schedule_wake)

    def _schedule_wake(self) -> None:
        asyncio.ensure_future(self._wake())

    async def _wake(self) -> None:
        cond = self._condition()
        async with cond:
            cond.notify_all()

    def _condition(self) -> asyncio.Condition:
        """The condition of the loop that is running: one process serves one loop, and a
        condition is bound to the loop that made it."""
        loop = asyncio.get_running_loop()
        if self._cond is None or self._loop is not loop:
            self._cond = asyncio.Condition()
            self._loop = loop
        return self._cond

    async def run(self, fn: collections.abc.Callable[..., typing.Any], *args: typing.Any) -> typing.Any:
        """Take a token, run `fn` on a pool thread, give the token back."""
        cond = self._condition()
        async with cond:
            await cond.wait_for(lambda: self.in_use < self.tokens)
            self.in_use += 1
        try:
            return await asyncio.get_running_loop().run_in_executor(self.executor, request_trace.carried(fn),
                                                    *args)
        finally:
            async with cond:
                self.in_use -= 1
                cond.notify_all()


# ── one reach ────────────────────────────────────────────────────────────────────────────────

_HARDWARE_ADDRESS = re.compile(r"(?i)(?:mac:)?\b[0-9a-f]{2}(?::[0-9a-f]{2}){5}\b")


class Told:
    """An error's text on a reach. Health serves it to anybody, so it is kept without a credential, and served without a device."""

    def __set_name__(self, owner: type, name: str) -> None:
        self.name = "_" + name

    def __get__(self, reach: 'Reach', owner: type | None = None) -> str | None:
        return self if reach is None else getattr(reach, self.name)

    def __set__(self, reach: 'Reach', text: str | None) -> None:
        setattr(reach, self.name, redact.redact_secrets(text) if isinstance(text, str) else text)


class Reach:
    last_error = Told()
    members_error = Told()

    def __init__(self, key: str, runtime: typing.Any) -> None:
        self.key = key
        self.runtime = runtime
        self.lock = FairLock()
        self.depth: int | None = None
        self.admitted = 0
        self.tokens: dict[str, asyncio.Lock] = {}                 # device key -> asyncio.Lock, write to verify
        self.readings: dict[typing.Any, dict[str, typing.Any]] = {}               # (device key, driver) -> {"at", "state", "error"}
        self.members: dict[str, typing.Any] | None = None              # {"value", "as_of", "source"} on a routed gateway reach
        self.members_error = None
        self.session: typing.Any = None
        self.drop_cause: str | None = None           # why the held session was dropped; a sign-in clears it
        self.wait_until: float | None = None           # the end of the hour after a refused token
        self.floor_until: float | None = None          # the end of a sign-in floor a read met
        self.sign_ins = 0
        self.meta: dict[str, dict[str, typing.Any]] = {}                   # device key -> {"answered", "fields", "as_of", "error"}
        self.last_answered: dict[str, float] = {}          # device key -> time of the last answered read
        self.last_write: dict[str, float] = {}             # device key -> time the door last wrote it
        self.cycles = 0
        self.cycle_seconds: float | None = None
        self.period: float | None = None
        self.state = "warming"
        self.last_error = None
        self.failed_keys: set[str] = set()   # each device whose exchange has failed, for `_told_to_anybody`
        self.started_at: float | None = None
        self._prev_answered: bool | None = None
        self._stop = False
        self._thread: threading.Thread | None = None
        self.max_depth_seen = 0
        self.stream: dict[str, typing.Any] | None = None               # a pushed reach's stream counts, for health
        self.mirror: typing.Any = None               # the reach's credential mirror, behind its loop
        self.asleep: set[str] = set()              # device keys whose sleeping route went unanswered
        self.undeclared: dict[typing.Any, typing.Any] = {}             # type -> keys a driver served that the type declares not
        self.recorder = wire.Recorder()  # the latest raw answer per recording key
        self.cycle_started: float | None = None        # the start of the cycle in flight (the health stamps)
        self.event_sink: collections.abc.Callable[..., typing.Any] | None = None           # a pushed reach's (output id, value, at) -> stamp
        self.held_acts = 0               # acts that rode the held connection
        self.listing_houses: int | None = None       # the houses the reach's last listing spanned
        self.ceilings: dict[str, typing.Any] = {}               # per type and verb: the action's ceilings
        self.gateway_attempts: dict[str, float] = {}       # device key -> the last gateway read's attempt
        self.event_keys: dict[typing.Any, typing.Any] = {}   # a pushed reach's output id -> key
        self.history: typing.Any = None              # the reach's history writer, where a type declares one

    # ── wire, under the lock ───────────────────────────────────────────────────────────────
    def exchange(self, fn: collections.abc.Callable[..., typing.Any], *args: tuple[typing.Any, ...]) -> dict[str,
                 typing.Any] | tuple[typing.Any, dict[str, typing.Any] | None] | None:
        """One wire exchange on this reach: the lock for the exchange alone."""
        with self.lock:
            return fn(*args)

    # ── the session ────────────────────────────────────────────────────────────────────────
    def held_session(self, sign_in: collections.abc.Callable[..., typing.Any], values: dict[str, typing.Any]) -> typing.Any:
        """The held session object, signing in when there is none or it has expired. The drop's
        cause is handed to the sign-in arm, which bypasses a token cache on that cause alone; a
        sign-in that lands clears it, and ends any wait."""
        s = self.session
        if s is None or (hasattr(s, "expired") and s.expired()):
            try:
                self.session = sign_in(dict(values, cause=self.drop_cause))
            except wire.WireFailure as e:
                self.note_until(e)
                raise
            self.sign_ins += 1
            self.drop_cause = None
            self.wait_until = None
            if self.event_sink is not None and hasattr(self.session, "on_event"):
                # A PUSHED REACH: the held connection's events stamp their keys.
                self.session.on_event = self.event_sink
        return self.session

    def note_until(self, e: typing.Any) -> None:
        """A refusal's clock, kept by kind: the token's hour, or the sign-in floor's end."""
        until = getattr(e, "until", None)
        if not until:
            return
        if getattr(e, "cost", None) in ("token-refused", "token-wait"):
            self.wait_until = until
        elif getattr(e, "cost", None) == "sign-in-floor":
            self.floor_until = until

    def waiting(self, now: float | None = None) -> bool:
        """The hour after a refused token runs: nothing is sent on the reach."""
        return self.wait_until is not None and (now or time.time()) < self.wait_until

    def drop_session(self, cause: str | None = None) -> None:
        """A re-login replaces the held object at the next exchange; `cause` goes with it."""
        if cause is not None:
            self.drop_cause = cause
        s, self.session = self.session, None
        close = getattr(s, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                went_on_logger.exception("reaches: drop_session")

    # ── the loop ───────────────────────────────────────────────────────────────────────────
    def start(self) -> None:
        if self._thread is None:
            self.started_at = time.time()
            self._thread = threading.Thread(target=self._run, daemon=True,
                                            name=f"reach-{self.key}")
            self._thread.start()

    def stop(self) -> None:
        self._stop = True

    def _run(self) -> None:
        # A MIRRORED CACHE ABSENT AT START IS RESTORED FIRST, under the restore's own
        # deadline; the reach's first cycle clock starts after it returns.
        if self.mirror is not None:
            self.mirror.restore()
            self.mirror.start()
        while not self._stop:
            t0 = time.time()
            self.cycle_started = t0
            try:
                answered = self.runtime.cycle(self)
                self.last_error = None if answered else (self.last_error or "unanswered")
            except Exception as e:   # a verdict
                logger.exception("reaches: run")
                answered, self.last_error = False, f"{type(e).__name__}: {e}"
            took = time.time() - t0
            was = self.state
            if answered is None:
                # The reach could not cycle yet: the composition that puts devices on it has
                # not held. Warming, until the first-cycle timeout makes it failed.
                if time.time() - (self.started_at or t0) >= FIRST_CYCLE_TIMEOUT_SECONDS:
                    self.state = "failed"
                    self.last_error = self.last_error or "the reach's inputs never held"
            else:
                self.cycles += 1
                self.cycle_seconds = took
                if answered:
                    self.state = "held"
                else:
                    self.state = "failed"
                self._prev_answered = answered
            if self.state != was:
                # A REACH CHANGING ITS VERDICT IS A JOURNAL LINE: what it last said, once
                # per change — never per cycle, and never a value.
                _log.warning("reach %s: %s -> %s%s", self.key, was, self.state,
                             f" — {self.last_error}" if self.last_error else "")
            if self.mirror is not None:
                self.mirror.nudge()
            period = self.period or UNDERIVED_PERIOD_SECONDS
            if answered is None:
                # NOT YET ABLE TO CYCLE — the inputs that put devices on the reach have not held.
                # Asked again shortly, never a whole period later: the reach's first cycle is
                # what its first-cycle timeout bounds, and waiting a period here spent it idle.
                period = NOT_YET_RETRY_SECONDS
            wake = t0 + period
            while not self._stop and time.time() < wake:
                time.sleep(min(1.0, max(0.0, wake - time.time())))

    # ── the queue ──────────────────────────────────────────────────────────────────────────
    def admit(self) -> None:
        """On the event loop: take a slot or refuse, before any thread is taken."""
        if self.depth is None:
            raise Warming(f"{self.key} is warming: its own inputs have not held, so its depth "
                          f"does not exist yet")
        if self.admitted >= self.depth:
            raise Busy(f"{self.key} has {self.admitted} entries in flight at its depth "
                       f"{self.depth}")
        self.admitted += 1
        self.max_depth_seen = max(self.max_depth_seen, self.admitted)

    def release(self) -> None:
        self.admitted -= 1

    def token(self, device_key: str) -> asyncio.Lock:
        lk = self.tokens.get(device_key)
        if lk is None:
            lk = self.tokens[device_key] = asyncio.Lock()
        return lk

    # ── what is held ──────────────────────────────────────────────────────────────────────
    def verdict(self) -> str:
        """warming | held | failed — a first cycle past its timeout is failed, never warming."""
        if (self.state == "warming" and self.started_at is not None
                and time.time() - self.started_at >= FIRST_CYCLE_TIMEOUT_SECONDS):
            return "failed"
        return self.state

    def _told_to_anybody(self) -> str | None:
        """The last error for the open health page: the reason stays, the device it is about is not named."""
        text = self.last_error
        if not text:
            return text
        for key in sorted({k for k, _driver in self.readings} | set(self.meta) | self.asleep | self.failed_keys, key=len, reverse=True):
            text = text.replace(key, "a device")
        return _HARDWARE_ADDRESS.sub("a device", text)

    def health(self) -> dict[str, typing.Any]:
        return {"reach": self.key, "state": self.verdict(), "period": self.period,
                "cycle_seconds": None if self.cycle_seconds is None
                else round(self.cycle_seconds, 3),
                "cycles": self.cycles, "depth": self.depth, "admitted": self.admitted,
                "last_error": self._told_to_anybody(),
                "session": ("held" if self.session is not None else None),
                "token_wait_until": (now_iso(self.wait_until) if self.waiting() else None),
                "sign_in_floor_until": (now_iso(self.floor_until) if self.floor_until
                                        and self.floor_until > time.time() else None),
                "sign_ins": self.sign_ins, **({"stream": self.stream} if self.stream else {}),
                # A `meta` FIELD WHOSE IDENTITY READ HAS NOT ANSWERED, and a device that sleeps: how many, and never
                # which, for this page is open to anybody.
                "meta_unanswered": sum(not m.get("answered") for m in self.meta.values()),
                "asleep": len(self.asleep),
                **({"listing_houses": self.listing_houses}
                   if self.listing_houses is not None else {}),
                **({"ceilings": self.ceilings} if self.ceilings else {}),
                **({"held_acts": self.held_acts}
                   if hasattr(self.session, "on_event") or self.held_acts else {}),
                "undeclared": {t: list(v) for t, v in sorted(self.undeclared.items())},
                # THE HISTORY WRITER'S NAMES, PER REACH: the ledger's.
                **(self.history.health() if self.history is not None else {})}


# ── the runtime ──────────────────────────────────────────────────────────────────────────────

class Runtime:
    """Every owned reach of this instance, the pool, and the composition's view of them."""

    def __init__(self, owned: frozenset[str] | list[str], cycle: collections.abc.Callable[..., typing.Any]) -> None:
        self.reaches = {k: Reach(k, self) for k in sorted(owned)}
        self.pool = Pool()
        self._cycle = cycle
        self.store_holds = 0
        self.front_holds = 0

    def cycle(self, reach: 'Reach') -> bool | None:
        return self._cycle(reach)

    def start(self) -> None:
        for r in self.reaches.values():
            r.start()

    def stop(self) -> None:
        for r in self.reaches.values():
            r.stop()

    def get(self, key: typing.Any) -> 'Reach | None':
        return self.reaches.get(key)

    def set_depth(self, reach: 'Reach', depth: typing.Any) -> None:
        """A reach's depth, first derived or re-derived: the pool is re-set from the sum."""
        if reach.depth != depth:
            reach.depth = depth
            self.reset_pool()

    def pool_tokens(self) -> int:
        return (sum(r.depth for r in self.reaches.values() if r.depth is not None)
                + self.store_holds + self.front_holds)

    def reset_pool(self) -> None:
        self.pool.set_tokens(self.pool_tokens())

    def health(self) -> list[dict[str, typing.Any]]:
        return [r.health() for r in self.reaches.values()]

    def stamp(self) -> tuple[typing.Any, ...]:
        """What the composition's memo keys on: every members reading's identity, and whether it
        has aged past the gateway type's max_age — so an aging reading recomposes."""
        import held_readings
        now, limit = time.time(), held_readings.members_max_age()
        return tuple((k, id(r.members), r.members is not None
                      and now - r.members["at"] > limit)
                     for k, r in sorted(self.reaches.items()))
