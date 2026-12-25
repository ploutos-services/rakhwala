#!/usr/bin/env python3
"""The recording at the wire: substitution, keys and replay, at the seam itself. Nothing leaves
the box: every wire is run against a stand-in at its preparer or its socket, or against a loopback
server.

    python3 tests-recording-wire.py
"""
import asyncio
import base64
import http.server
import json
import pathlib
import socket
import sys
import threading
import types
import urllib.parse

REPO = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(REPO / "api"))

import gree                # noqa: E402
import lutron              # noqa: E402
import smartthings         # noqa: E402
import tuya                # noqa: E402
import wire                # noqa: E402
import wire_http           # noqa: E402
import wire_https_miele    # noqa: E402
import wire_https_smartthings  # noqa: E402
import wire_https_tcc      # noqa: E402
import wire_tcp_tuya       # noqa: E402
import wire_telnet_lutron  # noqa: E402
import wire_udp_gree       # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print(f"{'ok  ' if ok else 'FAIL'}  {label}" + (f"\n          {detail}" if detail and not ok
                                                    else ""))
    if not ok:
        FAILED.append(label)


def answering(fn):
    """A preparer stand-in: fn(method, url, hdrs, body) -> (status, headers, body bytes)."""
    def send(self, method, url, hdrs, body, timeout, redirects):
        status, headers, raw = fn(method, url, hdrs, body)
        return wire.Answer(status, headers, raw, url)
    return send


def served(rec):
    return rec.served()


# ── substitution ─────────────────────────────────────────────────────────────────────────────
print("substitution")
KEY = "Zq9suiteBridgeKeyThatIsLong0001"   # pragma: allowlist secret
rec = wire.Recorder()
w = wire_http.new(rec)
wire_http.HttpWire._send_urllib = answering(lambda m, u, h, b: (
    200, {"set-cookie": "session=s3cr3tcookievalue; Path=/"},
    json.dumps({"1": {"name": "lamp", "echo": u}}).encode()))
w.secrets.add(KEY, "{key}")
w.send("members", "GET", f"http://bridge.suite/api/{KEY}/lights")
got = served(rec)
blob = json.dumps(got)
check("a key in a path is served with its placeholder, in the request key and in the answer alike",
      KEY not in blob and "/api/{key}/lights" in blob, blob[:300])
check("a cookie is kept as its shape", "session={cookie}" in blob and "s3cr3tcookie" not in blob,
      blob[:300])

rec = wire.Recorder()
w = wire_https_miele.new(rec)
REFRESH, MINTED = "suite-refresh-token-0123456789", "suite-minted-access-0123456789"
wire_http.HttpWire._send_urllib = answering(lambda m, u, h, b: (
    200, {}, json.dumps({"access_token": MINTED, "refresh_token": REFRESH + "-next",
                         "expires_in": 3600}).encode()))
import miele  # noqa: E402
miele._refresh(w, "cid", "suite-client-secret-0123", REFRESH)
blob = json.dumps(served(rec))
check("a minted token in a body, and the rotated refresh token, are served with their "
      "placeholders — substituted when served, though the driver learned them after the answer",
      MINTED not in blob and REFRESH not in blob and "{access_token}" in blob, blob[:300])

w = wire_https_smartthings.new(wire.Recorder())
wire_http.HttpWire._send_urllib = answering(lambda m, u, h, b: (
    200, {}, json.dumps({"access_token": "x" * 30, "refresh_token": "y" * 30}).encode()))
SECRET = "suite-client-secret-9876543210"  # pragma: allowlist secret
smartthings._refresh(w, "suite-rt-0123456789", "cid-1", SECRET)
prep = w.prepared
want = "Basic " + base64.b64encode(b"cid-1:{client_secret}").decode()
check("a `Basic` header the wire prepared carries the placeholder in its encoding",
      prep["headers"]["Authorization"] == want, prep["headers"]["Authorization"])
check("  ...never the encoded live value",
      base64.b64encode(f"cid-1:{SECRET}".encode()).decode() not in json.dumps(prep))
check("a form body the wire prepared carries the placeholder in its encoding",
      "refresh_token=%7Brefresh_token%7D" in prep["body"] and "suite-rt" not in prep["body"],
      prep["body"])

# ── keys ─────────────────────────────────────────────────────────────────────────────────────
print("\nkeys")
rec = wire.Recorder()
w = wire_https_tcc.new(rec)
wire_http.HttpWire._send_urllib = answering(lambda m, u, h, b: (
    200, {"content-type": "application/json"}, b'{"latestData": {}}'))
for counter in (1700000000001, 1700000000002):
    w.exchange("read", "GET", f"{wire_https_tcc.BASE}/portal/Device/CheckDataSession/7?_={counter}")
keys = list(served(rec))
check("a TCC read with a fresh counter matches its recorded key", len(keys) == 1
      and "_={volatile}" in keys[0], str(keys))

TUYA_KEY = b"0123456789abcdef"
rec = wire.Recorder()
tw = wire_tcp_tuya.new(rec)


class TuyaSock:
    def __init__(self, *a, **k):
        self.reply = None

    def sendall(self, raw):
        cmd = int.from_bytes(raw[8:12], "big")
        body = b"" if cmd == wire_tcp_tuya.CONTROL else wire_tcp_tuya.encrypt(
            TUYA_KEY, json.dumps({"dps": {"1": True}}).encode())
        self.reply = wire_tcp_tuya.frame(cmd, b"\x00\x00\x00\x00" + body)

    def settimeout(self, t):
        pass

    def recv(self, n):
        return self.reply

    def close(self):
        pass


real_tuya_socket = wire_tcp_tuya.socket
wire_tcp_tuya.socket = types.SimpleNamespace(create_connection=TuyaSock, timeout=TimeoutError)
import entry      # noqa: E402
import ownership  # noqa: E402
import os         # noqa: E402
os.environ["RAKHWALA_ENVIRONMENT"] = "production"
os.environ["RAKHWALA_OWNS_REACHES"] = '["lan:cottage:tuya"]'
os.environ["RAKHWALA_REACH_DIRECTORY"] = "{}"
entry.pin("api")
ownership.reset()
for _ in range(3):
    tuya.status(tw, "fire.suite", TUYA_KEY, "gw-1")
n_read = len(served(rec))
import time  # noqa: E402
real_time = tuya.time
for t in (1800000001, 1800000002):
    tuya.time = types.SimpleNamespace(time=lambda t=t: t)
    with ownership.reach_of_call("lan:cottage:tuya"):
        tuya.set_dp(tw, "fire.suite", TUYA_KEY, "gw-1", 1, True)
tuya.time = real_time
check("a Tuya read's key is stable", n_read == 1, str(list(served(rec))))
check("  ...and a Tuya act with a fresh clock adds no key", len(served(rec)) == 2,
      str(list(served(rec))))
check("  ...its keys are plaintext sends, the clock a placeholder",
      all("{volatile}" in k or "gwId" in k for k in served(rec)), str(list(served(rec))))
wire_tcp_tuya.socket = real_tuya_socket


# Lutron: a held connection's keys are its distinct sends.
class Proc(http.server.BaseHTTPRequestHandler):
    pass


class LutronSock:
    """A processor at the socket: the login prompts, the monitoring replies, levels."""

    def __init__(self, *a, **k):
        self.out = [b"login: "]
        self.buf = b""
        self.closed = False
        self.cond = threading.Condition()

    def settimeout(self, t):
        pass

    def sendall(self, raw):
        line = raw.decode().strip()
        with self.cond:
            if line == "lutron":
                self.out.append(b"password: ")
            elif line == "integration":
                self.out.append(b"GNET> ")
            elif line.startswith("?MONITORING,"):
                t = line.split(",")[1]
                self.out.append(f"~MONITORING,{t},1\r\nGNET> ".encode())
            elif line.startswith("?OUTPUT,"):
                oid = line.split(",")[1]
                # AN EVENT HANDED TO `recv` BETWEEN SEGMENTS, outside the recording: an
                # unsolicited change of another output, before the reply.
                self.out.append(b"~OUTPUT,99,1,10.00\r\n")
                self.out.append(f"~OUTPUT,{oid},1,42.00\r\nGNET> ".encode())
            self.cond.notify_all()

    def recv(self, n):
        with self.cond:
            while not self.out and not self.closed:
                self.cond.wait(0.05)
            return self.out.pop(0) if self.out else b""

    def shutdown(self, how):
        self.close()

    def close(self):
        with self.cond:
            self.closed = True
            self.cond.notify_all()


wire_telnet_lutron.socket = types.SimpleNamespace(create_connection=LutronSock,
                                                  timeout=socket.timeout, SHUT_RDWR=2)
rec = wire.Recorder()
lw = wire_telnet_lutron.new(rec)
held = lw.hold("proc.suite", "lutron", "integration")
events = []
held.on_event = lambda oid, lvl, at: events.append((oid, lvl))
levels = [lutron.read_held(held, 11) for _ in range(10)]
keys = list(served(rec))
check("the held Lutron connection's keys are its distinct sends — ten reads of one output are "
      "one key, beside the login's own unit", len(keys) == 2 and any('"login"' in k for k in keys),
      str(keys))
check("Lutron segments served as the reader thread's recv calls drain them, the login prompts "
      "included, and the real driver parses each reply from after its mark",
      levels == [42.0] * 10, str(levels))
check("  ...an event the stub hands `recv` between segments is stamped as an event, never taken "
      "for the reply", (99, 10.0) in events, str(events[:3]))
held.close()

# alarm.com: ten keep-alive GETs at the library's interval are one recording key.
import wire_adc  # noqa: E402


class KeepAlive(http.server.BaseHTTPRequestHandler):
    def do_GET(self):                                            # noqa: N802
        self.send_response(200)
        self.send_header("content-type", "text/plain")
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *a):
        pass


srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), KeepAlive)
threading.Thread(target=srv.serve_forever, daemon=True).start()


async def keepalives(rec):
    import aiohttp
    secrets = wire.Secrets()
    async with aiohttp.ClientSession(trace_configs=[wire_adc._trace(rec, secrets)]) as s:
        for ts in range(1792000000, 1792000010):
            async with s.get(f"http://127.0.0.1:{srv.server_port}/web/KeepAlive.aspx?"
                             f"timestamp={ts}",
                             headers={"ajaxrequestuniquekey": "afg-session-value-0123"}) as r:
                await r.read()


rec = wire.Recorder()
asyncio.run(keepalives(rec))
keys = list(served(rec))
check("at the library's keep-alive interval, ten keep-alive GETs are one recording key, the "
      "`timestamp` substituted", len(keys) == 1 and "timestamp={volatile}" in keys[0]
      and "afg-session-value" not in json.dumps(served(rec)), str(keys))
srv.shutdown()

# ── replay at the plaintext seam, and the ciphers apart ────────────────────────────────────────
print("\nreplay")


class PlainGree:
    """The suite's stand-in for GREE sits at the plaintext seam: no recording is enciphered."""

    def __init__(self, half):
        self.half = half
        self.sent = []

    def talk(self, cls, address, key, pack):
        self.sent.append(pack)
        return self.half[json.dumps(pack, sort_keys=True)]


status_pack = {"cols": gree.COLUMNS, "mac": "aabbccddeeff", "t": "status"}
half = {json.dumps(status_pack, sort_keys=True): {"cols": gree.COLUMNS,
                                                  "dat": [1, 1, 24, 0, 65, 2, 0, 1, 0, 0]}}
st = gree.status(PlainGree(half), "unit.suite", b"k" * 16, "aabbccddeeff")
check("GREE: a constructed vendor half replays at the plaintext seam and the real driver parses it",
      st["on"] is True and st["mode"] == "cool" and st["setpoint_f"] == 75 and st["room_c"] == 25,
      str(st))


class PlainTuya:
    def talk(self, cls, address, key, cmd, obj, version="3.3"):
        return {"dps": {"1": False, "2": 3}}


st = tuya.status(PlainTuya(), "fire.suite", b"k" * 16, "gw-1")
check("Tuya: a constructed plaintext payload replays at the plaintext seam and the driver parses "
      "it", st == {"dps": {"1": False, "2": 3}, "on": False}, str(st))

KEY16 = b"0123456789abcdef"
pack, tag = wire_udp_gree.seal(KEY16, {"t": "status", "x": 1})
check("the GREE cipher round-trips under a constructed sixteen-byte key",
      wire_udp_gree.open_(KEY16, pack, tag) == {"t": "status", "x": 1})
check("the Tuya cipher round-trips under a constructed sixteen-byte key",
      wire_tcp_tuya.decrypt(KEY16, wire_tcp_tuya.encrypt(KEY16, b'{"dps": {}}')) == b'{"dps": {}}')

XML = (b'<?xml version="1.0"?><Project><Areas><Area Name="Hall"><Outputs>'
       b'<Output Name="Zone 01" IntegrationID="11" OutputType="INC"/></Outputs></Area></Areas>'
       b'</Project>')
wire_http.HttpWire._send_urllib = answering(lambda m, u, h, b: (200, {"content-type": "text/xml"},
                                                                XML))
got = lutron.members(wire_http.new(), "proc.suite")
check("Lutron's members report replays as XML bytes on the HTTP wire and the driver parses it",
      got == {"outputs": [{"id": 11, "name": "Zone 01", "output_type": "INC", "area": "Hall"}]},
      str(got))

# alarm.com: its library's exchanges, a constructed vendor half served to the library's own
# session — the wire's aiohttp session, its host turned to a loopback that answers from the half —
# and the real driver maps what the library makes of them.
import adc  # noqa: E402

LOGIN_PAGE = "".join(f'<input id="{f}" value="v-{f}"/>' for f in (
    "__VIEWSTATE", "__VIEWSTATEGENERATOR", "__EVENTVALIDATION", "__PREVIOUSPAGE"))
SYSTEM = {"data": {"id": "sys-1", "type": "systems/system",
                   "attributes": {"isSelected": True, "description": "Suite house"},
                   "relationships": {"partitions": {"data": [{"id": "part-1",
                                                              "type": "devices/partition"}]},
                                     "sensors": {"data": [{"id": "sen-1", "type": "devices/sensor"}]},
                                     "garageDoors": {"data": [{"id": "gd-1",
                                                               "type": "devices/garage-door"}]}}}}


def _device(did, kind, name, state):
    return {"id": did, "type": kind, "relationships": {},
            "attributes": {"description": name, "hasState": True, "state": state,
                           "desiredState": state}}


ADC_HALF = {
    ("GET", "/login"): (200, {"content-type": "text/html"}, LOGIN_PAGE),
    ("POST", "/web/Default.aspx"): (200, {"content-type": "text/html",
                                          "set-cookie": "afg=afg-suite-0123; Path=/"}, "ok"),
    ("GET", "/web/api/identities/"): (200, {}, {
        "data": [{"id": "u-1", "attributes": {"logoName": "Suite",
                                               "applicationSessionProperties": {}}}],
        "included": [{"id": "u-1", "type": "profile/profile",
                      "attributes": {"loginEmailAddress": "suite@example.org"}}]}),
    ("GET", "/web/api/engines/twoFactorAuthentication/twoFactorAuthentications/u-1"): (
        200, {}, {"data": {"attributes": {"enabledTwoFactorTypes": 0}}}),
    ("GET", "/web/api/systems/availableSystemItems"): (
        200, {}, {"data": [{"id": "sys-1", "attributes": {"isSelected": True}}]}),
    ("GET", "/web/api/troubleConditions/troubleConditions"): (200, {}, {"data": []}),
    ("GET", "/web/api/systems/systems/sys-1"): (200, {}, SYSTEM),
    ("GET", "/web/api/settings/manageDevices/deviceCatalogs/sys-1"): (200, {}, {"included": [
        _device("part-1", "devices/partition", "House", 2),
        _device("sen-1", "devices/sensor", "Garage Entry", 2),
        _device("gd-1", "devices/garage-door", "Left Bay", 2)]}),
}
ADC_SENT = []


class AdcHalf(http.server.BaseHTTPRequestHandler):
    def _answer(self):
        n = int(self.headers.get("content-length") or 0)
        if n:
            self.rfile.read(n)
        path = urllib.parse.urlsplit(self.path).path
        ADC_SENT.append((self.command, path))
        status, hdrs, body = ADC_HALF.get((self.command, path), (404, {}, ""))
        raw = (body if isinstance(body, str) else json.dumps(body)).encode()
        self.send_response(status)
        self.send_header("content-type", hdrs.get("content-type", "application/json"))
        if "set-cookie" in hdrs:
            self.send_header("set-cookie", hdrs["set-cookie"])
        self.end_headers()
        self.wfile.write(raw)

    do_GET = do_POST = _answer

    def log_message(self, *a):
        pass


import aiohttp  # noqa: E402

srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), AdcHalf)
threading.Thread(target=srv.serve_forever, daemon=True).start()
real_request = aiohttp.ClientSession._request


async def to_half(self, method, url, **k):
    u = urllib.parse.urlsplit(str(url))
    return await real_request(self, method, f"http://127.0.0.1:{srv.server_port}{u.path}"
                              + (f"?{u.query}" if u.query else ""), **k)


aiohttp.ClientSession._request = to_half
try:
    # THE OWNER'S HELD SESSION IS THE ONE ARM: signed in once, one confirmation read, and
    # the driver's mappings over the held controller.
    held = wire_adc.Handle("suite@example.org", "suite", None)
    try:
        held.run(held.owner.update())
        c = held.owner.controller
        got = {"partition": held.call(adc.partition_of, c)["state"],
               "door": dict(held.call(adc.sensor_of, c, "Garage Entry"), name="Garage Entry"),
               "door_absent": None}
        door = held.call(adc.door_of, c, "Left Bay")
    finally:
        held.close()
finally:
    aiohttp.ClientSession._request = real_request
    srv.shutdown()
check("alarm.com: its library's exchanges replay through its wire and the real driver parses "
      "them", got == {"partition": "ARMED_STAY", "door": {"state": "OPEN", "name": "Garage Entry"},
                      "door_absent": None} and door == {"state": "CLOSED"},
      f"{got} {door} {[s for s in ADC_SENT if s not in ADC_HALF]}")
check("  ...every exchange the library sent is one of the half's",
      ADC_SENT and all(s in ADC_HALF for s in ADC_SENT), str(ADC_SENT))

entry.reset()
print("\nstatus:", "ok" if not FAILED else "FAILED")
sys.exit(1 if FAILED else 0)
