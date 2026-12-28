#!/usr/bin/env python3
"""The Integra driver and its eISCP wire, against a receiver on this host that answers as a DRX-3.3 does.

    python3 tests-integra.py
"""
import json
import os
import pathlib
import socket
import sys
import threading

ROOT = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "api"))

import act              # noqa: E402
import entry            # noqa: E402
import integra          # noqa: E402
import ownership        # noqa: E402
import register         # noqa: E402
import register_store   # noqa: E402
import wire             # noqa: E402
import wire_tcp_eiscp   # noqa: E402

FAILED = []
entry.pin("api")
REACH = "lan:cottage:integra"
os.environ.update(RAKHWALA_ENVIRONMENT="production", RAKHWALA_OWNS_REACHES=json.dumps([REACH]),
                  RAKHWALA_REACH_DIRECTORY="{}")


def check(what, got, want=True):
    ok = got == want
    print(("ok   " if ok else "FAIL ") + what + ("" if ok else f"   got {got!r}, want {want!r}"))
    if not ok:
        FAILED.append(what)


INFO = ('<?xml version="1.0"?><response status="ok"><device id="X"><model>DRX-3.3</model><zonelist count="4">'
        '<zone id="1" value="1" name="Main" volmax="82" volstep="1"/>'
        '<zone id="2" value="1" name="Zone2" volmax="60" volstep="1"/></zonelist></device></response>')


class Receiver:
    """One fake receiver: its state, what it refuses, what it ignores, and every line it was sent."""

    def __init__(self):
        self.state = {"PWR": "01", "MVL": "44", "AMT": "00", "SLI": "2E", "LMD": "0C", "SWL": "-0A",
                      "DIM": "00", "SLP": "OFF",
                      "IFA": "HDMI 2,Multich PCM,48 kHz,7.1 ch,Dolby Audio - Surr,7.1 ch,"}
        self.refuses, self.ignores, self.lines, self.garbage = set(), set(), [], None
        self.srv = socket.create_server(("127.0.0.1", 0))
        self.port = self.srv.getsockname()[1]
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            c, _ = self.srv.accept()
            try:
                with c:
                    self.converse(c)
            except OSError:
                pass        # the caller hung up first; a thread's traceback at exit would abort the test

    def converse(self, c):
        c.sendall(self.garbage or self.pack("NLTF422000") + self.pack("NTISLI12 a song"))
        buf = b""
        while True:
            d = c.recv(4096)
            if not d:
                return
            buf += d
            while len(buf) >= 16 and len(buf) >= 16 + int.from_bytes(buf[8:12], "big"):
                n = 16 + int.from_bytes(buf[8:12], "big")
                raw, buf = buf[:n], buf[n:]
                self.answer(c, raw)

    def pack(self, text):
        data = b"!1" + text.encode() + b"\x1a\r\n"
        return b"ISCP" + (16).to_bytes(4, "big") + len(data).to_bytes(4, "big") + b"\x01\0\0\0" + data

    def answer(self, c, raw):
        self.raw = raw
        line = raw[16:].decode().removeprefix("!1").rstrip("\r")
        self.lines.append(line)
        k, v = line[:3], line[3:]
        if line in self.ignores or k in self.ignores:
            return
        if line in self.refuses:
            out = "N/A"
        elif k == "NRI":
            out = INFO
        elif v == "QSTN":
            out = self.state[k]
        elif k == "OSD":
            return
        else:
            if k == "MVL" and v in ("UP", "DOWN"):
                v = f"{int(self.state[k], 16) + (1 if v == 'UP' else -1):02X}"
            self.state[k] = out = v
        whole = self.pack(k + out)
        c.sendall(self.pack("NTMfiller") + whole[:9])        # split across packets, with another message before
        c.sendall(whole[9:])


wire_tcp_eiscp.TIMEOUTS = {"read": 0.3, "write": 0.3}
rx = Receiver()
wire_tcp_eiscp.PORT = rx.port


def call(verb, **values):
    rx.lines.clear()
    w = wire_tcp_eiscp.new(wire.Recorder())
    with ownership.reach_of_call(REACH):
        try:
            return act._integra(verb, "127.0.0.1", {**values, "session": w})[1]
        except register.Refused as e:
            return e.reason


print("the read")
STATE = {"on": True, "volume": 68, "volume_max": 82, "muted": False, "input": "bluetooth",
         "sound_mode": "all-channel-stereo", "sound_in": "Multich PCM 48 kHz 7.1 ch",
         "sound_out": "Dolby Audio - Surr 7.1 ch", "model": "DRX-3.3"}
check("the receiver's state, past what it says unasked", call("read"), STATE)
check("...asked by its seven lines", rx.lines, list(integra.READS))
check("a packet is the 16-byte header, !1, the line and a carriage return", wire_tcp_eiscp.packet("PWR01"),
      b"ISCP\x00\x00\x00\x10\x00\x00\x00\x08\x01\x00\x00\x00!1PWR01\r")
rx.state.update(PWR="00", LMD="13", SLI="55")
check("in standby it reads off, and a code with no name is served as the receiver's own",
      {k: call("read")[k] for k in ("on", "input", "sound_mode")}, {"on": False, "input": "55", "sound_mode": "13"})
rx.state.update(PWR="01", LMD="0C", SLI="2E")
rx.ignores = {"AMT", "LMD", "NRI"}
check("what it does not answer for is null", {k: call("read")[k] for k in ("muted", "sound_mode", "volume_max", "model")},
      dict.fromkeys(("muted", "sound_mode", "volume_max", "model")))
check("...and no volume is sent while its top is not known", (call("set_volume", volume=20), rx.lines),
      ("unreachable", ["NRIQSTN"]))
rx.ignores = set()
rx.refuses = {"LMDQSTN"}
check("...and what it answers N/A", call("read"), {**STATE, "sound_mode": None})
rx.refuses = set()
rx.state["IFA"] = "BLUETOOTH,,,,All Ch Stereo,7.1 ch,"
check("a source with no format has no sound_in", (call("read")["sound_in"], call("read")["sound_out"]),
      (None, "All Ch Stereo 7.1 ch"))
rx.refuses = {"IFAQSTN"}
check("...and with no sound at all, neither", (call("read")["sound_in"], call("read")["sound_out"]), (None, None))
rx.refuses = set()
rx.ignores = {"PWR"}
check("a receiver silent about its power is unreachable, never off", call("read"), "unreachable")
rx.ignores = set()

print("\neach verb's line")
for verb, values, lines, want in [
        ("set_on", {"on": True}, ["PWR01"], {"on": True}),
        ("set_on", {"on": False}, ["PWR00"], {"on": False}),
        ("set_volume", {"volume": 60}, ["NRIQSTN", "MVL3C"], {"volume": 60}),
        ("set_volume", {"volume": 5}, ["NRIQSTN", "MVL05"], {"volume": 5}),
        ("volume_up", {}, ["MVLUP"], {"volume": 6}),
        ("volume_down", {}, ["MVLDOWN"], {"volume": 5}),
        ("set_mute", {"muted": True}, ["AMT01"], {"muted": True}),
        ("set_mute", {"muted": False}, ["AMT00"], {"muted": False}),
        ("set_input", {"input": "tv"}, ["SLI12"], {"input": "tv"}),
        ("set_sound_mode", {"mode": "direct"}, ["LMD01"], {"sound_mode": "direct"}),
        ("set_sound_mode", {"mode": "stereo"}, ["LMD00"], {"sound_mode": "stereo"}),
        ("set_sound_mode", {"mode": "dolby-surround"}, ["LMD80"], {"sound_mode": "dolby-surround"}),
        ("set_subwoofer", {"level": -5.5}, ["SWL-0B"], {"subwoofer": -5.5}),
        ("set_subwoofer", {"level": 3}, ["SWL+06"], {"subwoofer": 3}),
        ("set_subwoofer", {"level": 0}, ["SWL00"], {"subwoofer": 0}),
        ("set_display_light", {"light": "dim"}, ["DIM01"], {"display_light": "dim"}),
        ("set_sleep", {"minutes": 30}, ["SLP1E"], {"sleep_minutes": 30}),
        ("set_sleep", {"minutes": 0}, ["SLPOFF"], {"sleep_minutes": 0}),
        ("key", {"button": "menu"}, ["OSDMENU"], {"key": "menu"})]:
    check(f"{verb} {values}", (call(verb, **values), rx.lines), (want, lines))

print("\nthe refusals, nothing sent")
for verb, values in [("set_volume", {"volume": -1}), ("set_volume", {"volume": 1.5}), ("set_volume", {}),
                     ("set_volume", {"volume": True}), ("set_mute", {"muted": "yes"}), ("set_input", {"input": "hdmi9"}),
                     ("set_input", {}), ("set_sound_mode", {"mode": "loud"}), ("set_subwoofer", {"level": 15.5}),
                     ("set_subwoofer", {"level": 1.2}), ("set_display_light", {"light": "off"}),
                     ("set_sleep", {"minutes": 91}), ("key", {"button": "power"})]:
    check(f"{verb} {values}", (call(verb, **values), rx.lines), ("out-of-range", []))
check("a volume above the receiver's own top is never sent", (call("set_volume", volume=83), rx.lines),
      ("out-of-range", ["NRIQSTN"]))
check("a verb the driver has not", call("open"), "driver-cannot")

print("\nthe receiver's refusals")
rx.refuses = {"SLI10", "OSDHOME"}
check("N/A is device-declined", call("set_input", input="bd-dvd"), "device-declined")
check("...for a menu key too", call("key", button="home"), "device-declined")
rx.ignores = {"LMD00"}
check("silence is device-declined for a setting", call("set_sound_mode", mode="stereo"), "device-declined")
rx.garbage = b"HTTP/1.1 400 Bad Request\r\n\r\n"
check("a port that does not speak eISCP is unreachable", call("read"), "unreachable")
rx.garbage = None
with socket.create_server(("127.0.0.1", 0)) as s:
    dead = s.getsockname()[1]
wire_tcp_eiscp.PORT = dead
check("no receiver is unreachable", call("read"), "unreachable")

print("\nthe type and the driver row")
snap = register_store.shipped()
j = lambda v: json.loads(v) if isinstance(v, str) else v                                            # noqa: E731
kind = next(t for t in snap["device_types"] if t["type"] == "av-receiver")
row = next(d for d in snap["drivers"] if d["driver"] == "integra")
params = {a["verb"]: {p["name"]: p.get("range") for p in a.get("params") or []} for a in j(kind["actions"])}
check("a read serves exactly the type's fields", sorted(STATE), sorted(f["field"] for f in j(kind["state"])))
check("every verb of the type has its wire call",
      sorted(set(params) - {"on", "off"} - {c["verb"] for c in j(row["calls"])}), [])
for verb, name, choices in (("set_input", "input", integra.INPUTS), ("set_sound_mode", "mode", integra.SOUND_MODES),
                            ("set_display_light", "light", integra.LIGHTS), ("key", "button", integra.KEYS)):
    check(f"{verb}'s range is the driver's list", params[verb][name].split("|"), list(choices))

print(f"\n{len(FAILED)} failed" if FAILED else "\nall receiver checks pass")
sys.exit(1 if FAILED else 0)
