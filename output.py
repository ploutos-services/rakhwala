"""What this process writes: no credential in it, and no message a hundred times."""
import logging
import sys
import time
import typing
from collections.abc import Iterable

from redact import redact_secrets

# ── NOTHING THIS PROCESS WRITES MAY CARRY A CREDENTIAL, INCLUDING WHAT A LIBRARY WROTE ───────
#
# A vendor library can log a credential: a websocket client logs a connection error with the
# exception, aiohttp's ConnectionTimeoutError names the host it could not reach, and for alarm.com
# that is a wss:// URL carrying the SESSION AUTH TOKEN as a query parameter. So a credential reaches
# the journal, readable by anything that reads logs, written by a library nobody here controls.
#
# THE GUARD IS AT THE PROCESS'S OUTPUT AND NOT AT THE CALL SITES, deliberately. The rule is "never a
# value", and this file obeys it everywhere it formats anything itself — a leak comes in through an
# EXCEPTION MESSAGE, which means the call sites that matter are the ones nobody has written yet, plus
# every `print(f"... {e}")` in the subcommands, plus whatever the next library decides to log. A list
# of those is a list that goes stale; a filter on the two file objects everything ends up in does
# not.
#
# It redacts the VALUE and keeps the KEY, so a reader still sees that an auth parameter was
# there — `auth=<redacted>` is evidence, `<redacted>` alone is a mystery. What it knows is in redact.py.


class _RedactingWriter:
    """A file object that redacts on the way out, delegating everything else.

    Wraps stdout and stderr rather than subclassing TextIOWrapper: the attributes anything
    downstream asks for (encoding, isatty, fileno, buffer) are the real ones, so a library
    that inspects the stream sees what it expects.
    """

    def __init__(self, wrapped: typing.TextIO) -> None:
        self._wrapped = wrapped

    def write(self, text: str) -> int:
        return self._wrapped.write(redact_secrets(text))

    def writelines(self, lines: Iterable[str]) -> None:
        for line in lines:
            self.write(line)

    def __getattr__(self, name: str) -> typing.Any:
        return getattr(self._wrapped, name)


class _CollapseRepeats:
    """A logging filter: the same message, again, within the window, is counted not printed.

    WHY: the alarm.com library logs `Unexpected WebSocket error` with the whole
    aiohttp traceback attached every time its push server drops the socket — which it does
    about every five minutes, by design. A traceback is worth exactly one printing: the second
    one tells a reader nothing and the hundredth hides the line that matters.

    The first occurrence prints IN FULL, with its traceback. Repeats are counted, and the
    next one after the window says how many were suppressed. Nothing is ever dropped without
    being counted — a silent filter would be the fails-open shape all over again.
    """

    def __init__(self, seconds: float = 3600) -> None:
        self.seconds = seconds
        self._seen: dict[tuple[str, int, str], tuple[float, int]] = {}

    def filter(self, record: logging.LogRecord) -> bool:
        key = (record.name, record.levelno, str(record.msg)[:200])
        now = time.time()
        first_at, n = self._seen.get(key, (0.0, 0))
        if now - first_at >= self.seconds:
            self._seen[key] = (now, 0)
            if n:
                record.msg = f"{record.msg}   [{n} identical message(s) suppressed since]"
                record.args = ()
            return True
        self._seen[key] = (first_at, n + 1)
        return False


def quiet_repeats(seconds: float = 3600) -> None:
    """Install the collapse filter on the root logger. Idempotent."""
    root = logging.getLogger()
    if not any(isinstance(f, _CollapseRepeats) for f in root.filters):
        root.addFilter(_CollapseRepeats(seconds))
    # A filter on the LOGGER does not reach records made by child loggers, so it goes on the
    # handlers too — and if nothing is configured, one handler is installed to carry it
    # rather than leaving lastResort (which no filter can reach) to print everything.
    if not root.handlers:
        root.addHandler(logging.StreamHandler())
    for h in root.handlers:
        if not any(isinstance(f, _CollapseRepeats) for f in h.filters):
            h.addFilter(_CollapseRepeats(seconds))


def guard_output() -> None:
    """Install the redactor on this process's stdout and stderr. Idempotent."""
    if not isinstance(sys.stdout, _RedactingWriter):
        sys.stdout = _RedactingWriter(sys.stdout)
    if not isinstance(sys.stderr, _RedactingWriter):
        sys.stderr = _RedactingWriter(sys.stderr)
