#!/usr/bin/env python3
"""Tuya 3.5 on the tcp-tuya wire.

A stand-in device on a loopback socket runs the 3.5 session handshake under a constructed key and
answers a query and a control, so the driver's own calls work through `talk` at version 3.5:

  * the 3.5 frame round-trips under a constructed key, return code stripped
  * `tuya.status` at 3.5: the handshake, DP_QUERY_NEW with {}, the dps answered
  * `tuya.set_dp` at 3.5: CONTROL_NEW with protocol 5 and the dps, behind the 3.5 header
  * a device whose handshake proof this key does not make: refused, naming the key
  * `register.tuya_key`: no version is 3.3, 3.5 is carried, 3.4 is refused by name
  * a 3.5 recording key carries the version; a 3.3 one does not change
  * the act's values carry `version` through `_tuya`

    python3 tests-tuya-35.py
"""
import hashlib
import hmac
import json
import os
import pathlib
import socket
import struct
import sys
import threading

REPO = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(REPO / "api"))

import act  # noqa: E402
import register  # noqa: E402
import tuya  # noqa: E402
import wire  # noqa: E402
import wire_tcp_tuya as W  # noqa: E402

FAILED = []
KEY = b"0123456789abcdef"
GW = "suite-plug"


def check(label, ok, detail=""):
    print(f"{'ok  ' if ok else 'FAIL'}  {label}" + (f"\n          {detail}" if detail and not ok
                                                    else ""))
    if not ok:
        FAILED.append(label)


def device_frame(key, cmd, plain, seq=1):
    """A frame as the device sends it: a four-byte return code of 0 before the plaintext."""
    return W.frame35(key, cmd, struct.pack(">I", 0) + plain, seq=seq)


def client_frame(key, raw):
    """(cmd, plaintext) of the one client frame at the start of `raw`; client frames carry no
    return code."""
    _pre, _z, _seq, cmd, length = struct.unpack(">IHIII", raw[:18])
    end = 18 + length
    plain = W._gcm(key, raw[18:30], raw[4:18], raw[30:end - 16], raw[end - 16:end])
    return cmd, plain, raw[end + 4:]


class Plug:
    """A 3.5 device on 127.0.0.1: one connection per exchange, as the firmware takes."""

    def __init__(self, key=KEY, lie=False):
        self.key, self.lie = key, lie
        self.got = []
        self.dps = {"1": False, "20": 1199}
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(4)
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _recv_frame(self, c, key, buf):
        while True:
            if len(buf) >= 18:
                length = struct.unpack(">IHIII", buf[:18])[4]
                if len(buf) >= 18 + length + 4:
                    return client_frame(key, buf)
            chunk = c.recv(4096)
            if not chunk:
                raise EOFError
            buf += chunk

    def _serve(self):
        while True:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            try:
                self._one(c)
            except (EOFError, OSError):
                pass
            finally:
                c.close()

    def _one(self, c):
        cmd, local, rest = self._recv_frame(c, self.key, b"")
        assert cmd == W.SESS_KEY_NEG_START, cmd
        remote = os.urandom(16)
        proof = hmac.new(b"x" * 16 if self.lie else self.key, local, hashlib.sha256).digest()
        c.sendall(device_frame(self.key, W.SESS_KEY_NEG_RESP, remote + proof))
        cmd, fin, rest = self._recv_frame(c, self.key, rest)
        assert cmd == W.SESS_KEY_NEG_FINISH and fin == hmac.new(
            self.key, remote, hashlib.sha256).digest()
        skey = W.session_key(self.key, local, remote)
        cmd, plain, rest = self._recv_frame(c, skey, rest)
        self.got.append((cmd, plain))
        if cmd == W.DP_QUERY_NEW:
            c.sendall(device_frame(skey, W.DP_QUERY_NEW, json.dumps({"dps": self.dps}).encode()))
        elif cmd == W.CONTROL_NEW:
            body = json.loads(plain[15:])
            self.dps.update(body["data"]["dps"])
            c.sendall(device_frame(skey, W.CONTROL_NEW, b""))
            c.sendall(device_frame(skey, 0x08, b"3.5" + b"\x00" * 12 + json.dumps(
                {"protocol": 4, "t": body["t"], "data": {"dps": body["data"]["dps"]}}).encode()))

    def close(self):
        self.sock.close()


print("the frame")
f = device_frame(KEY, W.DP_QUERY_NEW, b'{"dps":{"1":true}}', seq=7)
check("the 3.5 frame round-trips under a constructed key, return code stripped",
      W.unframe35(KEY, f) == [(W.DP_QUERY_NEW, 0, b'{"dps":{"1":true}}')], W.unframe35(KEY, f))
check("two frames in one read are both opened",
      len(W.unframe35(KEY, f + f)) == 2)

print("the driver through talk at 3.5")
saved_port = W.PORT
plug = Plug()
W.PORT = plug.port
try:
    w = W.new()
    st = tuya.status(w, "127.0.0.1", KEY, GW, version="3.5")
    check("tuya.status at 3.5: the handshake, DP_QUERY_NEW with {}, the dps answered",
          st == {"dps": {"1": False, "20": 1199}, "on": False}
          and plug.got[-1] == (W.DP_QUERY_NEW, b"{}"), (st, plug.got))
    import ownership
    saved_assert = ownership.assert_may_write
    ownership.assert_may_write = lambda why: None
    try:
        ack = tuya.set_dp(w, "127.0.0.1", KEY, GW, 1, True, version="3.5")
    finally:
        ownership.assert_may_write = saved_assert
    cmd, plain = plug.got[-1]
    body = json.loads(plain[15:]) if plain.startswith(b"3.5" + b"\x00" * 12) else None
    check("tuya.set_dp at 3.5: CONTROL_NEW, protocol 5, the dps, behind the 3.5 header; ack {}",
          ack == {} and cmd == W.CONTROL_NEW and body and body["protocol"] == 5
          and body["data"] == {"dps": {"1": True}} and isinstance(body["t"], int), (ack, plug.got))
    check("the read-back after it sees the write",
          tuya.status(w, "127.0.0.1", KEY, GW, version="3.5")["on"] is True)
    check("one connection per exchange", w.connections == 3, w.connections)
finally:
    plug.close()

liar = Plug(lie=True)
W.PORT = liar.port
try:
    tuya.status(W.new(), "127.0.0.1", KEY, GW, version="3.5")
    check("a handshake proof this key does not make: refused", False, "answered")
except wire.Unanswered as e:
    check("a handshake proof this key does not make: refused, naming the key",
          "the key is wrong" in str(e), str(e))
finally:
    liar.close()
    W.PORT = saved_port

try:
    W.new().talk("read", "127.0.0.1", KEY, W.DP_QUERY, {}, version="3.4")
    check("a version the wire does not speak: refused", False, "sent")
except wire.Unanswered as e:
    check("a version the wire does not speak: refused by name", "'3.4'" in str(e), str(e))

print("the key carries the version")
saved_env = dict(register.TUYA_KEY_ENV)
try:
    for raw, want in ((json.dumps({"key": "k" * 16, "gwId": "g"}), "3.3"),
                      (json.dumps({"key": "k" * 16, "gwId": "g", "version": "3.5"}), "3.5")):
        register.TUYA_KEY_ENV["SUITE_TUYA"] = lambda raw=raw: raw
        check(f"tuya_key: {want}", register.tuya_key("SUITE_TUYA") == (b"k" * 16, "g", want),
              register.tuya_key("SUITE_TUYA"))
    register.TUYA_KEY_ENV["SUITE_TUYA"] = lambda: json.dumps(
        {"key": "k" * 16, "gwId": "g", "version": "3.4"})
    try:
        register.tuya_key("SUITE_TUYA")
        check("tuya_key refuses 3.4", False, "returned")
    except register.NotConfigured as e:
        check("tuya_key refuses 3.4 by name", "'3.4'" in str(e), str(e))
finally:
    register.TUYA_KEY_ENV.clear()
    register.TUYA_KEY_ENV.update(saved_env)

print("the recording")


class Keep:
    def __init__(self):
        self.keys = []

    def keep(self, key, segments):
        self.keys.append(json.loads(key))


rec = Keep()
w = W.new(recorder=rec)
w._keep(W.DP_QUERY, {"gwId": "g", "devId": "g"}, {"dps": {}}, "3.3")
w._keep(W.DP_QUERY, {"gwId": "g", "devId": "g"}, {"dps": {}}, "3.5")
k33, k35 = (json.loads(k[1][0]) for k in rec.keys)
check("a 3.3 recording key is [cmd, sent], unchanged", k33 == [10, {"devId": "g", "gwId": "g"}],
      k33)
check("a 3.5 recording key carries the version", k35 == [10, {"devId": "g", "gwId": "g"}, "3.5"],
      k35)

print("the act")
check("WIRE_VALUE_KEYS names version for tuya", "version" in act.WIRE_VALUE_KEYS["tuya"])
plug = Plug()
W.PORT = plug.port
try:
    code, got = act._tuya("read", "127.0.0.1", {"key": KEY, "gw_id": GW, "version": "3.5"})
    check("act._tuya reads at the version its values carry", code == 200 and got["on"] is False,
          (code, got))
finally:
    plug.close()
    W.PORT = saved_port

print("\nstatus:", "ok" if not FAILED else "FAILED")
sys.exit(1 if FAILED else 0)
