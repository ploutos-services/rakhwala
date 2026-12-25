#!/usr/bin/env python3
"""THE COFFEE MACHINE'S PROGRAMME START, GRADED ON A STAND-IN CLOUD: start_program reads the
programmes the appliance lists, refuses an id it does not list by naming the ones it does, and PUTs
{"programId"} to /v1/devices/<id>/programs. It brews at once, so its first real act is the owner's.

The wire is a stand-in that answers by method and path; nothing reaches a network, and no token
is minted or refreshed.

    python3 tests-miele-commands.py
"""
import json
import os
import sys

sys.path.insert(0, "api")

import act        # noqa: E402
import entry      # noqa: E402
import miele      # noqa: E402
import ownership  # noqa: E402
import register   # noqa: E402
import wire       # noqa: E402

FAILURES = []
TOKEN = "MieleSuiteAccessToken000"  # pragma: allowlist secret
DEV = "000123456789"
REACH = "cloud:miele"
LISTED = [{"programId": 24000, "program": "Espresso", "parameters": {}},
          {"programId": 24002, "program": "Coffee", "parameters": {}}]


def check(label, ok, detail=""):
    print(f"{'ok  ' if ok else 'FAIL'}  {label}" + (f"  — {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(label)


class Cloud:
    def __init__(self, programs=LISTED, put_status=204):
        self.programs = programs
        self.put_status = put_status
        self.sent = []
        self.secrets = wire.Secrets()
        self.bearer = TOKEN

    def send(self, cls, method, url, *, json=None, bearer=None, **_):
        path = url.split("miele.com", 1)[1]
        self.sent.append({"cls": cls, "method": method, "path": path, "json": json})
        if method == "GET" and path == f"/v1/devices/{DEV}/programs":
            return wire.Answer(200, {}, _dumps(self.programs), url)
        if method == "PUT" and path == f"/v1/devices/{DEV}/programs":
            return wire.Answer(self.put_status, {}, b"", url)
        raise AssertionError(f"no answer recorded for {method} {path}")


def _dumps(v):
    return json.dumps(v).encode()


os.environ["RAKHWALA_ENVIRONMENT"] = "production"
os.environ["RAKHWALA_OWNS_REACHES"] = json.dumps([REACH])
os.environ["RAKHWALA_REACH_DIRECTORY"] = "{}"
ownership.reset()
entry.pin("api")


def values(w, program):
    return {"gateway_id": DEV, "program": program, "session": w, "miele": None}


print("start_program")
w = Cloud()
with ownership.reach_of_call(REACH):
    status, payload = act._miele("start_program", None, values(w, 24002))
check("reads the appliance's programmes at the read class, then PUTs {programId} at the write class",
      [(s["cls"], s["method"], s["path"], s["json"]) for s in w.sent]
      == [("read", "GET", f"/v1/devices/{DEV}/programs", None),
          ("write", "PUT", f"/v1/devices/{DEV}/programs", {"programId": 24002})], w.sent)
check("the empty 204 is accepted", act._accepted("miele", status, payload) == (True, None), (status, payload))
w = Cloud(put_status=500)
with ownership.reach_of_call(REACH):
    status, payload = act._miele("start_program", None, values(w, 24000))
check("a 5xx is accepted as for every miele write; the vendor forwards what it 5xxs",
      act._accepted("miele", status, payload)[0] is True, status)
w = Cloud()
try:
    with ownership.reach_of_call(REACH):
        act._miele("start_program", None, values(w, 24099))
    check("an id the appliance does not list is refused", False)
except register.Refused as e:
    check("an id the appliance does not list is refused out-of-range, naming the ones it lists",
          e.reason == "out-of-range" and "24000 (Espresso)" in str(e) and "24002 (Coffee)" in str(e)
          and not any(s["method"] == "PUT" for s in w.sent), str(e))
w = Cloud(programs=[])
try:
    with ownership.reach_of_call(REACH):
        act._miele("start_program", None, values(w, 24000))
    check("an appliance listing none refuses every start", False)
except register.Refused as e:
    check("an appliance listing none refuses every start, saying why",
          e.reason == "out-of-range" and "lists none" in str(e)
          and not any(s["method"] == "PUT" for s in w.sent), str(e))

print("\nthe gate")
os.environ["RAKHWALA_OWNS_REACHES"] = json.dumps(["cloud:eero"])
ownership.reset()
w = Cloud()
try:
    with ownership.reach_of_call(REACH):
        act._miele("start_program", None, values(w, 24000))
    check("start_program is gated: a process that does not own cloud:miele sends nothing", False)
except Exception as e:                                           # noqa: BLE001
    check("start_program is gated: a process that does not own cloud:miele sends nothing",
          not w.sent, f"{type(e).__name__}: {e}")
os.environ["RAKHWALA_OWNS_REACHES"] = json.dumps([REACH])
ownership.reset()

print("\nthe register's rows")
import register_publish  # noqa: E402
sys.path.insert(0, "tests-fixtures")
import shipped  # noqa: E402
decl = register_publish.declared_corrections() + shipped.shipped_rows()
t = next(c for c in decl if c["table"] == "haDeviceType"
         and (c.get("match") or {}).get("type") == "coffee-machine")
a = next((a for a in t["columns"]["actions"] if a["verb"] == "start_program"), {})
check("coffee-machine takes start_program(program), not reversible, so a caller confirms",
      [p["name"] for p in a.get("params", [])] == ["program"] and a.get("reversible") is False, a)
d = next(c for c in decl if c["table"] == "haDriver" and (c.get("match") or {}).get("driver") == "miele")
calls = {c["verb"]: c for c in json.loads(d["columns"]["calls"])}
check("the miele driver calls start_program as PUT /v1/devices/{gateway_id}/programs",
      (calls.get("start_program", {}).get("method"), calls.get("start_program", {}).get("path"))
      == ("PUT", "/v1/devices/{gateway_id}/programs"), sorted(calls))

print(f"\nstatus: {'ok' if not FAILURES else 'FAILED (' + str(len(FAILURES)) + ')'}")
sys.exit(1 if FAILURES else 0)
