"""The daemon of `presence`: it reads held state, and hands each change to an evaluation on a thread of its own."""
import collections.abc
import threading
import time
import typing

import fault_log
from logic import door, memory, presence, process
from logic.running import Out

logger = fault_log.logger


def watched(readings: dict, keys: dict) -> dict[tuple[str, str], typing.Any]:
    """The values the daemon watches: what it decides on, and each thermostat's `reachable`."""
    out = {(presence.PARTITION, "state"): (door.cell(readings, presence.PARTITION, "state") or {}).get("value")}
    if keys["sensor"]:
        out[(keys["sensor"], "state")] = (door.cell(readings, keys["sensor"], "state")
                                          or {}).get("value")
    for k in keys["thermostats"] + ([keys["climate"]] if keys["climate"] else []):
        for f in ("mode", "reachable"):
            out[(k, f)] = (door.cell(readings, k, f) or {}).get("value")
    return out


class Evaluations:
    """The evaluations, one at a time on a thread of its own: a change seen while one runs is queued as the next, never dropped."""

    def __init__(self, rule: presence.Presence, out: Out) -> None:
        self.rule, self.out = rule, out
        self.queue: list[tuple[dict, dict, str]] = []
        self.cv = threading.Condition()
        self.busy = self.raised = False
        threading.Thread(target=self._work, name="presence-evaluate", daemon=True).start()

    def post(self, readings: dict, on: dict, trigger: str) -> None:
        with self.cv:
            self.queue.append((readings, on, trigger))
            self.cv.notify_all()

    def join(self) -> None:
        """Wait for the evaluation that runs."""
        with self.cv:
            while self.busy:
                self.cv.wait(1)

    def _work(self) -> None:
        while True:
            with self.cv:
                while not self.queue:
                    self.cv.wait()
                readings, on, trigger = self.queue.pop(0)
                self.busy = True
            try:
                # THE LAST ROWS BEFORE EACH DECISION: a person's run is seen, and while the
                # writer is away the process goes on with what it holds.
                self.rule.book.read_back(self.rule.subjects())
                self.rule.evaluate(readings, on, trigger)
                self.raised = False
            except Exception as e:   # journalled
                logger.exception("presence_watch: worker")
                self.raised = True
                self.out(f"        DECISION FAILED: {type(e).__name__}: {e}")
            finally:
                with self.cv:
                    self.busy = False
                    self.cv.notify_all()


def _beat(out: Out) -> process.Beat | None:
    try:
        beat = process.Beat(presence.RULE.name, process.BEAT_SECONDS, process.late_seconds())
        beat.started()
        return beat
    except process.NotConfigured as e:
        out(f"        no last run is recorded: {e}")
        return None


def watch(rule: presence.Presence | None = None, stop: threading.Event | None = None, out: Out = print,
          sleep: collections.abc.Callable[[float], typing.Any] = time.sleep,
          now: collections.abc.Callable[[], float] = time.monotonic) -> None:
    """The daemon: read held state every `watch_seconds`, evaluate on a change of value in any
    watched reading, re-evaluate an incomplete subject by its row's `retry`. On exit —
    a stop, SystemExit from SIGTERM, KeyboardInterrupt — the running evaluation is joined before
    the caller's flush."""
    mine = rule or presence.Presence(out=out)
    mine.book.read_back(mine.subjects())
    beat, turns = _beat(out), Evaluations(mine, out)
    seen: dict | None = None
    said, last_clock = None, now()
    try:
        while stop is None or not stop.is_set():
            try:
                readings = door.state()
            except (door.Unreachable, door.Refused) as e:
                if str(e) != said:
                    out(f"        watch: the door did not serve state(): {e}")
                    said = str(e)
                sleep(presence.RULE.watch_seconds)
                continue
            said = None
            if beat and beat.due():
                beat.ran(1 if turns.raised else 0)
            if mine.book.blind:
                if mine.book.read_due():
                    mine.book.read_back(mine.subjects())
                if mine.book.blind:
                    sleep(presence.RULE.watch_seconds)
                    continue
            values = watched(readings, mine.keys)
            if seen is None:
                turns.post(readings, memory.on("start"), "start")
            elif values != seen:
                changed = next(k for k in values if values[k] != seen.get(k))
                turns.post(readings, memory.on_reading(changed[0], changed[1], seen.get(changed), values[changed]), "change")
            elif now() - last_clock >= presence.RULE.retry_seconds:
                last_clock = now()
                if any(r and not r.get("complete") and r.get("retry") == memory.CLOCK for r in mine.book.newest.values()):
                    turns.post(readings, memory.on("retry"), "clock")
            seen = values
            sleep(presence.RULE.watch_seconds)
    finally:
        turns.join()
