"""One run of a rule at a time: an `flock` on a file under RAKHWALA_VERDICT_DIR, held for as long as the work and never unlinked."""
import collections.abc
import errno
import fcntl
import os
import typing


class Busy(Exception):
    """Another run holds the lock — `run-in-flight`."""


class LockFailed(Exception):
    """The lock file could not be opened or locked — `run-lock-failed`."""


def take(name: str) -> int:
    """The open descriptor of the locked file."""
    d = (os.environ.get("RAKHWALA_VERDICT_DIR") or "").strip()
    if not d:
        raise LockFailed("RAKHWALA_VERDICT_DIR is not set — the run lock's directory")
    path = os.path.join(d, f"{name}.lock")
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


def release(fd: int) -> None:
    try:
        fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def alone(name: str, work: collections.abc.Callable[[], int], out: collections.abc.Callable[[str], typing.Any]) -> int:
    """`work()`'s exit code, the lock held while it runs; 0 where another run is at it, 1 where the lock cannot be had."""
    try:
        fd = take(name)
    except Busy as e:
        out(f"ok    run-in-flight  {e} — nothing done")
        return 0
    except LockFailed as e:
        out(f"FAIL  run-lock-failed  {e}")
        return 1
    try:
        return work()
    finally:
        release(fd)
