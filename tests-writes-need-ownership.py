#!/usr/bin/env python3
"""A WRITE HAPPENS ONLY IN THE OWNER OF ITS REACH.

An instance executes a write on a device only if it owns the reach of the route it would use, and an
instance that is handed no reach writes nothing, whatever its environment is called. No logic process
writes a device itself: each acts at its instance's door.

THE RULE, AND WHERE IT LIVES. The gate is inside the function that moves the thing — not only
at the door that calls it. rakhwala has two callers of every driver (the `/v1/act` door and the
worker's own subcommands), and a gate a caller has to remember is a gate with as many holes as
it has callers. Reads are deliberately untouched.

WHAT THIS FILE GRADES, and neither half is enough alone:

    1. BEHAVIOUR — every device-write verb, called for real by a process that may not write it,
       must raise before it reaches a wire: the owner asked about a reach it does not own, or no
       reach at all; an entry that is no writer, each logic entry included. The addresses handed
       in are unroutable, so a verb that got past the gate
       would hang rather than answer: the refusal has to be immediate.
    2. COVERAGE — the public verbs of every driver module are enumerated FROM THE SOURCE, and
       any verb whose name says it writes and whose body has no gate fails this file.

    python3 tests-writes-need-ownership.py
"""

import ast
import json
import os
import pathlib
import re
import sys

sys.path.insert(0, "api")

import entry  # noqa: E402
import ownership  # noqa: E402

REPO = pathlib.Path(__file__).resolve().parent
FAILURES = []


def check(label, ok, detail=""):
    print(f"{'ok  ' if ok else 'FAIL'}  {label}" + (f"  — {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(label)


# ── 1. BEHAVIOUR: each verb, called, by a process that may not write it ───────────────────────
#
# AN UNROUTABLE ADDRESS ON PURPOSE (192.0.2.1 is reserved for documentation and answers nothing):
# if the gate did not fire, these would block until their timeout, so a fast refusal
# is itself part of the evidence.
import adc  # noqa: E402
import bluos  # noqa: E402
import lutron  # noqa: E402
import miele  # noqa: E402
import nexia  # noqa: E402
import somfy  # noqa: E402
import samsung  # noqa: E402
import integra  # noqa: E402
import sony  # noqa: E402
import eero  # noqa: E402
import tuya  # noqa: E402

DEAD = "192.0.2.1"


class Reached(Exception):
    """The verb got past its gate and touched its wire."""


class DeadWire:
    """A wire every use of which raises Reached: a driver is handed its wire, so
    a verb that got past its gate meets this at once — the refusal has to come first."""

    class secrets:                                               # noqa: N801
        @staticmethod
        def add(*_a):
            pass

        def __new__(cls, text):
            return text

    def __getattr__(self, name):
        raise Reached(name)


W = DeadWire()
CASES = [
    ("lutron.set_level", "lan:cabin:lutron", lambda: lutron.set_level(W, DEAD, "u", "p", 1, 50)),
    ("somfy.execute", "lan:cottage:somfy", lambda: somfy.execute(W, DEAD, "t", "dev", "cmd")),
    ("tuya.set_dp", "lan:cottage:tuya", lambda: tuya.set_dp(W, DEAD, "k", "g", 1, True)),
    ("miele.set_power", "cloud:miele", lambda: miele.set_power(W, "t", "d", True)),
    ("miele.set_light", "cloud:miele", lambda: miele.set_light(W, "t", "d", True)),
    ("nexia.set_mode", "cloud:nexia", lambda: nexia.set_mode(W, None, "cool")),
    ("adc.command", "cloud:alarm.com", lambda: adc.command(W, "door", "open")),
    ("bluos.set_volume", "lan:cottage:bluos:x", lambda: bluos.set_volume(W, DEAD, 10)),
    ("sony.set_on", "lan:cottage:sony", lambda: sony.set_on(W, DEAD, "psk", True)),
    ("sony.set_input", "lan:cottage:sony", lambda: sony.set_input(W, DEAD, "psk", "hdmi1")),
    ("sony.key", "lan:cottage:sony", lambda: sony.key(W, DEAD, "psk", "Home")),
    ("sony.remote", "lan:cottage:sony", lambda: sony.remote(W, DEAD, "psk", "volume_up")),
    ("sony.select_device", "lan:cottage:sony", lambda: sony.select_device(W, DEAD, "psk", "Player")),
    ("sony.open_app", "lan:cottage:sony", lambda: sony.open_app(W, DEAD, "psk", "YouTube")),
    ("sony.close_apps", "lan:cottage:sony", lambda: sony.close_apps(W, DEAD, "psk")),
    ("sony.enter_text", "lan:cottage:sony", lambda: sony.enter_text(W, DEAD, "psk", "hello")),
    ("sony.set_picture", "lan:cottage:sony", lambda: sony.set_picture(W, DEAD, "psk", "brightness", "40")),
    ("sony.set_sound", "lan:cottage:sony", lambda: sony.set_sound(W, DEAD, "psk", "tvPosition", "tableTop")),
    ("sony.set_power_saving", "lan:cottage:sony", lambda: sony.set_power_saving(W, DEAD, "psk", "off")),
    ("sony.set_led", "lan:cottage:sony", lambda: sony.set_led(W, DEAD, "psk", False)),
    ("sony.restart", "lan:cottage:sony", lambda: sony.restart(W, DEAD, "psk")),
    ("integra.set_on", "lan:cottage:integra", lambda: integra.set_on(W, DEAD, True)),
    ("integra.set_volume", "lan:cottage:integra", lambda: integra.set_volume(W, DEAD, 30)),
    ("integra.step_volume", "lan:cottage:integra", lambda: integra.step_volume(W, DEAD, True)),
    ("integra.set_mute", "lan:cottage:integra", lambda: integra.set_mute(W, DEAD, True)),
    ("integra.set_input", "lan:cottage:integra", lambda: integra.set_input(W, DEAD, "tv")),
    ("integra.set_sound_mode", "lan:cottage:integra", lambda: integra.set_sound_mode(W, DEAD, "stereo")),
    ("integra.set_subwoofer", "lan:cottage:integra", lambda: integra.set_subwoofer(W, DEAD, -5)),
    ("integra.set_display_light", "lan:cottage:integra", lambda: integra.set_display_light(W, DEAD, "dim")),
    ("integra.set_sleep", "lan:cottage:integra", lambda: integra.set_sleep(W, DEAD, 30)),
    ("integra.key", "lan:cottage:integra", lambda: integra.key(W, DEAD, "menu")),
    ("samsung.set_on", "lan:cottage:samsung", lambda: samsung.set_on(W, DEAD, "t", "00:00:5E:00:53:00", True)),
    ("samsung.play", "lan:cottage:samsung", lambda: samsung.play(W, DEAD, "jNQXAC9IVRw")),
    ("eero.restart", "cloud:eero", lambda: eero.restart(W, "/2.2/eeros/0", "token")),
    ("eero.set_paused", "cloud:eero",
     lambda: eero.set_paused(W, "/2.2/eeros/0", "token", "00:00:5e:00:53:01", True)),
]


def run_all(reach_of):
    acted = []
    for name, reach, call in CASES:
        try:
            with ownership.reach_of_call(reach_of(reach)):
                call()
            acted.append(f"{name} ACTED")
        except ownership.NotOwner:
            pass
        except Exception as e:  # noqa: BLE001 — anything else means it reached the wire
            acted.append(f"{name} raised {type(e).__name__}")
    return acted


def hand(world, owns):
    os.environ["RAKHWALA_ENVIRONMENT"] = world
    os.environ["RAKHWALA_OWNS_REACHES"] = json.dumps(sorted(owns))
    os.environ["RAKHWALA_REACH_DIRECTORY"] = "{}"
    ownership.reset()


ALL = {r for _, r, _ in CASES}
# THE OWNER, asked about a reach it does not own — it refuses whatever the world.
entry.pin("api")
for world in ("production", "development", "staging"):
    hand(world, set())
    acted = run_all(lambda r: r)
    check(f"the owner owning nothing ({world}): every device write refuses `not-owner`",
          not acted, "; ".join(acted))
hand("production", ALL)
acted = run_all(lambda r: None)
check("the owner, every reach owned, but the write names NO reach: every write refuses",
      not acted, "; ".join(acted))
# AN ENTRY THAT IS NO WRITER, owned set and production notwithstanding.
for role in ("relay", "sweep", None):
    entry.pin(role)
    acted = run_all(lambda r: r)
    check(f"entry {role!r}, every reach owned, in production: every device write refuses",
          not acted, "; ".join(acted))
# A LOGIC ENTRY, in production with every reach owned: it acts at its instance's door and
# writes no device in its own process.
for role in ("presence", "arrive", "shades", "ups", "command-check"):
    entry.pin(role)
    hand("production", ALL)
    acted = run_all(lambda r: r)
    check(f"logic entry {role!r} in production, every reach owned: every device write refuses",
          not acted, "; ".join(acted))

# AND THE POSITIVE CONTROL, which is what makes the file mean anything: the owner of the reach must
# NOT be refused. Graded on the gate alone — the call meets the dead wire, and that is the proof
# the gate let it through.
for role, world, owns in (("api", "development", {"lan:cabin:lutron"}),):
    entry.pin(role)
    hand(world, owns)
    try:
        with ownership.reach_of_call("lan:cabin:lutron"):
            lutron.set_level(W, DEAD, "u", "p", 1, 50)
        got = "no exception"
    except ownership.NotOwner:
        got = "REFUSED"
    except Reached:
        got = "reached the wire"
    except Exception as e:  # noqa: BLE001
        got = type(e).__name__
    check(f"{role} ({world}, owning {sorted(owns) or 'nothing'}): a real call reaches the wire",
          got != "REFUSED", got)
entry.reset()
for k in ("RAKHWALA_ENVIRONMENT", "RAKHWALA_OWNS_REACHES", "RAKHWALA_REACH_DIRECTORY"):
    os.environ.pop(k, None)
ownership.reset()


# ── 2. COVERAGE: no write verb may exist without a gate, including one added later ────────────
#
# The names are the drivers' own vocabulary for moving something. A verb matching this and
# lacking a gate in its own body fails here BY NAME — which is the property that keeps this file
# honest as drivers are added.
WRITES = re.compile(r"^(set|turn|open|close|arm|disarm|start|stop|send|move|jog|activate|"
                    r"dispense|unlock|lock|run|command|execute|press|toggle)_?")

# A NAME-BASED SCAN HAS FALSE POSITIVES, and they are declared here with their reason rather
# than quietly excluded — the list is printed on every run, so an entry nobody can justify is
# visible. A verb whose name matches none of the words above is a name-based scan's blind spot, so
# the pattern carries `command` and `execute` for the likes of `adc.command`, which arms an alarm.
NOT_A_DEVICE_WRITE = {
    "adc.open": "the owner's sign-in: opens an HTTP session and a controller; it moves nothing",
    "adc.close": "closes the owner's session, its keep-alive task and its stream; moves nothing",
    "adc.open_stream": "opens the event stream the owner reads; it moves nothing",
    "adc.close_stream": "cancels the owner's stream task; it moves nothing",
    "adc.run": "submits a coroutine to the reach's own loop and waits — the gated verbs it "
               "carries are graded by name",
    "somfy.commands_of": "lists the commands a device declares it supports — a read of a dict "
                         "the gateway already returned, with no wire call of its own",
}
DRIVERS = ["adc", "bluos", "eero", "hue", "integra", "lutron", "miele", "nexia", "pentair", "powerview",
           "ring", "samsung", "smarthq", "smartthings", "somfy", "sony", "tcc", "tesla", "tuya"]

ungated, seen = [], 0
for mod in DRIVERS:
    f = REPO / "api" / f"{mod}.py"
    if not f.is_file():
        continue
    src = f.read_text()
    lines = src.splitlines()
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and WRITES.match(node.name):
            seen += 1
            body = "\n".join(lines[node.lineno - 1:node.end_lineno])
            if "assert_may_write" not in body and f"{mod}.{node.name}" not in NOT_A_DEVICE_WRITE:
                ungated.append(f"{mod}.{node.name}")

check("every write-named verb in every driver carries the gate in its own body",
      not ungated, f"ungated: {ungated}")
check("and the scan actually found verbs to check — an empty scan proves nothing",
      seen >= 8, f"{seen} verb(s) scanned")
print("     declared non-writes, with reasons: " +
      "; ".join(f"{k} ({v})" for k, v in NOT_A_DEVICE_WRITE.items()))

# ── 3. THE DOOR'S TRANSPORTS: one gated way in, and no second way ─────────────────────
#
# api/act.py dispatches every /v1/act command through one function, `_call`, which holds the
# gate. That is only worth anything if `_call` is the ONLY caller of each transport — a second
# caller would be a second route to a wire, with no gate on it. This asserts the shape rather
# than trusting it, and it is computed from the source so a new transport or a new caller is
# caught the day it is written.
act_src = (REPO / "api" / "act.py").read_text()
act_tree = ast.parse(act_src)
act_lines = act_src.splitlines()
# THE TRANSPORTS ARE WHAT THE GATED DISPATCHER DISPATCHES TO — read off
# `_call`'s own returns, never a list of names typed here. A transport is a function that puts a
# command on a vendor's wire, and `_call` is the one place that hands a verb to one; a helper
# that reads through `_call` (the state readers, the owner's identity read) is not a transport
# and needs no excuse, because it is not in that list. A transport somebody calls from anywhere
# else is a second route to a wire with no gate on it, and that is what this grades.
call_fn = next(n for n in act_tree.body
               if isinstance(n, ast.FunctionDef) and n.name == "_call")
# `_call` gates, then hands every call to `_dispatch`; the pair is the one way in.
dispatch_fn = next(n for n in act_tree.body
                   if isinstance(n, ast.FunctionDef) and n.name == "_dispatch")
# `_call` dispatches through the WIRES table (wire -> (its stub, its wire module)), the generic
# client a branch like any other; both are read off the source.
wires_node = next(n for n in act_tree.body if isinstance(n, ast.Assign)
                  and any(isinstance(t, ast.Name) and t.id == "WIRES" for t in n.targets))
TRANSPORTS = sorted({v.elts[0].id for v in wires_node.value.values
                     if isinstance(v, ast.Tuple) and isinstance(v.elts[0], ast.Name)}
                    | {r.value.func.id for fn in (call_fn, dispatch_fn) for r in ast.walk(fn)
                       if isinstance(r, ast.Return) and isinstance(r.value, ast.Call)
                       and isinstance(r.value.func, ast.Name) and r.value.func.id.startswith("_")
                       and r.value.func.id != "_dispatch"})
check("the dispatcher's transports are read from its table and its own returns",
      len(TRANSPORTS) >= 10, str(TRANSPORTS))
check("...and `_call` reaches the table it is graded by, through `_dispatch`",
      "_dispatch(" in ast.unparse(call_fn) and "WIRES.get(" in ast.unparse(dispatch_fn))

# THERE IS NO BROKER ROUTE: no read path leaves this door for another.
check("no broker route survives in the door", "_through_broker" not in act_src
      and "BROKER_URL_ENV" not in act_src)
callers = {t: set() for t in TRANSPORTS}
for n in ast.walk(act_tree):
    if isinstance(n, ast.FunctionDef):
        body = "\n".join(act_lines[n.lineno - 1:n.end_lineno])
        for t in TRANSPORTS:
            # A CALL OF `t`, never a longer name ending in it (`_sign_in_adc(` is not `_adc(`).
            if re.search(r"(?<![\w.])" + re.escape(t) + r"\(", body) and n.name != t:
                callers[t].add(n.name)

call_body = "\n".join(act_lines[call_fn.lineno - 1:call_fn.end_lineno])
check("the door's dispatcher `_call` holds the gate — the selector, before `_dispatch`",
      "_select(" in call_body
      and call_body.index("_select(") < call_body.index("_dispatch("))
d_callers = {n.name for n in ast.walk(act_tree) if isinstance(n, ast.FunctionDef)
             and n.name != "_dispatch"
             and "_dispatch(" in "\n".join(act_lines[n.lineno - 1:n.end_lineno])}
check("`_dispatch`'s only caller is `_call`", d_callers == {"_call"}, str(d_callers))

others = {t: sorted(c) for t, c in callers.items() if c and c != {"_dispatch"}}
check("every transport's only caller is that gated dispatcher", not others, str(others))
check("and there are transports to speak of — an empty list proves nothing",
      len(TRANSPORTS) >= 10, f"{len(TRANSPORTS)}: {TRANSPORTS}")

# ── 4. THE WORKER'S OWN WIRE WRITES ───────────────────────────────────────────────────────────
# The subcommands do not go through the door: they hold the wire themselves for the thermostats
# (TCC) and the shades (PowerView). Both are gated, and this states it where it can be checked.
rk = (REPO / "rakhwala.py").read_text()
rk_lines = rk.splitlines()
# THE MARKER IS FOLLOWED, NOT ASSUMED TO BE IN ONE FILE: a check that grades a file path fails when
# the code moves, not when the gate is missing. Every program this application ships is searched;
# wherever the marker lives, its enclosing function must hold the gate.
# The shade jog acts at its instance's door, and the shade write is the driver row's `set_position`
# template, dispatched through `_call`'s gate, which the write walk grades.
SOURCES = ([(REPO / "rakhwala.py")] + sorted((REPO / "api").glob("*.py"))
           + sorted((REPO / "logic").glob("*.py")) + sorted((REPO / "ours").glob("*.py")))
check("no program of the tree PUTs a shade position itself",
      not any("shades/positions" in p.read_text() for p in SOURCES))
for marker, what in (("SubmitControlScreenChanges", "the TCC thermostat write"),):
    fns, ungated_fns = [], []
    for path in SOURCES:
        text = path.read_text()
        if marker not in text:
            continue
        pl = text.splitlines()
        for n in ast.walk(ast.parse(text)):
            if (isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and marker in "\n".join(pl[n.lineno - 1:n.end_lineno])):
                fns.append(f"{path.name}:{n.name}")
                body = "\n".join(pl[n.lineno - 1:n.end_lineno])
                if "assert_may_write" not in body and ".select(" not in body:
                    ungated_fns.append(f"{path.name}:{n.name}")
    check(f"{what} exists in the tree — a vanished marker is a disabled check", bool(fns), marker)
    check(f"{what} is gated in every function that performs it", not ungated_fns,
          str(ungated_fns))

# THE NEGATIVE CONTROL for the scanner itself: an ungated write verb must be caught.
probe = ast.parse("def set_everything():\n    return 1\n")
caught = [n.name for n in ast.walk(probe)
          if isinstance(n, ast.FunctionDef) and WRITES.match(n.name)]
check("the scanner recognises a write-named verb", caught == ["set_everything"], str(caught))

print()
if FAILURES:
    print(f"FAILED: {len(FAILURES)} — " + ", ".join(FAILURES))
    sys.exit(1)
print("all checks passed — no device write leaves this application unless its process owns "
      "the reach")
