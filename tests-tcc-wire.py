#!/usr/bin/env python3
"""TCC on its wire.

The client and its wire run for real against a fake portal that sits behind the HTTP wire's
preparer, and the floor runs on a stub clock with its stamp in a directory of the suite's own.
The owner is the account's one client: `presence` reads the thermostats at its door.

    python3 tests-tcc-wire.py
"""
import contextlib
import http.cookiejar
import http.server
import importlib.util
import io
import json
import os
import pathlib
import sys
import tempfile
import threading
import time as _real_time
import urllib.parse

REPO = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(REPO / "api"))

import tcc             # noqa: E402
import wire            # noqa: E402
import wire_http       # noqa: E402
import wire_https_tcc  # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print(f"{'ok  ' if ok else 'FAIL'}  {label}" + (f"\n          {detail}" if detail and not ok
                                                    else ""))
    if not ok:
        FAILED.append(label)


class Clock:
    now = 1_800_000_000.0

    def time(self):
        return self.now

    def strftime(self, *a):
        return _real_time.strftime(*a)

    def gmtime(self, *a):
        return _real_time.gmtime(*a)


CLOCK = Clock()
wire_https_tcc.time = CLOCK
STAMPS = tempfile.mkdtemp(prefix="tcc-floor-")
wire_https_tcc.stamp_path = lambda user: os.path.join(STAMPS, f"{user}.stamp")


class Portal:
    """The portal as the code sees it: a landing per request."""

    def __init__(self):
        self.signed_in = set()       # id(jar) of signed-in sessions
        self.sent = []               # (method, path)
        self.logins = 0
        self.read_landing = None     # None: JSON data; else the path a read lands on
        self.write_landing = None
        self.login_landing = "/portal/Dashboard"
        self.expire_after_login = False

    def answer(self, w, method, url):
        path = urllib.parse.urlparse(url).path
        self.sent.append((method, path))
        if method == "POST" and path == "/portal":
            self.logins += 1
            if "TooManyAttempts" in self.login_landing:
                return _land(self.login_landing)
            _cookie(w.jar)
            if not self.expire_after_login:
                self.signed_in.add(id(w.jar))
            return _land(self.login_landing)
        if id(w.jar) not in self.signed_in:
            return _land("/portal/?ReturnUrl=" + urllib.parse.quote(path))
        if path.startswith("/portal/Device/CheckDataSession"):
            if self.read_landing:
                return _land(self.read_landing)
            return _json({"latestData": {"uiData": UI}, "deviceLive": True,
                          "communicationLost": False})
        if path.startswith("/portal/Device/SubmitControlScreenChanges"):
            if self.write_landing:
                return _land(self.write_landing)
            return _json({"success": 1})
        if path.startswith("/portal/Location/GetLocationListData"):
            return _json([{"LocationID": 1, "Devices": [{"DeviceID": 2000001, "Name": "FIRST"}]}])
        return _land("/portal/Error/NotFound")


UI = {"SystemSwitchPosition": 3, "StatusCool": 0, "StatusHeat": 0, "CoolSetpoint": 74,
      "HeatSetpoint": 68, "DispTemperature": 73, "HeatLowerSetptLimit": 40,
      "HeatUpperSetptLimit": 90, "CoolLowerSetptLimit": 50, "CoolUpperSetptLimit": 99}
PORTAL = {"p": None}


def _land(path):
    return ("text/html", b"<html>page</html>", "https://mytotalconnectcomfort.com" + path)


def _json(obj):
    return ("application/json", json.dumps(obj).encode(),
            "https://mytotalconnectcomfort.com/portal/x")


def _cookie(jar):
    jar.set_cookie(http.cookiejar.Cookie(
        0, wire_https_tcc.AUTH_COOKIE, "x", None, False, "mytotalconnectcomfort.com", True,
        False, "/", True, True, None, False, None, None, {}))


def fake_send(self, method, url, hdrs, body, timeout, redirects):
    # AS THE REAL PORTAL ANSWERS: an unsigned XHR to a data path is answered 401 text/html, a
    # Location to /portal/Home/Index, at the request's own URL.
    path = urllib.parse.urlparse(url).path
    if path.startswith(("/portal/Device", "/portal/Location")) \
            and id(self.jar) not in PORTAL["p"].signed_in:
        PORTAL["p"].sent.append((method, path))
        return wire.Answer(401, {"content-type": "text/html",
                                 "location": "/portal/Home/Index?ReturnUrl=" + path},
                           b"<title>401 - Unauthorized</title>", url)
    ctype, raw, final = PORTAL["p"].answer(self, method, url)
    return wire.Answer(200, {"content-type": ctype}, raw, final)


wire_http.HttpWire._send_urllib = fake_send


def client():
    w = wire_https_tcc.new()
    return tcc.TCC("suite-user", "suite-pass", w), w   # pragma: allowlist secret


def fresh():
    PORTAL["p"] = Portal()
    for f in os.listdir(STAMPS):
        os.unlink(os.path.join(STAMPS, f))
    wire_https_tcc.LANDINGS.clear()
    CLOCK.now += 10 * wire_https_tcc.SIGN_IN_FLOOR_SECONDS


def attempt(fn):
    try:
        return fn()
    except wire.WireFailure as e:
        return e


print("the re-login arm")
fresh()
c, w = client()
got = c.raw("2000001")
p = PORTAL["p"]
check("a read landing on the sign-in page signs in once, counted at the login POST, then reads",
      "latestData" in got and p.logins == 1 and w.logins == 1
      and p.sent == [("GET", "/portal/Device/CheckDataSession/2000001"), ("POST", "/portal"),
                     ("GET", "/portal/Device/CheckDataSession/2000001")], str(p.sent))
check("  ...the read's landing is the one kept, never the login's",
      (wire_https_tcc.last_landing() or {}).get("kind") == "sign-in page",
      str(wire_https_tcc.last_landing()))

fresh()
c, w = client()
PORTAL["p"].signed_in.add(id(w.jar))
PORTAL["p"].read_landing = "/portal/Error/Unexpected"
e = attempt(lambda: c.raw("2000001"))
check("a redirect to an error page is unanswered and sends no login",
      isinstance(e, wire.Unanswered) and e.cost == "unanswered" and PORTAL["p"].logins == 0,
      repr(e))
check("  ...and an unanswered read is sent once", len(PORTAL["p"].sent) == 1, str(PORTAL["p"].sent))
PORTAL["p"].read_landing = "/portal/Somewhere/Else"
e = attempt(lambda: c.raw("2000001"))
check("a non-JSON answer on any other path is unanswered, no login",
      isinstance(e, wire.Unanswered) and PORTAL["p"].logins == 0, repr(e))
check("  ...and a landing on an unknown path is named",
      wire_https_tcc.last_landing()["kind"] == "UNKNOWN PATH", str(wire_https_tcc.last_landing()))
PORTAL["p"].read_landing = None
c.raw("2000001")
check("a non-JSON landing followed by a JSON answer to the same request stays on --check",
      wire_https_tcc.last_landing()["path"] == "/portal/Somewhere/Else")

fresh()
c, w = client()
PORTAL["p"].login_landing = "/portal/Error/TooManyAttempts"
e = attempt(lambda: c.raw("2000001"))
check("a TooManyAttempts landing is locked out", isinstance(e, wire.LockedOut), repr(e))

fresh()
c, w = client()
PORTAL["p"].expire_after_login = True
e = attempt(lambda: c.raw("2000001"))
reads = [s for s in PORTAL["p"].sent if s[1].startswith("/portal/Device/CheckDataSession")]
check("a read meeting the sign-in redirect again after the login is the session lost",
      isinstance(e, wire.SessionLost), repr(e))
check("  ...sent twice, never a third time", len(reads) == 2, str(PORTAL["p"].sent))

print("\nthe sign-in floor")
fresh()
c, w = client()
c.raw("2000001")
PORTAL["p"].signed_in.clear()
CLOCK.now += 60
e = attempt(lambda: c.raw("2000001"))
check("inside the floor a second sign-in is `sign-in-floor`, never the session lost",
      isinstance(e, wire_https_tcc.SignInFloor) and e.cost == "sign-in-floor"
      and PORTAL["p"].logins == 1, repr(e))
c2, w2 = client()
e = attempt(lambda: c2.raw("2000001"))
check("  ...and a new client inside the floor does not sign in",
      isinstance(e, wire_https_tcc.SignInFloor) and PORTAL["p"].logins == 1, repr(e))
CLOCK.now += wire_https_tcc.SIGN_IN_FLOOR_SECONDS
got = c2.raw("2000001")
check("once the floor ends the read signs in and answers", "latestData" in got
      and PORTAL["p"].logins == 2)
check("an answer landing on /portal/ with a query is the sign-in page",
      wire_https_tcc.is_sign_in_page("https://x/portal/?ReturnUrl=%2Fportal%2FDevice")
      and not wire_https_tcc.is_sign_in_page("https://x/portal/Error/TooManyAttempts"))

print("\nwrites")
fresh()
c, w = client()
PORTAL["p"].signed_in.add(id(w.jar))
PORTAL["p"].write_landing = "/portal/Error/Write"
os.environ["RAKHWALA_ENVIRONMENT"] = "production"
import entry      # noqa: E402
import ownership  # noqa: E402
os.environ.update(RAKHWALA_OWNS_REACHES='["cloud:tcc"]', RAKHWALA_REACH_DIRECTORY="{}")
entry.pin(entry.API)
ownership.reset()
with ownership.reach_of_call("cloud:tcc"):
    e = attempt(lambda: c.set_and_hold("2000001", "cool", 72))
writes = [s for s in PORTAL["p"].sent if "Submit" in s[1]]
check("a write landing non-JSON is unanswered and sent once", isinstance(e, wire.Unanswered)
      and len(writes) == 1, repr(e))
check("  ...its landing kept the same way", wire_https_tcc.last_landing()["path"]
      == "/portal/Error/Write")
c, w = client()
check("the wire prints nothing on a journal of its own and holds no cross-process sign-in lock",
      not hasattr(w, "journal")
      and not hasattr(wire_https_tcc, "lock_path"))
entry.reset()

print("\nthe owner's cycle")
fresh()
c, w = client()
for _ in range(3):
    tcc.fields(c, "2000001")
listings = [s for s in PORTAL["p"].sent if "GetLocationListData" in s[1]]
reads = [s for s in PORTAL["p"].sent if "CheckDataSession" in s[1]]
check("the cycle is one `raw` per thermostat and no listing", listings == [] and len(reads) == 4,
      str(PORTAL["p"].sent))

print("\nstatus:", "ok" if not FAILED else "FAILED")
sys.exit(1 if FAILED else 0)
