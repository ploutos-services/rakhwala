#!/usr/bin/env python3
"""Every door names who may use it, and nobody else gets past it (api/who_may.py, door_server.py).

The table below is the API's doors and their policies. A door that opens, closes or appears is a change to this table, so
it shows in the diff.

    python3 tests-who-may.py
"""
import asyncio
import http.client
import http.server
import json
import os
import pathlib
import sys
import threading

ROOT = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "api"))
os.environ["RAKHWALA_ENVIRONMENT"] = "production"
os.environ["RAKHWALA_OWNS_REACHES"] = json.dumps(["lan:cottage:gree"])
os.environ["RAKHWALA_REACH_DIRECTORY"] = "{}"
os.environ["RAKHWALA_READS"] = "closed"

import act
import acts
import actuator
import doors_state
import fastapi
import fresh_reads
import held_readings
import httpx
import lookup
import main
import owner
import ownership
import register
import who_may

import door_server

FAILED = []


def check(what, ok, got=""):
    print(("ok    " if ok else "FAIL  ") + what + ("" if ok else f"   got {str(got)[:400]}"))
    if not ok:
        FAILED.append(what)


print("the API's doors")
OPEN = ["/actuator/health", "/health", "/v1/register/device_types", "/v1/register/schema"]
READS = ["/v1/attention", "/v1/devices", "/v1/estate", "/v1/estate/entry/{key:path}",
        "/v1/estate/gaps", "/v1/estate/kinds", "/v1/estate/{kind}", "/v1/grid", "/v1/register", "/v1/register/artefacts",
        "/v1/register/devices", "/v1/register/drivers", "/v1/register/endpoints",
        "/v1/register/houses", "/v1/register/knowledge", "/v1/register/networks", "/v1/register/partial",
        "/v1/register/services", "/v1/register/things", "/v1/state",
        "/v1/state/by-key/{key:path}", "/v1/state/{device_name}"]
TABLE = {("GET", p): "anyone" for p in OPEN} | {("GET", p): "reader" for p in READS} | {
    ("GET", "/actuator/info"): "watcher", ("GET", "/v1/register/credentials"): "credentials",
    ("GET", "/v1/recording"): "recording", ("GET", "/v1/act/{device_name}"): "fresh_read",
    ("GET", "/v1/act/by-key/{key:path}"): "fresh_read_or_front", ("POST", "/v1/act"): "act"}
now = {("/".join(m), p): f.__name__ for p, m, f in who_may.every_door(main.app)}
check("each door has the policy this table says", now == TABLE, set(now.items()) ^ set(TABLE.items()))


def refused(add):
    """Is an app with this one more route refused, and by what words?"""
    app = fastapi.FastAPI()
    app.get("/fine", dependencies=[fastapi.Depends(who_may.anyone)])(lambda: 1)
    add(app)
    try:
        who_may.every_door(app)
    except who_may.NoPolicy as e:
        return str(e)
    return ""


async def nothing(*_a):
    return None


print("\na door that does not say")
check("the four pages of FastAPI and a door with a policy are fine", refused(lambda app: None) == "")
check("a door with no policy is refused by name", "/new" in refused(lambda app: app.get("/new")(nothing)))
check("one with two is", "/two" in refused(lambda app: app.get("/two", dependencies=[
    fastapi.Depends(who_may.anyone), fastapi.Depends(who_may.watcher)])(nothing)))
check("a dependency that is no policy does not count", "/new" in refused(
    lambda app: app.get("/new", dependencies=[fastapi.Depends(nothing)])(nothing)))
check("one declared twice is, for the first answers", "twice" in refused(
    lambda app: [app.get("/two", dependencies=[fastapi.Depends(p)])(nothing) for p in (who_may.anyone, who_may.watcher)]))
check("a mounted app is refused", "Mount" in refused(lambda app: app.mount("/sub", fastapi.FastAPI())))
check("a plain route is", "/plain" in refused(lambda app: app.add_route("/plain", nothing)))
check("a websocket is", "/ws" in refused(lambda app: app.websocket("/ws")(nothing)))
check("a route that takes the name of a page is", "/docs" in refused(lambda app: app.add_route("/docs", nothing)))

print("\nwho gets past each")
reached = []
owner.RUNTIME["rt"] = object()
register.credentials = lambda: reached.append("credentials") or []
held_readings.recording = lambda: reached.append("recording") or {}
actuator.info = lambda: reached.append("info") or {}
lookup.find_device = lambda name: reached.append("find") or {"key": "k", "name": name}
lookup.find_key = lambda key: reached.append("find") or {"key": key}


async def fresh_state(device, floor=True):
    reached.append("fresh" if floor else "waived")
    return {}


async def act_entry(plan, wait=True, deadline=None):
    reached.append("act")
    return {"accepted": False}


fresh_reads.fresh_state, acts.act_entry = fresh_state, act_entry
acts.default_deadline = lambda plan: None
act.prepare = lambda *a, **k: {}
ACT = {"key": "k", "verb": "on"}
SELF, OWNER, OTHER_WORLD = "CN=rakhwala@production", f"CN={ownership.OWNING_AGENT or 'nobody'}@dev", "CN=rakhwala@dev"
CASES = [("GET", "/actuator/info", "CN=monitoring@production", "info"),
         ("GET", "/v1/register/credentials", SELF, "credentials"), ("GET", "/v1/recording", SELF, "recording"),
         ("GET", "/v1/act/lamp", SELF, "fresh"), ("GET", "/v1/act/by-key/k", SELF, "fresh"),
         ("GET", "/v1/act/by-key/k?floor=waived", SELF, "waived"), ("POST", "/v1/act", SELF, "act")]
if ownership.OWNING_AGENT:
    CASES += [("GET", "/v1/recording", OWNER, "recording"), ("GET", "/v1/act/by-key/k", OWNER, "fresh")]


async def ask(method, path, identity, client=("entry", 0)):
    reached.clear()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app, client=client), base_url="http://suite") as c:
        r = await c.request(method, path, headers={"X-Client-Identity": identity} if identity else {},
                            json=ACT if method == "POST" else None)
    return r.status_code, list(reached), r.text


async def doors():
    code, _got, text = await ask("GET", "/v1/register/schema", "", ("127.0.0.1", 5))
    check("anyone at all at GET /v1/register/schema is let in", code == 200, (code, text))
    for method, path, who, what in CASES:
        code, got, text = await ask(method, path, who)
        check(f"{who} at {method} {path} is let in", code == 200 and got[-1:] == [what], (code, got, text))
        for label, identity, client in (("nobody", "", ("entry", 0)), ("another world", OTHER_WORLD, ("entry", 0)),
                                        ("another application", "CN=stranger@production", ("entry", 0)),
                                        ("the same name typed at the anonymous listener", who, ("127.0.0.1", 5))):
            code, got, text = await ask(method, path, identity, client)
            check(f"  ...{label} is not let in at {method} {path}, and reaches nothing", code in (401, 403, 409) and got == [], (code, got, text))
    code, got, text = await ask("GET", "/v1/act/by-key/k?floor=low", SELF)
    check("a wrong floor is `bad-parameter`", code == 409 and "bad-parameter" in text and got == [], text)
    code, got, text = await ask("GET", "/v1/act/lamp?fresh=false", "")
    check("fresh=false is `bad-parameter` before the identity is asked", "bad-parameter" in text and got == [], text)
    os.environ["RAKHWALA_OWNS_REACHES"] = "[]"
    ownership.reset()
    doors_state._forward_fresh = lambda key: ask_front(key)
    code, got, text = await ask("GET", "/v1/act/by-key/k", "")
    check("an instance that owns nothing forwards for every caller", code == 200 and got == ["front"], (code, got, text))
    for method, path in (("GET", "/v1/act/lamp"), ("POST", "/v1/act")):
        code, got, text = await ask(method, path, "")
        check(f"  ...and answers `not-owner` first at {method} {path}", "not-owner" in text and got == [], text)


async def ask_front(_key):
    reached.append("front")
    return {}


asyncio.run(doors())

print("\nthe small doors")
Door = door_server.Door


def declared(**members):
    try:
        type("Suite", (door_server.Handler,), members)
    except TypeError as e:
        return str(e)
    return ""


class Mixin:
    def do_PUT(self):
        return None


check("a row with no policy is refused", "no door" in declared(doors=(Door("GET", door_server.any_path, None, nothing),)))
check("a method the base does not serve is", "no door" in declared(doors=(Door("PUT", door_server.any_path, door_server.anyone, nothing),)))
check("a class with a do_POST of its own is", "do_POST" in declared(do_POST=nothing))
for own in door_server.OWN:
    check(f"and one with a {own} of its own", own in declared(**{own: nothing}))
try:
    type("Suite", (Mixin, door_server.Handler), {})
    went = "declared"
except TypeError as e:
    went = str(e)
check("and one that inherits another", "do_PUT" in went, went)

seen = []


class Small(door_server.Handler):
    def log_message(self, *_a):
        return None

    def refused(self, no, size):
        seen.append((no.code, size, no.announce))
        super().refused(no, size)

    def _known(self, body):
        return None if body == b"secret" else door_server.Refused(403, "no", announce=True)

    def _take(self, body):
        seen.append(body)
        self.send_response(204)
        self.end_headers()

    doors = (Door("POST", lambda path: path == "/signed", _known, _take, body=8),
             Door("POST", door_server.any_path, door_server.anyone, _take))


srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Small)
threading.Thread(target=srv.serve_forever, daemon=True).start()


def post(path, body=b"", method="POST", length=None):
    seen.clear()
    c = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=5)
    c.putrequest(method, path)
    if length != "none":
        c.putheader("Content-Length", length if length is not None else str(len(body)))
    c.endheaders()
    if length is None:
        c.send(body)
    code = c.getresponse().status
    c.close()
    return code, list(seen)


check("the policy sees the body, and the handler gets it", post("/signed", b"secret") == (204, [b"secret"]), seen)
check("a refusal reaches no handler", post("/signed", b"wrong") == (403, [(403, 5, True)]), seen)
check("a body over the size is 413 and not read", post("/signed", length="9") == (413, [(413, 9, False)]), seen)
check("a length that is no number is", post("/signed", length="x")[0] == 413, seen)
check("no length is an empty body", post("/signed", length="none") == (403, [(403, 0, True)]), seen)
check("a row that states no size never looks at one", post("/else", length="999999999") == (204, [b""]), seen)
check("no row is 405", post("/else", method="GET", length="none") == (405, []), seen)
check("another method stays 501", post("/else", method="PUT", length="none")[0] == 501)
srv.shutdown()

print(f"\n{len(FAILED)} failed" if FAILED else "\nall checks pass")
sys.exit(1 if FAILED else 0)
