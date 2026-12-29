#!/usr/bin/env python3
"""An error that is caught and lived with is told to one logger, which passes an expected failure in silence and writes
a fault once an hour, without its message (fault_log.py).

    python3 tests-fault-log.py
"""
import ast
import http.client
import io
import json
import logging
import pathlib
import subprocess
import sys
import tempfile
import zoneinfo

ROOT = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "api"))

import aiohttp
import pyalarmdotcomajax.exceptions
import requests
import wire

import fault_log

logger = fault_log.logger
FAILED = []
KEY = "made-up-key-" * 4


def check(what, ok, got=""):
    print(("ok    " if ok else "FAIL  ") + what + ("" if ok else f"   got {str(got)[:400]}"))
    if not ok:
        FAILED.append(what)


said = io.StringIO()
logging.getLogger().addHandler(logging.StreamHandler(said))


faults = next(f for f in logger.filters if isinstance(f, fault_log.Faults))


def told(fail, again=False):
    """What the log gains when `fail` raises in a handler that has the line; `again`: in the same hour as the last."""
    if not again:
        faults.said.clear()
    said.seek(0)
    said.truncate()
    try:
        fail()
    except Exception:
        logger.exception("test: a step")
    return said.getvalue()


def raises(e):
    def fail():
        raise e
    return fail


print("expected, and silent")
for e in (TimeoutError(KEY), ConnectionResetError(KEY), http.client.BadStatusLine(KEY), subprocess.TimeoutExpired(KEY, 1),
          wire.Unanswered(KEY), requests.exceptions.ReadTimeout(KEY), aiohttp.ServerDisconnectedError(KEY),
          pyalarmdotcomajax.exceptions.SessionTimeout(KEY)):
    check(type(e).__name__, told(raises(e)) == "", said.getvalue())
check("an answer that is no JSON", told(lambda: json.loads("<html>")) == "", said.getvalue())
check("a zone nobody knows", told(lambda: zoneinfo.ZoneInfo("Nowhere/Here")) == "", said.getvalue())

print("\na home's own class, where this code is a folder of the home's repository")
with tempfile.TemporaryDirectory() as d:
    (pathlib.Path(d) / "a_homes_own.py").write_text("class Dark(Exception):\n    pass\n")
    sys.path.append(d)
    import a_homes_own
    check("is a fault to a program that is not that home's", "Dark" in told(raises(a_homes_own.Dark(KEY))))
    held, fault_log.OWN = fault_log.OWN, (*fault_log.OWN, pathlib.Path(d).resolve())
    check("is expected in that home", told(raises(a_homes_own.Dark(KEY))) == "", said.getvalue())
    fault_log.OWN = held

print("\na fault")


def chained():
    try:
        raise OSError(f"http://192.0.2.1/api/{KEY}/lights")
    except OSError as e:
        raise KeyError(KEY) from e


def other():
    raise TypeError(KEY)


def lost():
    try:
        raise AttributeError(KEY)
    except Exception as e:
        logger.exception("test: a mint")
        raise wire.Unanswered("no") from e


text = told(chained)
check("is written, with its class, its line and the error behind it",
      text.startswith("FAULT  test: a step: KeyError at tests-fault-log.py:") and "after OSError" in text and "chained" in text, text)
check("its message is not, nor that of the error behind it", KEY not in text, text)
check("the same again within the hour is not written", told(chained, again=True) == "", said.getvalue())
check("another one at the same step is", "TypeError" in told(other, again=True), said.getvalue())
check("one that becomes an expected class is written where it was caught", "AttributeError" in told(lost), said.getvalue())
two = [told(lambda: int(KEY)),
       told(lambda: int(KEY), again=True)]
check("two callers of one function are two places", all("ValueError" in t for t in two), two)


def deep(n=0):
    return deep(n + 1)


text = told(deep)
check("an endless call writes at most the steps allowed", 1 < len(text.splitlines()) <= fault_log.MOST_STEPS + 3, len(text.splitlines()))

print("\nit never raises")
real, fault_log.steps = fault_log.steps, raises(ValueError(KEY))
text = told(raises(LookupError(KEY)))
fault_log.steps = real
check("a filter that fails says so and nothing else", "could not be described" in text and KEY not in text
      and len(text.splitlines()) == 1, text)

print("\nevery handler of every error")


def bare(names):
    """Is the class it catches every error?"""
    return names is None or any(isinstance(n, ast.Name) and n.id in ("Exception", "BaseException")
                                for n in (names.elts if isinstance(names, ast.Tuple) else [names]))


def tells(h):
    """Has it the line, with a constant text and no arguments, or does it end by raising the error again?"""
    if isinstance(h.body[-1], ast.Raise) and h.body[-1].exc is None:
        return True
    return any(isinstance(s, ast.Expr) and isinstance(s.value, ast.Call) and ast.unparse(s.value.func) == "logger.exception"
               and len(s.value.args) == 1 and isinstance(s.value.args[0], ast.Constant) and not s.value.keywords for s in h.body)


def silent(source):
    return [h.lineno for h in ast.walk(ast.parse(source)) if isinstance(h, ast.ExceptHandler) and bare(h.type) and not tells(h)]


TRY = "try:\n    f()\nexcept Exception as e:\n    "
check("one without the line is seen", silent(TRY + "g(e)") == [3])
check("one with a text made from the error is seen", silent(TRY + 'logger.exception(f"x {e}")') == [3])
check("one with the line, and one that raises again, are not", silent(TRY + 'logger.exception("x: y")') == silent(TRY + "raise") == [])
for home in dict.fromkeys(fault_log.OWN):
    files = [p for p in home.rglob("*.py") if not {"site-packages", ".git", "node_modules"} & set(p.parts)]
    wrong = [f"{p.relative_to(home)}:{n}" for p in files for n in silent(p.read_text())]
    check(f"none of the {len(files)} files has one", files and not wrong, wrong)

print(f"\n{len(FAILED)} failed" if FAILED else "\nall checks pass")
sys.exit(1 if FAILED else 0)
