"""The one logger for an error that is caught and lived with: `logger.exception("module: step")` in the handler.

The logger decides, not the handler. An expected failure passes in silence, because the handler reports it where its
reader looks. Anything else is a fault, and is written as its classes and the lines it went through, once an hour for
each place it comes from. Its message is never written: it can hold a URL, and the key in it.

A handler that goes on without the error, with an empty value or none, reports nothing. It tells `went_on_logger` instead, which
writes an expected failure too, as `WENT ON`, once an hour for each place.
"""
import contextlib
import http.client
import json
import logging
import pathlib
import subprocess
import sys
import time
import traceback
import typing

import settings_folder

EXPECTED = (OSError, http.client.HTTPException, subprocess.TimeoutExpired, json.JSONDecodeError)
LIBRARIES = ("aiohttp", "requests", "urllib3", "pyalarmdotcomajax", "zoneinfo", "pymupdf")
OWN = (settings_folder.CODE, settings_folder.FOLDER)
HOUR = 3600
MOST_STEPS = 30


def own(file: str) -> bool:
    """Is it a file of this program: the core, or the home's own folder? Its installed libraries are not."""
    path = pathlib.Path(file).resolve()
    return "site-packages" not in path.parts and any(folder in path.parents for folder in OWN)


def expected(e: typing.Any) -> bool:
    """Is it a failure the program was written for?"""
    if isinstance(e, EXPECTED):
        return True
    for cls in type(e).__mro__:
        if cls.__module__.partition(".")[0] in LIBRARIES:
            return True
        file = getattr(sys.modules.get(cls.__module__), "__file__", None)
        if file and own(file):
            return True
    return False


def steps(e: typing.Any) -> str:
    """The error and those behind it: each one's class, and the file, line and function of its last steps."""
    out: list = []
    seen: set = set()
    while e is not None and id(e) not in seen and len(seen) < MOST_STEPS:
        seen.add(id(e))
        frames = traceback.extract_tb(e.__traceback__)[-MOST_STEPS:]
        out.append("\n".join([type(e).__name__, *(f"  {f.filename}:{f.lineno} {f.name}" for f in frames)]))
        e = e.__cause__ or (None if e.__suppress_context__ else e.__context__)
    return "\nafter ".join(out)


def place(e: typing.Any) -> str:
    """The last step in the program's own files, so two callers of one library function are two places."""
    frames = traceback.extract_tb(e.__traceback__)
    f = next((f for f in reversed(frames) if own(f.filename)), frames[-1] if frames else None)
    return f"{pathlib.Path(f.filename).name}:{f.lineno}" if f else "no line"


class Faults(logging.Filter):
    """On the logger itself, so no process has the logger without it. It never raises: `logging` does not guard a filter."""

    def __init__(self, expected_too: bool = False) -> None:
        super().__init__()
        self.expected_too = expected_too
        self.said: dict[typing.Any, typing.Any] = {}

    def filter(self, record: typing.Any) -> bool:
        with contextlib.suppress(Exception):   # told by the fixed line below; the logger would come back here
            return self.judge(record)
        record.msg, record.args = "FAULT  fault_log: an error was caught and could not be described", ()
        record.exc_info = record.exc_text = None
        return True

    def judge(self, record: typing.Any) -> bool:
        e = record.exc_info[1] if record.exc_info else None
        if e is None:
            return True
        known = expected(e)
        if known and not self.expected_too:
            return False
        key = (record.msg, type(e).__name__, place(e))
        now = time.monotonic()
        if now - self.said.get(key, -HOUR) < HOUR:
            return False
        self.said[key] = now
        record.msg, record.args = ("WENT ON  {}: {} at {}" if known else "FAULT  {}: {} at {}").format(*key), ()
        record.exc_text, record.exc_info = None if known else steps(e), None
        return True


logger = logging.getLogger("rakhwala.fault")
if not any(isinstance(f, Faults) for f in logger.filters):
    logger.addFilter(Faults())
went_on_logger = logging.getLogger("rakhwala.went_on")
if not any(isinstance(f, Faults) for f in went_on_logger.filters):
    went_on_logger.addFilter(Faults(expected_too=True))
