"""command-check: a VISIBLE nudge and its restore at the door, human-watched, one house at a time, a
decision row per device; and the report, folded from the command ledger alone.

The watcher has to see things actually happening, so the walk makes a value MOVE (a light dims, a
shade steps), pauses for the watcher, then restores it — each act at its instance's door by key, each
waiting its verify. Graded against a stub door: no house is touched.

    python3 tests-command-check.py
"""
import datetime
import pathlib
import sys

REPO = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "api"))
sys.path.insert(0, str(REPO / "tests-fixtures"))

import logic_rig
from logic_rig import cell

fail = 0


def check(label, ok, detail=""):
    global fail
    print(f"{'ok  ' if ok else 'FAIL'}  {label}" + (f"\n          {detail}" if detail and not ok
                                                    else ""))
    if not ok:
        fail = 1


door = logic_rig.StubDoor().env()
store = logic_rig.StubStore().env()
from logic import (
    command_check,
    memory,
)

DEVICES = [
    {"key": "powerview:1", "name": "Test Shade", "type": "shade", "house": "COTTAGE"},
    {"key": "hue:cottage:2", "name": "Test Light", "type": "light", "house": "COTTAGE"},
    {"key": "adc:Test Garage Door", "name": "Test Garage", "type": "garage-door", "house": "COTTAGE"},
    {"key": "mac:00:00:5E:00:53:03", "name": "Test Printer", "type": "appliance", "house": "COTTAGE"},
    {"key": "hue:cottage:4", "name": "Sticky Light", "type": "light", "house": "COTTAGE"},
    {"key": "hue:cottage:5", "name": "Dark Light", "type": "light", "house": "COTTAGE"},
    {"key": "hue:cabin:6", "name": "Cabin Thing", "type": "light", "house": "CABIN"},
    {"key": "mac:00:00:5E:00:53:07", "name": "Switch", "type": "infrastructure", "house": "COTTAGE"},
]
door.devices = DEVICES
door.readings = {"powerview:1": {"position": cell(0.5)}, "hue:cottage:2": {"brightness": cell(0.4)},
                 "hue:cottage:4": {"brightness": cell(0.4)},
                 "hue:cottage:5": {"brightness": logic_rig.absent("hue: unanswered")},
                 "hue:cabin:6": {"brightness": cell(0.4)}}
door.script[("hue:cottage:4", "set_brightness")] = [{"accepted": True, "verified": True},
                                               (409, "busy")]


def walk(*args):
    lines = []
    w = command_check.Walk(out=lines.append, ask=lambda prompt: "")
    rc = w.run("COTTAGE", yes="--yes" in args, listing="--list" in args)
    w.book.finish(budget=5)
    return rc, "\n".join(lines), w


print("--list")
rc, out, _ = walk("--list")
check("--list commands nothing and writes no row", door.acts == [] and not store.decisions())
check("--list marks the garage NEEDS-A-PERSON", "NEEDS-A-PERSON" in out and "Test Garage" in out)
check("--list marks the shade and the lights as a nudge", out.count("would nudge") >= 3, out)

print("\nthe walk")
rc, out, w = walk("--yes")
acts = [(a["key"], a["params"]) for a in door.acted()]
shade = [p for k, p in acts if k == "powerview:1"]
check("the walk acts at the door BY KEY", door.acts and all(a["body"].get("key")
                                                           for a in door.acts), str(door.acts))
check("the shade got TWO acts — a nudge and a restore", shade == [{"primary": 0.6},
                                                                  {"primary": 0.5}], str(shade))
check("the light was dimmed and restored (0.4 -> 0.7 -> 0.4)",
      [p for k, p in acts if k == "hue:cottage:2"] == [{"brightness": 0.7}, {"brightness": 0.4}])
check("the garage, the appliance, the other house's device and the switch were never commanded",
      not any(k in ("adc:Test Garage Door", "mac:00:00:5E:00:53:03", "hue:cabin:6",
                    "mac:00:00:5E:00:53:07") for k, _ in acts), str(acts))
rows = {r["subject"]: r for r in store.decisions("command-check")}
check("one decision row per device of the house it walked (the switch is not walked)",
      set(rows) == {"powerview:1", "hue:cottage:2", "adc:Test Garage Door", "mac:00:00:5E:00:53:03",
                    "hue:cottage:4", "hue:cottage:5"}, str(sorted(rows)))
ok = rows["powerview:1"]
check("`ok` carries the restore's `ledger_ref`, the nudge's in `decision`",
      ok["decision"]["outcome"] == "ok" and ok["ledger_ref"] and ok["decision"]["nudge"]
      and ok["ledger_ref"] != ok["decision"]["nudge"], str(ok))
rf = rows["hue:cottage:4"]
check("`restore-failed` is `decided-and-not-taken`, the restore's refusal the reason, decision "
      "{outcome, left_at, nudge}", rf["non_act"] == memory.NOT_TAKEN and rf["reason"] == "busy"
      and set(rf["decision"]) == {"outcome", "left_at", "nudge"}
      and rf["decision"]["left_at"] == 0.7, str(rf))
check("  ...and a device left changed is SHOUTED", "LEFT CHANGED" in out, out)
for key, outcome in (("adc:Test Garage Door", "needs-a-person"),
                     ("mac:00:00:5E:00:53:03", "no-value"), ("hue:cottage:5", "no-value")):
    r = rows[key]
    check(f"`{outcome}` acts on nothing: non-act and reason null, complete, decision {{outcome}}",
          r["decision"] == {"outcome": outcome} and r["non_act"] is None and r["reason"] is None
          and r["complete"] is True, str(r))
check("every row is `on: request` and `command-check`'s",
      all(r["on"] == {"kind": "request"} for r in rows.values()))
check("rc is non-zero because Sticky Light failed", rc == 1, f"rc={rc}")

store.rows.clear()
door.acts.clear()
door.script[("powerview:1", "set_position")] = [(409, "not-owner")]
rc, out, _ = walk("--yes")
r = {r["subject"]: r for r in store.decisions("command-check")}["powerview:1"]
check("`refused-on-nudge` is `decided-and-not-taken`, the refusal the reason, decision "
      "{outcome}, nothing moved", r["decision"] == {"outcome": "refused-on-nudge"}
      and r["reason"] == "not-owner" and len(door.acted("powerview:1")) == 1, str(r))
door.script.clear()
store.rows.clear()
door.state_down = True
rc, out, _ = walk("--yes")
door.state_down = False
r = {r["subject"]: r for r in store.decisions("command-check")}["powerview:1"]
check("`read-failed` is `no-reading`, `owner-unreachable` with the door's error, incomplete",
      r["non_act"] == memory.NO_READING and r["reason"].startswith("owner-unreachable")
      and r["complete"] is False, str(r))
door.down = True
door.devices = []
rc, out, _ = walk("--yes")
door.down = False
door.devices = DEVICES
check("a door that serves no roster is rc 1, said", rc == 1 and "did not answer" in out, out)
store.rows.clear()
said = []
w = command_check.Walk(out=said.append, ask=lambda p: "s")
w.run("COTTAGE")
w.book.finish(budget=5)
r = {r["subject"]: r for r in store.decisions("command-check")}["powerview:1"]
check("`watcher-skipped` acts on nothing and is complete", r["decision"] == {"outcome":
                                                                             "watcher-skipped"}
      and r["complete"] is True)

print("\n--report")
now = datetime.datetime.now(datetime.UTC)
old = (now - datetime.timedelta(days=40)).isoformat()
recent = (now - datetime.timedelta(days=1)).isoformat()
ROWS = [{"device": "Test Shade", "verb": "set_position", "by": "command-check", "at": recent,
         "outcome": {"accepted": True, "verified": True}},
        {"device": "Test Light", "verb": "on", "by": "act-door", "at": old,
         "outcome": {"accepted": True, "verified": True}},
        {"device": "Drape", "verb": "open", "by": "act-door", "at": recent,
         "outcome": {"accepted": True, "verified": None}},
        {"device": "Gone Device", "verb": "on", "by": "act-door", "at": recent,
         "outcome": {"accepted": True, "verified": True}},
        {"device": "Silent Lamp", "verb": "on", "by": "act-door", "at": recent,
         "outcome": {"accepted": None, "reason": "unreachable", "verified": None}},
        {"device": "Test Shade", "verb": "open", "by": "act-door", "at": now.isoformat(),
         "outcome": {"accepted": None, "reason": "unreachable", "verified": None}},
        {"device": "Refusing Lamp", "verb": "on", "by": "act-door", "at": recent,
         "outcome": {"accepted": False, "reason": "device-declined", "verified": None}},
        {"device": "Drape", "verb": "close", "by": "act-door", "at": old,
         "outcome": {"accepted": None, "reason": "unreachable", "verified": None}}]
PARTIAL = (DEVICES + [{"key": "somfy:1", "name": "Drape", "type": "drape", "house": "COTTAGE"},
                      {"key": "hue:8", "name": "Silent Lamp", "type": "lamp", "house": "COTTAGE"},
                      {"key": "hue:9", "name": "Refusing Lamp", "type": "lamp", "house": "COTTAGE"}], [])
lines = []
door.acts.clear()
rc = command_check.report("COTTAGE", 30, out=lines.append, rows=ROWS, partial=PARTIAL)
out = "\n".join(lines)
check("--report commands nothing, rc 0", rc == 0 and door.acts == [], f"rc={rc}")
check("a verified command-ledger row reads PROVEN with when and by",
      any("PROVEN" in ln and "Test Shade" in ln and "command-check" in ln for ln in lines), out)
check("a proven command older than the bound is STALE",
      any("Test Light" in ln and "STALE" in ln for ln in lines), out)
check("the one-way drape is COMMANDED-ONLY and says no read exists",
      any("Drape" in ln and "COMMANDED-ONLY" in ln and "no read exists" in ln for ln in lines),
      out)
check("a command that was not answered is not counted as taken, nor one that was declined",
      not any("COMMANDED-ONLY" in ln and "Lamp" in ln for ln in lines), out)
check("a device whose newest command was not answered has a line of its own, beside what it had",
      sorted(ln.split("NOT ANSWERED")[1].split("  last")[0].strip() for ln in lines if "NOT ANSWERED" in ln)
      == ["Silent Lamp", "Test Shade"] and any("PROVEN" in ln and "Test Shade" in ln for ln in lines), out)
check("the report ages a device by its command-ledger rows alone: the walk's own decision rows "
      "fold nothing", "nudge-and-restore" not in out)
check("the default report counts the never-commanded and says how to see them",
      "--never" in out and not any("NEVER " in ln and "Test Garage" in ln for ln in lines), out)
lines = []
command_check.report("COTTAGE", 30, list_never=True, out=lines.append, rows=ROWS, partial=PARTIAL)
check("--never names them", any("Test Garage" in ln and "NEVER" in ln for ln in lines))
check("a ledger row for a device the register no longer holds still prints",
      any("not in register" in ln and "Gone Device" in ln for ln in lines))
lines = []
command_check.report("COTTAGE", 30, out=lines.append, rows=ROWS, partial=PARTIAL)
check("one house's report never mentions the other's device", "Cabin Thing" not in "\n".join(lines))
lines = []


def boom(*a, **k):
    raise memory.ledger.StoreUnavailable("suite: the ledger is down")


real = memory.ledger.read_rows
memory.ledger.read_rows = boom
rc = command_check.report("COTTAGE", 30, out=lines.append, partial=PARTIAL)
memory.ledger.read_rows = real
check("an unreadable ledger is rc 1 and says so, never an empty 'all fine'",
      rc == 1 and any("UNREAD" in ln for ln in lines), "\n".join(lines))

door.stop()
store.stop()
print("\nstatus:", "ok" if not fail else "FAILED")
sys.exit(fail)
