"""One small file for each task, under RAKHWALA_VERDICT_DIR: when its last run ended, and how.

`rakhwala.py` writes one at the end of every invocation. A rule that is a process of its own writes
`rule-<name>` after each of its runs (logic/process.py), with the time by which the next one must
have ended, so a stopped or stuck process is seen by anyone who reads the file and the clock.

An unset or missing directory skips: a heartbeat that is not there reads as "not recorded", never as
a false "ran". A failure to write never fails the task it observes.
"""
import json
import os
import platform
import time
import typing


def _path(key: str) -> str | None:
    d = os.environ.get("RAKHWALA_VERDICT_DIR")
    if not d or not os.path.isdir(d):
        return None
    return os.path.join(d, f"heartbeat-{key.replace('/', '_')}.json")


def stamp(t: float | None = None) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


def write(key: str, **row: int | str | None) -> bool:
    """Replace the task's file at once: a reader never sees half of one."""
    path = _path(key)
    if path is None:
        return False
    try:
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            f.write(json.dumps({"task": key, "host": platform.node(), **row}) + "\n")
        os.replace(tmp, path)
        return True
    except OSError:   # the caller says that it was not written
        return False


def read(key: str) -> dict[str, typing.Any] | None:
    """The task's file, or None where there is none that can be read."""
    path = _path(key)
    if path is None:
        return None
    try:
        with open(path) as f:
            got = json.load(f)
        return got if isinstance(got, dict) else None
    except (OSError, ValueError):   # no heartbeat to read is what None says
        return None
