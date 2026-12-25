#!/usr/bin/env python3
"""The shades, watched and jogged, at a stubbed door.

  * the jog issues one away act and one restore per shade, the away acts concurrently;
  * an unmoved shade's away act is `verified: false` (the door's grade under the 0.03 step);
  * a restore refused, `verified: false` or `verified: null` gets exactly one second act;
  * the verdict reads the restore's `state` where it verified and the held reading otherwise,
    saying which;
  * a shade with battery and signal null, or no position, is not jogged;
  * `--no-jog` issues none, and a shade whose class turns from `no-contact` to `low-battery`
    writes a row and alerts;
  * deciding on a lost family's key, `--no-jog` records `no-reading` with the family's reason.

    python3 tests-shades.py
"""
import json
import pathlib
import sys
import threading
import time

REPO = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "api"))
sys.path.insert(0, str(REPO / "tests-fixtures"))

import alert_door  # noqa: E402
import logic_rig  # noqa: E402
from logic_rig import absent, cell  # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print(f"{'ok  ' if ok else 'FAIL'}  {label}" + (f"\n          {detail}" if detail and not ok
                                                    else ""))
    if not ok:
        FAILED.append(label)


door = logic_rig.StubDoor().env()
store = logic_rig.StubStore().env()
from logic import memory  # noqa: E402
from logic import shades  # noqa: E402


def shade(pos=0.5, bat=3, sig=-50):
    return {"position": cell(pos), "battery": cell(bat), "signal": cell(sig)}


def run(rule_obj, readings, jog):
    rule_obj.book.read_back(shades.shade_keys(readings))
    (rule_obj.jog if jog else rule_obj.watch)(readings)
    rule_obj.book.finish(budget=5)


alerts = alert_door.AlertDoor()
alerts.env()


def make(rule=shades.JOG_RULE):
    return shades.Shades(out=lambda *a: None, rule=rule)


def sent(check):
    return [a for a in alerts.alerts if a["labels"]["check"] == check]


print("the jog")
door.readings = {"powerview:1": shade(0.5), "powerview:2": shade(0.02),
                 "powerview:3": shade(0.5, bat=None, sig=None),
                 "powerview:4": {"position": cell(None), "battery": cell(3), "signal": cell(-50)}}
times = {}
lock = threading.Lock()


def away_then_restore(key, verb, body):
    target = body["params"]["primary"]
    if target not in (0.5, 0.02):              # an away act
        with lock:
            times.setdefault(key, []).append(time.monotonic())
        time.sleep(0.4)
        with lock:
            times[key].append(time.monotonic())
        return {"accepted": True, "verified": key != "powerview:2",
                "state": None}
    return {"accepted": True, "verified": True,
            "state": {"position": cell(target, source="powerview"),
                      "battery": cell(2, source="powerview"),
                      "signal": cell(-60, source="powerview")}}


door.on_act = away_then_restore
run(make(), {"readings": door.readings, "lost": []}, jog=True)
acts1 = door.acted("powerview:1")
check("one away act and one restore per jogged shade, the away 0.03 off",
      [a["params"]["primary"] for a in acts1] == [0.47, 0.5]
      and [a["params"]["primary"] for a in door.acted("powerview:2")] == [0.05, 0.02],
      str([a["body"]["params"] for a in door.acts]))
s1, s2 = times.get("powerview:1"), times.get("powerview:2")
check("the away acts run concurrently", s1 and s2 and s1[0] < s2[1] and s2[0] < s1[1],
      str(times))
check("a shade with battery and signal null, or no position, is not jogged",
      door.acted("powerview:3") == [] and door.acted("powerview:4") == [])
rows = {r["subject"]: r for r in store.decisions("shades")}
check("the verdict reads the restore's `state` where it verified, saying which",
      rows["powerview:1"]["decision"]["from"] == "the restore's verify read"
      and "battery medium" in rows["powerview:1"]["decision"]["detail"],
      str(rows["powerview:1"]["decision"]))
check("an unmoved shade's away act is `verified: false`, and the row keeps it",
      rows["powerview:2"]["decision"]["away"]["verified"] is False)
check("a shade not jogged is decided on the held reading: no-contact is BAD",
      rows["powerview:3"]["decision"]["verdict"] == "BAD"
      and rows["powerview:3"]["decision"]["class"] == "no-contact")

for answer, label in (((409, "busy"), "refused"), ({"accepted": True, "verified": False},
                                                     "`verified: false`"),
                      ({"accepted": True, "verified": None}, "`verified: null`")):
    store.rows.clear()
    door.acts.clear()
    door.readings = {"powerview:1": shade(0.5)}
    calls = {"n": 0}

    def scripted(key, verb, body, _a=answer):
        calls["n"] += 1
        if calls["n"] == 1:
            return {"accepted": True, "verified": True}
        return _a
    door.on_act = scripted
    run(make(), {"readings": door.readings, "lost": []}, jog=True)
    row = store.decisions("shades", "powerview:1")[-1]
    check(f"a restore {label} gets exactly one second act, and two such answers are LEFT OFF",
          len(door.acted("powerview:1")) == 3 and row["decision"]["class"] == "left-off"
          and row["decision"]["from"] == "the held reading", f"{len(door.acts)} {row['decision']}")
door.on_act = None

print("\nthe scheduled watcher")
store.rows.clear()
door.acts.clear()
alerts.clear()
door.readings = {"powerview:7": shade(0.5, bat=None, sig=None)}
run(make(shades.WATCH), {"readings": door.readings, "lost": []}, jog=False)
check("`--no-jog` issues no act", door.acts == [])
n_rows, n_posts = len(store.decisions("shades")), len(sent("powerview:7"))
run(make(shades.WATCH), {"readings": door.readings, "lost": []}, jog=False)
check("an unchanged class writes no row and is sent again, under the same key",
      len(store.decisions("shades")) == n_rows and len(sent("powerview:7")) == n_posts + 1
      and sent("powerview:7")[-1]["labels"]["reason"] == "BAD:no-contact",
      json.dumps(sent("powerview:7")[-1:]))
door.readings = {"powerview:7": shade(0.5, bat=1, sig=-80)}
run(make(shades.WATCH), {"readings": door.readings, "lost": []}, jog=False)
row = store.decisions("shades", "powerview:7")[-1]
check("a shade whose class turns from `no-contact` to `low-battery` writes a row and alerts",
      row["decision"]["class"] == "low-battery"
      and [a["labels"]["reason"] for a in sent("powerview:7")[-2:]]
      == ["BAD:no-contact", "BAD:low-battery"]
      and sent("powerview:7")[-1]["annotations"]["summary"].startswith(
          "powerview:7 BAD (low-battery): battery low")
      and row["on"] == {"kind": "schedule"} and row["alerted"] is True, str(row))

print("\nan unjudged shade")
door.readings = {"powerview:7": {"position": cell(0.5, age=5000), "battery": cell(1),
                                 "signal": cell(-80)}}
for n in (1, 2):
    alerts.clear()
    run(make(shades.WATCH), {"readings": door.readings, "lost": []}, jog=False)
    row = store.decisions("shades", "powerview:7")[-1]
    got = sent("powerview:7")
    check(f"unjudged run {n} re-sends the newest verdict `not read this run`, its row carrying "
          f"the standing alert_key", got and got[-1]["labels"]["reason"] == "BAD:low-battery"
          and "not read this run" in got[-1]["annotations"]["description"]
          and row["non_act"] == memory.STALE
          and row["decision"]["alert_key"] == "BAD:low-battery", json.dumps([row, got])[:600])

print("\nthe jog sends through the same path")
alerts.clear()
door.readings = {"powerview:7": shade(0.5, bat=1, sig=-80)}
door.on_act = None
run(make(), {"readings": door.readings, "lost": []}, jog=True)
row = store.decisions("shades", "powerview:7")[-1]
check("a jog writes its row `on: request`, `alerted` from its post, and sends the shade",
      row["on"] == {"kind": "request"} and row["alerted"] is True
      and sent("powerview:7") and row["decision"]["alert_key"].startswith("BAD:"),
      json.dumps(row)[:300])

print("\na dark family")
store.rows.clear()
dark = {"position": absent("powerview: the gateway did not answer"),
        "battery": absent("powerview: the gateway did not answer"),
        "signal": absent("powerview: the gateway did not answer")}
door.readings = {"powerview:8": dark}
door.lost = [{"family": "powerview", "reason": "the gateway did not answer",
              "types": ["shade"]}]
run(make(shades.WATCH), {"readings": door.readings, "lost": door.lost}, jog=False)
row = store.decisions("shades", "powerview:8")[-1]
check("deciding on a lost family's key, `--no-jog` records `no-reading` with the family's reason",
      row["non_act"] == memory.NO_READING
      and row["reason"] == "powerview: the gateway did not answer", str(row))
door.lost = []

door.stop()
store.stop()
alerts.stop()
print(f"\n{'FAIL' if FAILED else 'ok'}: {len(FAILED)} failed")
sys.exit(1 if FAILED else 0)
