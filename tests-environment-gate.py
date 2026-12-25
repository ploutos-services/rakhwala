"""The write gate stands at the point of action, every time, and it is ownership alone.

Two copies of this program running against one account could both move the thermostats of an
occupied house, so a write is refused where the world gets touched. What this file grades:
  * the dispatcher refuses a write to a reach this instance does not own BEFORE any wire, and a
    read is never gated;
  * api/act.py `_call` asks the selector before the transport dispatch, and every function that
    touches the TCC write calls the gate;
  * the environment module holds no write gate;
  * enrolment is keyed on ownership, not on the environment's name.

    python3 tests-environment-gate.py
"""
import ast
import contextlib
import io
import json
import os
import pathlib
import sys
import types

REPO = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(REPO / "api"))

import environment  # noqa: E402

fail = 0


def check(label, ok, detail=""):
    global fail
    print(f"{'ok  ' if ok else 'FAIL'}  {label}" + (f"\n          {detail}" if detail else ""))
    if not ok:
        fail = 1


# ── 1 · THE ENVIRONMENT MODULE HOLDS NO WRITE GATE ───────────────────────────────────────────
check("the environment module holds no write gate: `may_act`, `assert_may_act` and its refusal "
      "are deleted", not any(hasattr(environment, n) for n in
                                   ("may_act", "assert_may_act", "EnvironmentRefusal")))
check("  ...and the store-world guard stays", callable(environment.store_world_verdict))

# ── 2 · THE DISPATCHER — refused before any wire is touched, reads never gated ────────────────
import act        # noqa: E402
import entry      # noqa: E402
import ownership  # noqa: E402
import register   # noqa: E402
entry.pin(entry.API)

wire = types.SimpleNamespace(calls=[])
DRIVER = {"driver": "bluos", "transport": "http-bluos", "wire": "http-bluos",
          "calls": [{"verb": "read", "method": "GET", "path": "/Status", "query": None,
                     "body": None},
                    {"verb": "set_volume", "method": "GET", "path": "/Volume",
                     "query": {"level": "{wire}"}, "body": None}]}
real_bluos = act.bluos
act.bluos = types.SimpleNamespace(
    read=lambda w, addr: wire.calls.append(("read", addr)) or {"volume": 0.2},
    set_volume=lambda w, addr, level: wire.calls.append(("write", addr)) or {},
    CannotExpress=real_bluos.CannotExpress, WireError=real_bluos.WireError)
REACH = "lan:cottage:bluos:suite"


def owns(reaches):
    os.environ.update(RAKHWALA_OWNS_REACHES=json.dumps(reaches), RAKHWALA_REACH_DIRECTORY="{}")
    ownership.reset()


try:
    for world in ("production", "staging"):
        os.environ["RAKHWALA_ENVIRONMENT"] = world
        owns([])
        wire.calls.clear()
        refused = None
        with contextlib.redirect_stderr(io.StringIO()):
            try:
                act._call(DRIVER, "set_volume", "203.0.113.9", {"volume": 0.2}, reach=REACH)
            except register.Refused as e:
                refused = e
        check(f"a WRITE to an unowned reach ({world}) is refused `not-owner`, never "
              f"`wrong-environment`", refused is not None and refused.reason == "not-owner",
              getattr(refused, "reason", "no refusal"))
        check("  ...and the wire was NEVER touched — the refusal is before dispatch",
              wire.calls == [], str(wire.calls))
        status, _ = act._call(DRIVER, "read", "203.0.113.9", {}, reach=REACH)
        check(f"  ...a READ passes ({world})", status == 200
              and wire.calls == [("read", "203.0.113.9")], str(wire.calls))
    os.environ["RAKHWALA_ENVIRONMENT"] = "staging"
    owns([REACH])
    wire.calls.clear()
    status, _ = act._call(DRIVER, "set_volume", "203.0.113.9", {"volume": 0.2}, reach=REACH)
    check("the SAME write by the reach's owner reaches the wire, whatever the world's name",
          status == 200 and wire.calls == [("write", "203.0.113.9")], str(wire.calls))
finally:
    act.bluos = real_bluos
    entry.reset()
    ownership.reset()

# ── 3 · STRUCTURE — the gate cannot be quietly bypassed ───────────────────────────────────────
act_src = (REPO / "api" / "act.py").read_text()
seg = act_src[act_src.index("def _call(driver, verb"):]
seg = seg[:seg.index("\ndef ")]
# THE PROPERTY, NOT A COLUMN NAME: the gate stands before the first line that
# reads the driver row to choose a transport — whatever column that is — and before the first
# return that hands a verb to one.
_tree = ast.parse(seg)
_call = _tree.body[0]
# The gate in `_call` is the selector (`_select`), asked before `_dispatch`.
_gate = min(n.lineno for n in ast.walk(_call)
            if isinstance(n, ast.Name) and n.id == "_select")
_dispatch = min([n.lineno for n in ast.walk(_call)
                 if isinstance(n, ast.Subscript) and isinstance(n.value, ast.Name)
                 and n.value.id == "driver" and isinstance(n.slice, ast.Constant)
                 and n.slice.value not in ("calls", "driver")]
                + [n.lineno for n in ast.walk(_call)
                   if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                   and isinstance(n.func.value, ast.Name) and n.func.value.id == "driver"]
                + [n.lineno for n in ast.walk(_call) if isinstance(n, ast.Return)])
check("_call gates BEFORE the first transport dispatch", _gate < _dispatch,
      f"gate at line {_gate}, first dispatch read at line {_dispatch}")

rk_src = (REPO / "rakhwala.py").read_text()


def scan_ungated(src, marker):
    """The REAL scanner: every function whose own source touches `marker` and does not call
    the gate. Returns (found_any, ungated_names). Used on the live tree AND by the control
    below — one scanner, so the control exercises the thing that grades, not a re-telling
    of it."""
    tree = ast.parse(src)
    lines = src.splitlines()
    found, ungated = False, []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            body = "\n".join(lines[node.lineno - 1:node.end_lineno])
            if marker in body:
                found = True
                # The gate is the write selector: `assert_may_write`, or `select(`.
                if "assert_may_write" not in body and ".select(" not in body:
                    ungated.append(node.name)
    return found, ungated


# Functions whose marker-touch is inside an enclosing gated function. Kept EXPLICIT and
# short so a new entry here is a reviewed decision, not a scanner blind spot.
GATED_BY_ENCLOSURE = {}

# WIRE-WRITE MARKERS. ALL, not any: a check that passes when ANY function touching a marker is
# gated lets a SECOND ungated function touching the same wire go green. And a marker that stops
# matching FAILS: silently skipping it turns a renamed URL into a disabled check.
# EVERY PROGRAM THIS APPLICATION SHIPS is scanned, so the marker is followed wherever it lives and
# moving a client between files changes nothing here.
SOURCES = [(REPO / "rakhwala.py")] + sorted((REPO / "api").glob("*.py"))


def scan_everywhere(marker):
    """(found anywhere, [names of functions touching it with no gate in their own text])."""
    found, ungated = False, []
    for path in SOURCES:
        text = path.read_text()
        if marker not in text:
            continue
        f, u = scan_ungated(text, marker)
        found = found or f
        ungated += u
    return found, ungated


for marker in ("SubmitControlScreenChanges",):
    found, ungated = scan_everywhere(marker)
    check(f"marker {marker!r} still matches the tree — a vanished marker is a disabled check",
          found, "the wire call moved or was renamed: update the marker in the same commit")
    # Nesting: an inner function inheriting its ENCLOSING function's gate is fine — the
    # outer function's source contains both the marker and the gate. What must be empty is
    # the set of functions that touch the marker with no gate anywhere in their own text.
    check(f"EVERY function touching {marker!r} calls the gate — all, never any",
          found and not [n for n in ungated if n not in GATED_BY_ENCLOSURE.get(marker, ())],
          f"ungated: {ungated}")

# THE CONTROL, through the REAL scanner: a constructed source with a marker and no gate
# must come back flagged, and one WITH the gate must come back clean.
found, bad = scan_ungated("def naughty():\n    return 'SubmitControlScreenChanges'\n",
                          "SubmitControlScreenChanges")
check("the real scanner FLAGS an ungated marker", found and bad == ["naughty"], str(bad))
found, ok_ = scan_ungated(
    "def polite():\n    assert_may_write('x')\n    return 'SubmitControlScreenChanges'\n",
    "SubmitControlScreenChanges")
check("  ...and passes a gated one", found and ok_ == [], str(ok_))
found, _ = scan_ungated("def unrelated():\n    pass\n", "SubmitControlScreenChanges")
check("  ...and reports a MISSING marker as not-found, which the checks above turn red",
      not found)

# ── ENROLMENT IS KEYED ON OWNERSHIP, NOT ON THE ENVIRONMENT'S NAME ───────────────────────────
#
# The OWNER of cloud:alarm.com mints the code and enrols (its device name, remember_me), and a
# process that does not own the reach submits nothing and mints nothing. This grades the source: the
# behaviour needs a real vendor account, and tests-alarm-owner.py grades the mint against stubs.
sys.path.insert(0, str(REPO / "tests-fixtures"))
import programs  # noqa: E402

_wire_src = (REPO / "api" / "wire_adc.py").read_text()
_mint = _wire_src[_wire_src.index("    async def mint(self):"):
                  _wire_src.index("    async def _keep_alive(self):")]
check("the world-keyed repair is gone from the worker", "def _adc_login" not in rk_src
      and "may_act()" not in rk_src)
check("the adc wire module's mint enrols with the name it is handed and remember_me",
      "device_name=self.device_name" in _mint and "remember_me=True" in _mint
      and "gethostname" not in _wire_src)
PROGRAMS = programs.program_set()
check("the program set the import scan enumerates holds the split adc wire module and the "
      "mailbox module, and no test", {"api/wire_adc.py", "api/otp_mailbox.py"} <= set(PROGRAMS)
      and not any(p.startswith("tests-") for p in PROGRAMS), str(sorted(PROGRAMS)))
_all = "".join(PROGRAMS.values())
check("no path submits a code without enrolling — `remember_me=False` nowhere in the program set",
      "remember_me=False" not in _all)
check("and `async_submit_otp(` exactly once in the program set",
      _all.count("async_submit_otp(") == 1, str(_all.count("async_submit_otp(")))

print("\nstatus:", "ok" if not fail else "FAILED")
sys.exit(fail)
