#!/usr/bin/env python3
"""The BluOS commands: play, pause, stop, skip, back, set_mute and preset.

  * each wire function puts the vendor's own path on the wire (API v1.7), at the write class
  * each one is gated: a process that owns no reach puts nothing on the wire
  * a player's `<error>` answer and a 404 preset are refused device-declined, never a success
  * a mute that is not a boolean and a preset id below 1 are refused, never coerced
  * the act dispatch maps each verb onto its wire function and its refusals
  * the type declares each verb and the driver row declares each wire call

The wire is stubbed with answers in the shape a player gives them.

    python3 tests-bluos-commands.py
"""
import json
import os
import pathlib
import sys

REPO = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(REPO / "api"))

import act        # noqa: E402
import bluos      # noqa: E402
import ownership  # noqa: E402
import register   # noqa: E402
import wire       # noqa: E402

failures = []


def check(label, ok, detail=""):
    print(("ok    " if ok else "FAIL  ") + label + ("" if ok else f"\n          {detail}"))
    if not ok:
        failures.append(label)


X = b'<?xml version="1.0" encoding="UTF-8"?>\n'
ANSWERS = {
    "/Play": (200, X + b"<state>stream</state>"),
    "/Pause": (200, X + b"<state>pause</state>"),
    "/Stop": (200, X + b"<state>stop</state>"),
    "/Skip": (200, X + b"<state>stream</state>"),
    "/Back": (200, X + b"<error><message>back disabled</message></error>"),
    "/Volume?mute=1": (200, X + b'<volume db="-100" mute="1" muteVolume="24">0</volume>'),
    "/Volume?mute=0": (200, X + b'<volume db="-34.2" mute="0">24</volume>'),
    "/Preset?id=1": (200, X + b"<state>stream</state>"),
    "/Preset?id=99": (404, b"<h1>Preset Not Found</h1>\n"),
}


class Wire:
    def __init__(self):
        self.sent = []

    def send(self, cls, method, url):
        path = url.rsplit(":11000", 1)[1]
        self.sent.append((cls, method, path))
        status, body = ANSWERS[path]
        return wire.Answer(status, {}, body, url)


# ── 1. the wire, with the gate open ──────────────────────────────────────────────────────────
real_gate = ownership.assert_may_write
gated = []
ownership.assert_may_write = lambda why: gated.append(why)

for verb, path, want in (("play", "/Play", "stream"), ("pause", "/Pause", "pause"),
                         ("stop", "/Stop", "stop"), ("skip", "/Skip", "stream")):
    w = Wire()
    got = getattr(bluos, verb)(w, "10.0.0.5")
    check(f"{verb} sends GET {path} at the write class and returns the player's answer",
          w.sent == [("write", "GET", path)] and got == {"answer": want}, f"{w.sent} {got}")

w = Wire()
try:
    bluos.back(w, "10.0.0.5")
    check("back on a radio stream: the player's <error> is Declined", False, "no raise")
except bluos.Declined as e:
    check("back on a radio stream: the player's <error> is Declined, naming its message",
          "back disabled" in str(e) and w.sent == [("write", "GET", "/Back")], str(e))

w = Wire()
check("set_mute(True) sends /Volume?mute=1 and reads mute back",
      bluos.set_mute(w, "10.0.0.5", True) == {"muted": True}
      and w.sent == [("write", "GET", "/Volume?mute=1")], str(w.sent))
w = Wire()
check("set_mute(False) sends /Volume?mute=0",
      bluos.set_mute(w, "10.0.0.5", False) == {"muted": False}
      and w.sent == [("write", "GET", "/Volume?mute=0")], str(w.sent))
for bad in (1, "true", None):
    w = Wire()
    try:
        bluos.set_mute(w, "10.0.0.5", bad)
        check(f"set_mute({bad!r}) is refused", False, "no raise")
    except bluos.CannotExpress:
        check(f"set_mute({bad!r}) is refused, never coerced, and nothing is sent", w.sent == [],
              str(w.sent))

w = Wire()
check("preset(1) sends /Preset?id=1", bluos.preset(w, "10.0.0.5", 1) == {"preset": 1}
      and w.sent == [("write", "GET", "/Preset?id=1")], str(w.sent))
w = Wire()
try:
    bluos.preset(w, "10.0.0.5", 99)
    check("preset(99), which the player lacks, is Declined", False, "no raise")
except bluos.Declined as e:
    check("preset(99), which the player lacks (404), is Declined, not unreachable",
          "99" in str(e), str(e))
for bad in (0, -1, 1.5, True, "1"):
    w = Wire()
    try:
        bluos.preset(w, "10.0.0.5", bad)
        check(f"preset({bad!r}) is refused", False, "no raise")
    except bluos.CannotExpress:
        check(f"preset({bad!r}) is refused and nothing is sent", w.sent == [], str(w.sent))

check("every one of the seven commands asked the gate",
      {g.split(" ")[1] for g in gated} >= {"play", "pause", "stop", "skip", "back", "set_mute",
                                           "preset"}, str(gated))

# ── 2. the gate shut: a process that owns no reach sends nothing ───────────────────────────
ownership.assert_may_write = real_gate
os.environ["RAKHWALA_ENVIRONMENT"] = "development"
os.environ["RAKHWALA_OWNS_REACHES"] = "[]"
os.environ["RAKHWALA_REACH_DIRECTORY"] = "{}"
ownership.reset()
for name, call in (("play", lambda w: bluos.play(w, "10.0.0.5")),
                   ("pause", lambda w: bluos.pause(w, "10.0.0.5")),
                   ("stop", lambda w: bluos.stop(w, "10.0.0.5")),
                   ("skip", lambda w: bluos.skip(w, "10.0.0.5")),
                   ("back", lambda w: bluos.back(w, "10.0.0.5")),
                   ("set_mute", lambda w: bluos.set_mute(w, "10.0.0.5", True)),
                   ("preset", lambda w: bluos.preset(w, "10.0.0.5", 1))):
    w = Wire()
    try:
        with ownership.reach_of_call("lan:cottage:bluos:x"):
            call(w)
        check(f"{name}: an unowned reach is refused at the gate", False, "it acted")
    except ownership.NotOwner:
        check(f"{name}: an unowned reach is refused at the gate and nothing is sent", w.sent == [],
              str(w.sent))

# ── 3. the dispatch ──────────────────────────────────────────────────────────────────────────
ownership.assert_may_write = lambda why: None
held = Wire()
real_held = act._held_or_new
act._held_or_new = lambda kind, values: held
for verb, values, path in (("play", {}, "/Play"), ("pause", {}, "/Pause"), ("stop", {}, "/Stop"),
                           ("skip", {}, "/Skip"), ("set_mute", {"muted": True}, "/Volume?mute=1"),
                           ("preset", {"id": 1}, "/Preset?id=1")):
    held.sent = []
    status, _ = act._bluos(verb, "10.0.0.5", values)
    check(f"act._bluos {verb} reaches {path}", status == 200 and held.sent[-1][2] == path,
          str(held.sent))
for verb, values, reason in (("back", {}, "device-declined"),
                             ("preset", {"id": 99}, "device-declined"),
                             ("preset", {"id": 0}, "out-of-range"),
                             ("set_mute", {"muted": "yes"}, "out-of-range"),
                             ("set_input", {}, "driver-cannot")):
    try:
        act._bluos(verb, "10.0.0.5", values)
        check(f"act._bluos {verb} {values} is refused {reason}", False, "no refusal")
    except register.Refused as e:
        check(f"act._bluos {verb} {values} is refused {reason}", e.reason == reason,
              f"{e.reason}: {e}")
act._held_or_new = real_held
ownership.assert_may_write = real_gate

# ── 4. the rows ──────────────────────────────────────────────────────────────────────────────
sys.path.insert(0, str(REPO / "tests-fixtures"))
import shipped  # noqa: E402
import register_publish  # noqa: E402
rows = {"corrections": register_publish.declared_corrections() + shipped.shipped_rows()}
audio = next(c for c in rows["corrections"]
             if c["table"] == "haDeviceType" and c["match"].get("type") == "audio")
driver = next(c for c in rows["corrections"]
              if c["table"] == "haDriver" and c["match"].get("driver") == "bluos")
actions = {a["verb"]: a for a in audio["columns"]["actions"]}
calls = {c["verb"] for c in json.loads(driver["columns"]["calls"])}
NEW = ["play", "pause", "stop", "skip", "back", "set_mute", "preset"]
check("the audio type declares every new verb", set(NEW) <= set(actions), sorted(actions))
check("the bluos driver row declares a wire call for every verb the type declares",
      set(actions) <= calls, sorted(set(actions) - calls))
check("the driver row keeps read, set_volume and identity", {"read", "set_volume", "identity"} <= calls,
      sorted(calls))
carries = set(driver["columns"]["carries"]["audio"])
for verb in NEW:
    v = actions[verb]["verify"]
    if v is not None:
        check(f"{verb} verifies {v['field']}, a field the driver carries", v["field"] in carries,
              sorted(carries))
check("skip, back and preset verify nothing",
      all(actions[v]["verify"] is None for v in ("skip", "back", "preset")))
check("set_mute reads back muted from its param",
      actions["set_mute"]["verify"] == {"field": "muted", "expect_from_param": "muted"})

print("\nstatus:", "FAILED" if failures else "PASSED")
sys.exit(1 if failures else 0)
