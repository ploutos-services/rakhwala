#!/usr/bin/env python3
"""The Tesla and Pentair reads serve the identity fields their drivers carry.

`ev-charger.model` and `.serial`, and `pool-controller.model` and `.firmware`, are declared
nullable: false, so each read has to ask for them.

  * Tesla: a read serves /version's part number and serial, asked once per held wire and address
  * Pentair: a read serves the adapter's version text as model and firmware, asked once per held
    connection, as the identity verb does
  * an identity ask that does not answer leaves the fields null for that read and is asked again
  * a lost session is not swallowed: it reaches the owner
"""
import json
import pathlib
import sys

REPO = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(REPO / "api"))

import pentair  # noqa: E402
import tesla    # noqa: E402
import wire     # noqa: E402

failures = []


def check(label, ok, detail=""):
    print(("ok    " if ok else "FAIL  ") + label + ("" if ok else f"\n          {detail}"))
    if not ok:
        failures.append(label)


print("tesla")
ANSWERS = {"/api/1/vitals": {"vehicle_connected": False, "contactor_closed": False,
                             "evse_state": 1, "current_alerts": []},
           "/api/1/lifetime": {"energy_wh": 100},
           "/api/1/version": {"part_number": "1529455-02-D", "serial_number": "PGT1234",
                              "firmware_version": "24.1.2"}}


class HttpWire:
    def __init__(self, version_answers=True):
        self.sent, self.version_answers = [], version_answers

    def send(self, cls, method, url):
        path = url.split("//", 1)[1].split("/", 1)[1]
        path = "/" + path
        self.sent.append(path)
        if path == "/api/1/version" and not self.version_answers:
            raise wire.Unanswered("timed out")
        return wire.Answer(200, {}, json.dumps(ANSWERS[path]).encode(), url)


w = HttpWire()
got = tesla.read(w, "10.0.0.7")
check("a read serves /version's model and serial",
      got.get("model") == "1529455-02-D" and got.get("serial") == "PGT1234", str(got))
check("  ...beside /vitals' fields", got.get("charging") is False and got.get("alerts") == [],
      str(got))
tesla.read(w, "10.0.0.7")
check("/version is asked once per held wire and address",
      w.sent.count("/api/1/version") == 1 and w.sent.count("/api/1/vitals") == 2, str(w.sent))
w = HttpWire(version_answers=False)
got = tesla.read(w, "10.0.0.8")
check("a /version that does not answer leaves both null and the read stands",
      got.get("model") is None and got.get("serial") is None and got.get("charging") is False,
      str(got))
w.version_answers = True
check("  ...and the next read asks again", tesla.read(w, "10.0.0.8").get("serial") == "PGT1234")

print("\npentair")
pentair._circuits = lambda buf: {}
pentair._status = lambda buf: {"circuits": [], "bodies": {}, "air_temperature_f": 70,
                               "salt_ppm": None, "ph": None, "orp": None,
                               "freeze_protection": False, "alarm": None}
pentair._pump = lambda buf: None
VERSION_CALLS = []
VERSION = {"mode": "answer"}


def fake_version(s):
    VERSION_CALLS.append(s)
    if VERSION["mode"] == "unanswered":
        raise wire.Unanswered("no version reply")
    if VERSION["mode"] == "lost":
        raise wire.SessionLost("message 8120 failed")
    return {"firmware": "POOL: 5.2 Build 738.0 Rel", "adapter_mac": "00-00"}


pentair.version_on = fake_version


class Conn:
    Refused = type("Refused", (Exception,), {})

    def ask(self, code, payload, expect):
        return b""


s = Conn()
got = pentair.read_on(s)
check("a read serves the adapter's version text as model and firmware",
      got.get("model") == got.get("firmware") == "POOL: 5.2 Build 738.0 Rel", str(got))
pentair.read_on(s)
check("the version is asked once per held connection", len(VERSION_CALLS) == 1,
      str(len(VERSION_CALLS)))
VERSION["mode"] = "unanswered"
got = pentair.read_on(Conn())
check("a version the controller does not answer leaves both null and the read stands",
      got.get("model") is None and got.get("air_temperature_f") == 70, str(got))
VERSION["mode"] = "lost"
lost = None
try:
    pentair.read_on(Conn())
except wire.SessionLost as e:
    lost = e
check("a lost session reaches the owner rather than becoming a null", lost is not None)

print("\nstatus:", "FAILED" if failures else "PASSED")
sys.exit(1 if failures else 0)
