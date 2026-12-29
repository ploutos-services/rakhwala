"""A rule as a process of its own.

    rakhwala.py timed --watch                every 5 minutes
    rakhwala.py ups --watch                  every hour, at minute 24
    rakhwala.py shades --no-jog --watch      every hour, at minute 54

A supervisor keeps the process; the machine's clock wakes it. So a house's rules need no scheduler
that may be in another house. Each run is the run the plain command makes, in one process that keeps
the rule's memory from one run to the next.

A FAILED, STOPPED OR STUCK RULE IS HEARD. After each run the process writes when it ended, its rc and
the time by which the next must have ended (heartbeat.py, `rule-<name>`). A red run sends one alert,
which ends with the next green run. A process that is stopped or stuck cannot say so itself: whoever
reads the file sees `late_after` pass, and the rule's own `--check` prints it.

A deploy restarts the door beside the rules, and a rule may start on the old door and find it gone a
moment later, or answering with nothing loaded yet. So a first run that ended red while the door had
no readings to give waits until it has them and runs again, and only that run is told. Any other red
run is told at once.

RULE_LATE_SECONDS is how long past its time a run may end before it counts as late.
"""
import collections.abc
import os
import sys
import threading
import time
import typing

import fault_log
import heartbeat
from logic import alert, door, memory

logger = fault_log.logger

# The longest sleep: a changed clock is seen within it, and a stop at once.
NAP_SECONDS = 5
RED = "BAD:red"
DOOR_WAIT_SECONDS = 60   # how long a first run waits for a door with readings before it runs again
BEAT_SECONDS = 60       # how often a rule that watches without a timetable says that it lives


class NotConfigured(Exception):
    """RULE_LATE_SECONDS is not handed to this process, or is no number of seconds."""


def late_seconds() -> int:
    raw = (os.environ.get("RULE_LATE_SECONDS") or "").strip()
    if not raw.isdigit() or int(raw) <= 0:
        raise NotConfigured(f"RULE_LATE_SECONDS is {raw!r}: how many seconds past its time a "
                            f"rule's run may end before it counts as late")
    return int(raw)


def next_due(now: float, every: typing.Any, offset: int = 0) -> int:
    """The first time after `now` that is `offset` seconds past a whole number of `every`."""
    return ((int(now) - offset) // every + 1) * every + offset


class Beat:
    """One rule's file: `started` keeps what the last process left, `ran` replaces it."""

    def __init__(self, name: str, every: int | None, late: int, now: collections.abc.Callable[..., typing.Any] = time.time) -> None:
        self.key, self.every, self.late, self.now = f"rule-{name}", every, late, now
        self.started_at: str | None = None
        self.last: float | None = None

    def _write(self, rc: int | None, finished: str | None, due: float) -> None:
        heartbeat.write(self.key, rc=rc, finished_at=finished, started_at=self.started_at,
                        every_seconds=self.every, late_after=heartbeat.stamp(due + self.late))

    def started(self) -> None:
        old = heartbeat.read(self.key) or {}
        self.started_at = heartbeat.stamp(self.now())
        self._write(old.get("rc"), old.get("finished_at"), self.now() + self.every)

    def ran(self, rc: int, due: int | None = None) -> None:
        t = self.last = self.now()
        self._write(rc, heartbeat.stamp(t), t + self.every if due is None else due)

    def due(self) -> bool:
        return self.last is None or self.now() - self.last >= self.every


def last_run(rule: 'memory.Rule', out: collections.abc.Callable[..., typing.Any] = print,
             now: collections.abc.Callable[..., typing.Any] = time.time) -> str | None:
    """The `--check`'s row on the rule's process. It reports and never sets the check's exit code,
    which says whether this ground can run the rule."""
    got = heartbeat.read(f"rule-{rule.name}")
    if got is None:
        out("ok    last-run  no process of this rule has run on this ground")
        return None
    late = memory.parse_at(got.get("late_after"))
    ended = f"the last run ended at {got.get('finished_at')} with rc {got.get('rc')}"
    if late is not None and now() > late.timestamp():
        out(f"RED   last-run  late: a run was to end by {got.get('late_after')}; {ended}")
        return "late"
    if got.get("rc"):
        out(f"RED   last-run  {ended}")
        return "red"
    out(f"ok    last-run  {ended}; the next must end by {got.get('late_after')}")
    return "ok"


def person_refused(rule: 'memory.Rule', book: 'memory.Book', subjects: list[str]) -> str | None:
    """Why a person's run of the rule is refused, or None: the rule is not placed here, or its last
    rows cannot be read, so the running process could not see this run's rows either."""
    try:
        served = {r.get("reach") for r in door.health().get("reaches") or []}
    except (door.NotConfigured, door.Unreachable, door.Refused) as e:
        return f"the door did not answer: {e}"
    missing = sorted(set(rule.reaches) - served)
    if missing:
        return f"this rule is not placed here: this server does not own {', '.join(missing)}"
    if not book.read_back(subjects):
        return "the rule's last rows cannot be read now; the running process would not see this run"
    return None


class Teller:
    """The red run's one alert, held while runs are red and ended by the first green one. A process
    starts not knowing what the last one said, so its first green run ends it too."""

    def __init__(self, name: str, fire: collections.abc.Callable[..., typing.Any] | None = None) -> None:
        self.check = alert.on_server(f"rule-{name}")
        self.fire = fire or alert.fire
        self.standing: bool | None = None

    def tell(self, rc: int) -> None:
        if rc:
            ok, _ = self.fire(alert.SUBJECT, self.check, f"{self.check} BAD: its last run ended "
                              f"red, rc {rc}; the journal says why", "", reason=RED)
            self.standing = True
        elif self.standing is not False:
            ok, _ = self.fire(alert.SUBJECT, self.check, f"{self.check} OK: its last run ended "
                              f"green", "", reason=RED, ends=0)
            if ok:
                self.standing = False


def _door_away() -> bool:
    """Whether the door has no readings to give now: nothing answers, or it says 503, as it does while
    its lists load after a start. Its health answers before that, so the readings are what is asked."""
    try:
        door.state()
    except door.Unreachable:   # this is the answer that is asked for
        return True
    except door.Refused as e:
        return e.status == 503
    except door.NotConfigured:   # no door is named here: there is nothing to wait for
        return False
    return False


def _door_back(stop: threading.Event | None, now: collections.abc.Callable[..., typing.Any],
               sleep: collections.abc.Callable[..., typing.Any]) -> bool:
    """Wait until the door gives readings: True, or False after DOOR_WAIT_SECONDS or at a stop."""
    until = now() + DOOR_WAIT_SECONDS
    while now() < until and not (stop is not None and stop.is_set()):
        sleep(1)
        if not _door_away():
            return True
    return False


def forever(rule: 'memory.Rule', cycle: collections.abc.Callable[..., typing.Any], book: 'memory.Book',
            out: collections.abc.Callable[..., typing.Any] = print, stop: threading.Event | None = None,
            now: collections.abc.Callable[..., typing.Any] = time.time,
            sleep: collections.abc.Callable[..., typing.Any] = time.sleep,
            fire: collections.abc.Callable[..., typing.Any] | None = None) -> int:
    """Run `cycle()` -> rc at the start and then at each of the rule's times, until a stop. The rows
    still waiting are handed over on the way out; the exit code is red only for a row left."""
    try:
        late = late_seconds()
    except NotConfigured as e:
        out(f"FAIL  env:RULE_LATE_SECONDS  {e}")
        return 1
    memory.install_sigterm()
    beat, teller = Beat(rule.name, rule.every_seconds, late, now), Teller(rule.name, fire)
    beat.started()
    rc, first = 0, True
    try:
        while stop is None or not stop.is_set():
            try:
                got = cycle()
            except Exception as e:   # journalled, red
                logger.exception("process: forever")
                out(f"FAIL  run-raised  {type(e).__name__}: {e}")
                got = 70
            if first and got and _door_away():
                first = False
                out("the first run met no door with readings; it runs again once there is one")
                if _door_back(stop, now, sleep):
                    continue
            first = False
            due = next_due(now(), rule.every_seconds, rule.offset_seconds)
            beat.ran(got, due)
            teller.tell(got)
            while stop is None or not stop.is_set():
                left = due - now()
                if left > rule.every_seconds:                     # the clock was set back
                    due = next_due(now(), rule.every_seconds, rule.offset_seconds)
                elif left <= 0:
                    break
                sleep(min(NAP_SECONDS, max(0.0, due - now())))
    except SystemExit as e:
        rc = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
    except KeyboardInterrupt:   # a person stopped it
        out("interrupted — the rows decided so far are flushed before the exit")
        rc = 130
    finally:
        left = book.finish()
        if left:
            rc = memory.unwritten_exit(left)
        sys.stdout.flush()
    return rc
