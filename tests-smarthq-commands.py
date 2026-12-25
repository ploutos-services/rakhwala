#!/usr/bin/env python3
"""THE OVEN'S COMMANDS, GRADED ON A STAND-IN CLOUD.

The listing and the ERD read below have the shapes GE's cloud gives: the userId on the listing,
0x510A 01, 0x5008 022600AA, 0x5100 all zeros. The write's shape is gehomesdk's
`async_set_erd_value`. The wire is a stand-in that answers by method and path; nothing reaches a
network.

    python3 tests-smarthq-commands.py
"""

import json
import os
import sys

sys.path.insert(0, "api")

import act             # noqa: E402
import entry           # noqa: E402
import ownership       # noqa: E402
import register        # noqa: E402
import smarthq         # noqa: E402
import wire            # noqa: E402

FAILURES = []
MAC = "00005E005320"
USER_ID = "suite0user0id"
REACH = "cloud:smarthq"


def check(label, ok, detail=""):
    print(f"{'ok  ' if ok else 'FAIL'}  {label}" + (f"  — {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(label)


class Stand:
    """GE's cloud by (method, path). `erds` is the appliance's memory, which a POST changes."""

    def __init__(self, remote="01", span="022600AA", post_status=200):
        self.erds = {"0x0001": "0B5A47503336364E54315353", "0x5100": "00" + "0000" * 6,
                     "0x5101": "00", "0x510A": remote, "0x5111": "00", "0x5008": span,
                     "0x5520": "0000", "0x0009": "00"}
        self.post_status = post_status
        self.sent = []
        self.secrets = wire.Secrets()

    def send(self, cls, method, url, *, json=None, **_):
        path = url.split("geappliances.com", 1)[1]
        self.sent.append({"cls": cls, "method": method, "path": path, "json": json})
        if method == "GET" and path == "/v1/appliance":
            return _answer(200, {"kind": "appliance#applianceList", "userId": USER_ID,
                                 "items": [{"applianceId": MAC, "type": "Oven",
                                            "online": "ONLINE"}]}, url)
        if method == "GET" and path == f"/v1/appliance/{MAC}/erd":
            return _answer(200, {"kind": "appliance#erdList", "userId": USER_ID,
                                 "applianceId": MAC,
                                 "items": [{"erd": k, "value": v, "time": "2030-01-01T00:00:00Z"}
                                           for k, v in self.erds.items()]}, url)
        if method == "POST" and path.startswith(f"/v1/appliance/{MAC}/erd/"):
            if self.post_status >= 400:
                return _answer(self.post_status, {"error": "refused"}, url)
            self.erds[json["erd"]] = json["value"]
            if json["erd"] == "0x5100":
                self.erds["0x5101"] = "00" if json["value"].strip("0") == "" else "01"
            return _answer(200, {}, url)
        raise AssertionError(f"no answer recorded for {method} {path}")

    def posts(self):
        return [s for s in self.sent if s["method"] == "POST"]


def _answer(code, body, url):
    return wire.Answer(code, {}, json.dumps(body).encode(), url)


def own(reaches):
    os.environ["RAKHWALA_ENVIRONMENT"] = "production"
    os.environ["RAKHWALA_OWNS_REACHES"] = json.dumps(reaches)
    os.environ["RAKHWALA_REACH_DIRECTORY"] = "{}"
    ownership.reset()


entry.pin("api")
own([REACH])

print("the cook-mode encoding (gehomesdk OvenCookModeConverter)")
check("bake 350: mode 01, set point 015e, five zero words",
      smarthq.cook_value("bake", 350) == "01015e" + "0000" * 5, smarthq.cook_value("bake", 350))
check("convection bake is CONVBAKE_NOOPTION, 18",
      smarthq.cook_value("convection bake", 400).startswith("120190"))
check("broil high, broil low, warm and proof are 12, 11, 15 and 13 with no set point",
      [smarthq.cook_value(m)[:6] for m in ("broil high", "broil low", "warm", "proof")]
      == ["0c0000", "0b0000", "0f0000", "0d0000"])
check("off is NOMODE: the all-zero value the oven itself publishes while off",
      smarthq.cook_value(None) == "00000000000000000000000000")
check("every value is the thirteen bytes the oven publishes",
      {len(smarthq.cook_value(m, 350 if m in smarthq.COOK_WITH_SET_POINT else None))
       for m in smarthq.COOK_MODE} == {26})
for label, call in (("a mode GE has but this driver does not send is refused",
                     lambda: smarthq.cook_value("roast", 350)),
                    ("bake with no set point is refused", lambda: smarthq.cook_value("bake")),
                    ("broil with a set point is refused, not ignored",
                     lambda: smarthq.cook_value("broil high", 500))):
    try:
        call()
        check(label, False)
    except smarthq.OutOfRange:
        check(label, True)

print("\nset_cook")
w = Stand()
with ownership.reach_of_call(REACH):
    status, payload = smarthq.set_cook(w, MAC, "bake", 350)
post = w.posts()
check("set_cook reads the listing and the ERDs, then POSTs ERD 0x5100",
      [(s["method"], s["path"]) for s in w.sent]
      == [("GET", "/v1/appliance"), ("GET", f"/v1/appliance/{MAC}/erd"),
          ("POST", f"/v1/appliance/{MAC}/erd/0x5100")], w.sent)
check("the body is gehomesdk's appliance#erdListEntry, the listing's userId in it",
      post and post[0]["json"] == {"kind": "appliance#erdListEntry", "userId": USER_ID,
                                   "applianceId": MAC, "erd": "0x5100",
                                   "value": "01015e" + "0000" * 5, "ackTimeout": 10, "delay": 0},
      post)
check("the write goes at the write class", post and post[0]["cls"] == "write", post)
check("the answer is the status and what was written", status == 200
      and payload["erd"] == "0x5100", payload)
check("the oven reads on after it", smarthq.read(w, MAC)["on"] is True)

w = Stand(remote="00")
try:
    with ownership.reach_of_call(REACH):
        smarthq.set_cook(w, MAC, "bake", 350)
    check("remote control disabled refuses the cook by name, before the write", False)
except smarthq.RemoteDisabled as e:
    check("remote control disabled refuses the cook by name, before the write",
          "0x510A" in str(e) and not w.posts(), str(e))
w = Stand(span="01F400AA")
try:
    with ownership.reach_of_call(REACH):
        smarthq.set_cook(w, MAC, "bake", 525)
    check("a set point outside the oven's own 0x5008 range is refused, not clamped", False)
except smarthq.OutOfRange as e:
    check("a set point outside the oven's own 0x5008 range is refused, not clamped",
          "170..500" in str(e) and not w.posts(), str(e))

print("\noven_off and set_light")
w = Stand()
with ownership.reach_of_call(REACH):
    smarthq.set_cook(w, MAC, "convection bake", 375)
    smarthq.oven_off(w, MAC)
check("oven_off POSTs NOMODE to 0x5100 and reads no ERDs first",
      w.posts()[-1]["json"]["value"] == "00" + "0000" * 6
      and [s["method"] for s in w.sent[-2:]] == ["GET", "POST"], w.sent[-2:])
check("the oven reads off after it", smarthq.read(w, MAC)["on"] is False)
w = Stand()
with ownership.reach_of_call(REACH):
    smarthq.set_light(w, MAC, True)
check("set_light on POSTs 01 to 0x5111", w.posts()[-1]["path"].endswith("/erd/0x5111")
      and w.posts()[-1]["json"]["value"] == "01", w.posts())
check("the light reads on after it", smarthq.read(w, MAC)["oven_light"] is True)
with ownership.reach_of_call(REACH):
    smarthq.set_light(w, MAC, False)
check("set_light off POSTs 00 and reads off", w.posts()[-1]["json"]["value"] == "00"
      and smarthq.read(w, MAC)["oven_light"] is False)

print("\nrefusals on the wire")
w = Stand(post_status=401)
try:
    with ownership.reach_of_call(REACH):
        smarthq.set_light(w, MAC, True)
    check("a refused bearer on the write is the session lost", False)
except wire.SessionLost:
    check("a refused bearer on the write is the session lost", True)
w = Stand(post_status=400)
try:
    with ownership.reach_of_call(REACH):
        smarthq.set_light(w, MAC, True)
    check("a 4xx on the write is a WireError naming the ERD", False)
except smarthq.WireError as e:
    check("a 4xx on the write is a WireError naming the ERD", "0x5111" in str(e), str(e))

print("\nthe door's dispatch")
VALUES = {"smarthq": ("user", "password"), "gateway_id": MAC}
w = Stand()
with ownership.reach_of_call(REACH):
    status, payload = act._smarthq("set_cook", None, dict(VALUES, session=w, mode="warm"))
check("act's set_cook reaches the driver with its params", status == 200
      and payload["value"].startswith("0f0000"), payload)
with ownership.reach_of_call(REACH):
    act._smarthq("set_light", None, dict(VALUES, session=w, on=True))
    act._smarthq("oven_off", None, dict(VALUES, session=w))
check("act's set_light and oven_off reach the driver",
      [p["json"]["erd"] for p in w.posts()] == ["0x5100", "0x5111", "0x5100"], w.posts())
for label, stand, params, reason in (
        ("remote disabled is refused precondition-unmet", Stand(remote="00"),
         {"mode": "bake", "temperature_f": 350}, "precondition-unmet"),
        ("a set point the oven cannot hold is refused out-of-range", Stand(span="01F400AA"),
         {"mode": "bake", "temperature_f": 525}, "out-of-range")):
    try:
        with ownership.reach_of_call(REACH):
            act._smarthq("set_cook", None, dict(VALUES, session=stand, **params))
        check(label, False)
    except register.Refused as e:
        check(label, e.reason == reason and not stand.posts(), e.reason)
try:
    act._smarthq("self_clean", None, dict(VALUES))
    check("a verb the driver has no call for is refused before any sign-in", False)
except register.Refused as e:
    check("a verb the driver has no call for is refused before any sign-in",
          e.reason == "driver-cannot", e.reason)

print("\nthe gate")
own([])
for name, call in (("set_cook", lambda w: smarthq.set_cook(w, MAC, "bake", 350)),
                   ("oven_off", lambda w: smarthq.oven_off(w, MAC)),
                   ("set_light", lambda w: smarthq.set_light(w, MAC, True))):
    w = Stand()
    try:
        with ownership.reach_of_call(REACH):
            call(w)
        check(f"{name}, in a process owning no reach, refuses before the wire", False)
    except ownership.NotOwner:
        check(f"{name}, in a process owning no reach, refuses before the wire", not w.sent, w.sent)
own([REACH])

print("\nthe register's rows")
sys.path.insert(0, "tests-fixtures")
import shipped  # noqa: E402
import register_publish  # noqa: E402
rows = (register_publish.declared_corrections() + shipped.shipped_rows())
oven = next(x for x in rows if x["table"] == "haDeviceType" and x.get("door") == "row"
            and x["match"].get("type") == "oven")["columns"]
actions = {a["verb"]: a for a in oven["actions"]}
driver = next(x for x in rows if x["table"] == "haDriver" and x["match"].get("driver") == "smarthq")
calls = {c["verb"] for c in json.loads(driver["columns"]["calls"])}
check("the oven declares set_cook, oven_off and set_light", set(actions) == {"set_cook", "oven_off", "set_light"},
      sorted(actions))
check("the driver row calls every one, and read", calls == set(actions) | {"read"}, sorted(calls))
check("every verify field is one the driver carries",
      all(a["verify"]["field"] in driver["columns"]["carries"]["oven"] for a in actions.values()))
check("the cook modes the type offers are the ones the driver sends",
      set(actions["set_cook"]["params"][0]["range"].split("|")) == set(smarthq.COOK_MODE))
for label, params in (("a mode outside the type's list is refused at the door", {"mode": "roast"}),
                      ("a set point outside 170..550 is refused at the door, not clamped",
                       {"mode": "bake", "temperature_f": 600})):
    try:
        register.check_params(actions["set_cook"], params)
        check(label, False)
    except register.Refused as e:
        check(label, e.reason == "out-of-range", e.reason)

entry.reset()
for k in ("RAKHWALA_ENVIRONMENT", "RAKHWALA_OWNS_REACHES", "RAKHWALA_REACH_DIRECTORY"):
    os.environ.pop(k, None)
ownership.reset()
print(f"\n{'FAILED: ' + str(len(FAILURES)) if FAILURES else 'all passed'}")
sys.exit(1 if FAILURES else 0)
