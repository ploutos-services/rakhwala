#!/usr/bin/env python3
"""THE GARAGE OPENS ONCE, then not again until a person enables it from the chat.

`arrive` over a constructed door and store, in a home made for this test, and its real endpoint:

  * it starts disabled; `/garage on` enables one opening; a second arrival opens nothing;
  * the use is in the store BEFORE the door is told to open; a store that is away opens nothing;
  * a clear refusal gives the use back, and an act with no answer does not;
  * a restart changes nothing, enabled or not;
  * nobody answering within the time raises one alarm, by the second route; an answer stops it; an alarm
    that did not post is tried again;
  * the command is taken only with the chat server's token, from the one user, and never from the edge;
  * through the proxy beside the program the same holds, by the address that proxy saw;
  * without the setting every arrival may open the door, as before.

    python3 tests-garage-once.py
"""
import json
import os
import pathlib
import socket
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

REPO = pathlib.Path(__file__).resolve().parent
HOME = pathlib.Path(tempfile.mkdtemp())
(HOME / "homes.json").write_text((REPO / "homes.json").read_text())
NAME = json.loads((REPO / "homes.json").read_text())["homes"][0]["name"]
(HOME / "rules.json").write_text(json.dumps({"arrive": {
    "home": NAME, "reaches": ["cloud:alarm.com"], "lights": "hue:cottage:3", "garage": "adc:Door A",
    "sun": "sun:cottage", "panel": "adc:House", "lights_minutes": 15, "garage_answer_minutes": 60}}))
os.environ["RAKHWALA_SETTINGS"] = str(HOME)
for p in ("", "api", "tests-fixtures"):
    sys.path.insert(0, str(REPO / p))

import logic_rig
from logic_rig import cell

FAILED = []


def check(label, ok, detail=""):
    print(f"{'ok  ' if ok else 'FAIL'}  {label}" + (f"\n          {detail}" if detail and not ok else ""))
    if not ok:
        FAILED.append(label)


door = logic_rig.StubDoor().env()
store = logic_rig.StubStore().env()

from logic import (
    alert,
    arrive,
    arrive_door,
)

GARAGE, USE = arrive.GARAGE, arrive.USE
door.readings = {arrive.PARTITION: {"state": cell("DISARMED")}, GARAGE: {"state": cell("CLOSED")}}
clock = {"t": time.time()}


def rule(**k):
    posts, alarms = [], []

    def alarm(check_name, text, description=""):
        alarms.append(text)
        return (k.get("alarm_lands", [True])[0], "suite")
    r = arrive.Arrive(post=lambda c, t, d="": (posts.append(t), (True, "suite"))[1], alarm=alarm,
                      out=lambda *a: None, clock=lambda: clock["t"],
                      **{n: v for n, v in k.items() if n == "answer_minutes"})
    return r, posts, alarms


def reset():
    store.down = False
    store.rows.clear()
    door.acts.clear()
    door.script.clear()
    door.on_act = None


def opened():
    return len(door.acted(GARAGE, "open"))


def settle(r):
    r.book.finish(budget=5)


print("once, and then a person")
reset()
r, posts, alarms = rule()
r.fire()
check("it starts disabled: the first arrival opens nothing and says how to enable it",
      opened() == 0 and "/garage on" in posts[-1], posts[-1])
check("/garage on enables", r.command("on").startswith("Enabled"))
r.fire()
check("the next arrival opens the door, and asks for an answer",
      opened() == 1 and "/garage ok" in posts[-1], posts[-1])
r.fire()
check("one more opens nothing", opened() == 1 and "NOT opened" in posts[-1], posts[-1])
r.command(" OK ")
r.fire()
check("/garage ok answers and leaves it disabled", opened() == 1 and not r.once.enabled())
said = r.command("ok")
check("a second ok says nothing is waiting", "Nothing is waiting" in said, said)
r.command("on")
check("on, said twice, stores one row", r.command("on") == "It is enabled already.")
said = r.command("open")
check("any other word explains the two and changes nothing", "/garage on" in said and r.once.enabled())

print("\nstored before the door moves")
reset()
r, posts, _ = rule()
r.command("on")
seen = []
door.on_act = lambda key, verb, body: seen.append(
    [d["decision"] for d in store.decisions("arrive", USE)][-1] if key == GARAGE else None)
r.fire()
last = seen[-1] if seen else None
last = json.loads(last) if isinstance(last, str) else last
check("the use is in the store when the door is told to open", bool(last) and last.get("used") is True
      and last.get("enabled") is False, str(seen))
reset()
r, posts, _ = rule()
r.command("on")
store.down = True
r.fire()
check("a store that is away: nothing opened, and it says so",
      opened() == 0 and "could not be" in posts[-1], posts[-1])
check("  ...and an answer that cannot be kept is not said to be done", r.command("ok").startswith("Not done"))
store.down = False
reset()
r, posts, _ = rule()
r.command("on")
real = r.book.store


class Reads:
    """The store takes no row and still answers a read."""
    def get(self, *a, **k):
        return real.get(*a, **k)

    def put(self, row, timeout=None):
        import ledger
        raise ledger.StoreUnavailable("suite: takes no row")


r.book.store = Reads()
r.fire()
check("a use that cannot be stored opens nothing", opened() == 0 and "could not be stored" in posts[-1], posts[-1])

print("\nwhat counts as used")
for reason, back in (("precondition-unmet", True), ("busy", True), ("unreachable", False),
                     ("session-lost", False), (None, False)):
    reset()
    r, posts, _ = rule()
    r.command("on")
    door.script[(GARAGE, "open")] = [(409, reason)]
    r.fire()
    settle(r)
    fresh, _, _ = rule()
    fresh.book.read_back(fresh.subjects())
    check(f"refused {reason or 'with no name'}: " + ("given back" if back else "used, the door may have moved"),
          fresh.once.enabled() is back and ("MAY have" in posts[-1]) is not back, posts[-1])

print("\na restart changes nothing")
reset()
r, _, _ = rule()
r.command("on")
settle(r)
r, _, _ = rule()
r.fire()
check("enabled before it, enabled after", opened() == 1)
settle(r)
r, _, _ = rule()
r.fire()
check("used before it, used after", opened() == 1)

print("\nnobody answers")
clock["t"] += 59 * 60
settle(r)
r, _, alarms = rule()
r.book.read_back(r.subjects())
r.once.tick()
check("before the hour: no alarm, across a restart", alarms == [])
clock["t"] += 2 * 60
r.once.tick()
check("after it: one alarm, naming the opening", len(alarms) == 1 and "nobody answered" in alarms[0], str(alarms))
r.once.tick()
check("  ...once", len(alarms) == 1)
check("  ...and the door stays disabled", not r.once.enabled())
reset()
r, _, alarms = rule()
r.command("on")
r.fire()
r.command("on")
clock["t"] += 61 * 60
r.once.tick()
check("answered in time: no alarm", alarms == [])
reset()
lands = [False]
r, _, alarms = rule(alarm_lands=lands)
r.command("on")
r.fire()
clock["t"] += 61 * 60
r.once.tick()
lands[0] = True
r.once.tick()
r.once.tick()
check("an alarm that did not post is tried at the next tick, and then no more", len(alarms) == 2, str(len(alarms)))
sent = []
real_fire, alert.fire = alert.fire, lambda *a, **k: (sent.append((a, k)), (True, "suite"))[1]
alert.alarm("garage-unanswered", "garage-unanswered suite")
alert.fire = real_fire
check("the alarm is an event with the second route's label", sent[0][0][0] == alert.EVENT
      and sent[0][1] == {"page": "offsite"}, str(sent))

print("\nthe command's door")
EDGE, TOKEN, USER = "127.0.0.9", "suite-chat-token", "suite-user"   # pragma: allowlist secret
ok = {"token": [TOKEN], "user_id": [USER], "text": ["on"]}


def refused(form, peer="127.0.0.1", trusted=(EDGE,), token=TOKEN, user=USER):
    got = arrive_door.command_refused(form, peer, trusted, token, user)
    return got and got[0]


check("the chat server's own call is admitted", refused(ok) is None)
check("from the public edge it is refused, whatever it carries", refused(ok, peer=EDGE) == 404)
check("a wrong token is refused", refused(dict(ok, token=["x"])) == 401 and refused({}) == 401
      and refused(dict(ok, token=["é"])) == 401)   # pragma: allowlist secret
check("another user is refused", refused(dict(ok, user_id=["someone"])) == 403)
check("with no edge, no token or no user named, nobody is admitted",
      refused(ok, trusted=()) == 503 and refused(dict(ok, token=[""]), token="") == 503 and refused(ok, user="") == 503)

reset()
s = socket.socket()
s.bind(("127.0.0.1", 0))
port = s.getsockname()[1]
s.close()
os.environ.update(ARRIVE_TOKEN="suite-arrive", ARRIVE_PORT=str(port), RAKHWALA_EDGE_BIND="127.0.0.1",   # pragma: allowlist secret
                  ARRIVE_TRUSTED_PROXIES=EDGE, GARAGE_COMMAND_TOKEN=TOKEN, GARAGE_COMMAND_USER=USER)   # pragma: allowlist secret
r, posts, _ = rule()
threading.Thread(target=arrive_door.serve, kwargs={"rule": r, "out": lambda *a: None}, daemon=True).start()
for _ in range(100):
    try:
        socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
        break
    except OSError:
        time.sleep(0.05)


def send(form, path="/garage", **headers):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=urllib.parse.urlencode(form).encode(),
                                 headers={k.replace("_", "-"): v for k, v in headers.items()})
    try:
        with urllib.request.urlopen(req, timeout=10) as a:
            return a.status, a.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


code, body = send({"token": TOKEN, "user_id": USER, "text": "on"})
check("the endpoint answers the person in the chat's own form", code == 200
      and json.loads(body)["response_type"] == "ephemeral" and "Enabled" in json.loads(body)["text"], f"{code} {body}")
check("  ...and the door is enabled, with no arrival fired", r.once.enabled() and door.acts == [])
code, _ = send({"token": "wrong", "user_id": USER, "text": "on"})
check("a wrong token at the endpoint is refused and announced", code == 401 and "REFUSED" in posts[-1], f"{code} {posts}")
code, _ = send({"token": TOKEN, "user_id": USER, "text": "x" * 9000})
check("a body past the bound is refused", code == 413, str(code))
code, _ = send({"token": TOKEN, "user_id": USER}, path="/")
check("the chat's token is not the Shortcut's: on the arrival path it is refused", code == 401, str(code))
code, _ = send({"token": TOKEN, "user_id": USER, "text": "on"}, X_Real_IP=EDGE)
check("with no relay named, what a caller types in X-Real-IP judges nothing", code == 200, str(code))
if arrive_door.serving["server"] is not None:
    arrive_door.serving["server"].shutdown()

print("\nthrough the proxy beside the program")
RELAY, CHAT, PHONE = "127.0.0.1", "192.0.2.7", "198.51.100.20"


def named(seen, chain, relays=(RELAY,)):
    return arrive_door.caller_of(RELAY, {"X-Real-IP": seen, "X-Forwarded-For": chain}, (EDGE,), relays)


check("the phone is named, and the edge it came by", named(EDGE, f"{PHONE}, {EDGE}") == f"{PHONE} via {EDGE}",
      named(EDGE, f"{PHONE}, {EDGE}"))
got = named(EDGE, f"203.0.113.5, {EDGE}, {PHONE}, {EDGE}")
check("a typed X-Forwarded-For never becomes the named address", got == f"{PHONE} via {EDGE}", got)
got = named(EDGE, "203.0.113.5")
check("  ...nor where the edge's own entry is missing", got == EDGE, got)
check("a caller that is not the edge is named alone", named(CHAT, f"{PHONE}, {CHAT}") == CHAT)
check("with no relay named, the peer is named, as before", named(EDGE, PHONE, relays=()) == RELAY)

reset()
os.environ["ARRIVE_RELAYS"] = f"{RELAY}, 127.0.0.2"
said = []
r, posts, _ = rule()
arrive_door.serving["server"] = None
threading.Thread(target=arrive_door.serve, kwargs={"rule": r, "out": said.append}, daemon=True).start()
for _ in range(100):
    if arrive_door.serving["server"] is not None:
        break
    time.sleep(0.05)
on = {"token": TOKEN, "user_id": USER, "text": "on"}
code, _ = send(on, X_Real_IP=EDGE, X_Forwarded_For=f"{CHAT}, {PHONE}, {EDGE}")
check("the edge through the relay is refused the command", code == 404 and not r.once.enabled(), str(code))
code, _ = send(on)
check("a relay that names nobody is refused", code == 403 and not r.once.enabled(), str(code))
code, _ = send({}, path="/", Authorization="Bearer suite-arrive")   # pragma: allowlist secret
check("  ...the Shortcut's token with it too", code == 403 and door.acts == [], str(code))
code, _ = send(on, X_Real_IP=CHAT, X_Forwarded_For=CHAT)
check("the chat server through the relay is admitted", code == 200 and r.once.enabled(), str(code))
code, _ = send({}, path="/", Authorization="Bearer wrong", X_Real_IP=EDGE,   # pragma: allowlist secret
               X_Forwarded_For=f"203.0.113.5, {PHONE}, {EDGE}")
check("a wrong token's alert and log line name the phone", code == 401 and f"from {PHONE} via {EDGE}:" in posts[-1]
      and any(f"{PHONE} via {EDGE} " in line for line in said), f"{code} {posts} {said}")
if arrive_door.serving["server"] is not None:
    arrive_door.serving["server"].shutdown()
del os.environ["ARRIVE_RELAYS"]

print("\nwithout the setting")
reset()
r, posts, _ = rule(answer_minutes=None)
r.fire()
r.fire()
check("every arrival may open the door", opened() == 2 and "/garage" not in posts[-1], posts[-1])
check("no use is kept", store.decisions("arrive", USE) == [] and r.subjects() == [arrive.LIGHTS, GARAGE])
settle(r)

door.stop()
store.stop()
print(f"\n{'FAIL' if FAILED else 'ok'}: {len(FAILED)} failed")
sys.exit(1 if FAILED else 0)
