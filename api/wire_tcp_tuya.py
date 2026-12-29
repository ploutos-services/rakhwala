"""The Tuya local wire kind, `wire: tcp-tuya` — TCP 6668, protocol 3.3 (AES-ECB under a per-device
local key) and 3.5 (a session key negotiated under it, AES-GCM frames).

THE CIPHER AND THE FRAME ARE THE WIRE'S. The driver (`tuya.py`) hands a command and a plaintext
JSON object and reads a plaintext answer; this module frames, enciphers, opens one connection,
sends, receives, closes and opens the reply. The seam — recorded, and stood in for by the suite —
is the plaintext. Per exchange for both verbs, because the firmware takes one local connection.

THE FRAME, measured from the device rather than taken on faith:

    55 AA | seq (4) | cmd (4) | len (4) | payload | crc32 (4) | 00 00 AA 55

    DP_QUERY (0x0a)  payload is encrypted JSON with NO version header — 3.3's own quirk
    CONTROL  (0x07)  payload is b"3.3" + 12 zero bytes + encrypted JSON

3.5, read from a plug and Tuya's protocol:

    00 00 66 99 | 00 00 | seq (4) | cmd (4) | len (4) | iv (12) | GCM ciphertext | tag (16) | 00 00 99 66

    the header's bytes 4..18 are the associated data; len counts iv, ciphertext and tag.
    One connection opens with SESS_KEY_NEG_START (3) / RESP (4) / FINISH (5) under the local key;
    the session key is AES-GCM(local key, iv = local nonce[:12]) of local nonce XOR remote nonce,
    bytes 12..28. Then DP_QUERY_NEW (0x10) with {} reads, and CONTROL_NEW (0x0d) with
    {"protocol": 5, "t", "data": {"dps"}} writes, a non-query payload prefixed b"3.5" + 12 zeros.
    The driver hands the 3.3 shapes either way; the mapping is the wire's.

A DEVICE THAT IS ALREADY TALKING TO SOMEONE REFUSES. Tuya firmware accepts ONE local connection at
a time, so a second caller — the phone app on the same LAN, or a stale socket of ours — gets a
closed connection rather than an error. That is named in the refusal here because otherwise it
reads as a dead device.
"""
import binascii
import hashlib
import hmac
import json
import os
import socket
import struct
import typing

import wire
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

import fault_log

logger = fault_log.logger

KIND = "tcp-tuya"
SHAPE = "socket"
PORT = 6668
PREFIX = 0x000055AA
SUFFIX = 0x0000AA55
DP_QUERY = 0x0A
CONTROL = 0x07
# 3.5
PREFIX_35 = 0x00006699
SUFFIX_35 = 0x00009966
SESS_KEY_NEG_START = 0x03
SESS_KEY_NEG_RESP = 0x04
SESS_KEY_NEG_FINISH = 0x05
CONTROL_NEW = 0x0D
DP_QUERY_NEW = 0x10
VERSIONS = ("3.3", "3.5")

TIMEOUTS = {"read": 30, "write": 30}
EXCHANGES = {"read": 1, "write": 1}
SIGN_IN_EXCHANGES = 0
SESSION_LOST = None
# `t` is the clock an act carries; a read's key is stable.
VOLATILES = ("t",)


def _pad(b: bytes) -> bytes:
    n = 16 - len(b) % 16
    return b + bytes([n]) * n


def _unpad(b: bytes) -> bytes:
    return b[:-b[-1]] if b and 0 < b[-1] <= 16 else b


def encrypt(key: typing.Any, data: bytes) -> bytes:
    c = Cipher(algorithms.AES(key), modes.ECB()).encryptor()
    return c.update(_pad(data)) + c.finalize()


def decrypt(key: typing.Any, data: bytes) -> bytes:
    c = Cipher(algorithms.AES(key), modes.ECB()).decryptor()
    return _unpad(c.update(data) + c.finalize())


def frame(cmd: int, payload: bytes, seq: int = 1) -> bytes:
    body = payload + struct.pack(">I", binascii.crc32(
        struct.pack(">IIII", PREFIX, seq, cmd, len(payload) + 8) + payload))
    return (struct.pack(">IIII", PREFIX, seq, cmd, len(payload) + 8)
            + body + struct.pack(">I", SUFFIX))


def unframe(raw: bytes) -> tuple[int, bytes] | tuple[typing.Any | None, bytes]:
    """Return (return_code, payload) of the first complete message.

    THE RETURN CODE IS THE ACK AND THE PAYLOAD IS OPTIONAL. A CONTROL is answered with a code and
    NOTHING ELSE. A query answers with both."""
    i = raw.find(struct.pack(">I", PREFIX))
    if i < 0:
        raise wire.Unanswered(f"no Tuya frame in {len(raw)} bytes")
    _pre, _seq, _cmd, length = struct.unpack(">IIII", raw[i:i + 16])
    payload = raw[i + 16:i + 16 + length - 8]
    code = None
    if len(payload) >= 4:
        code = struct.unpack(">I", payload[:4])[0]
        payload = payload[4:]
    if payload.startswith(b"3.3"):
        payload = payload[15:]
    return code, payload


def _gcm(key: typing.Any, iv: bytes, aad: bytes, data: bytes, tag: bytes | None = None) -> typing.Any:
    """AES-GCM: with no tag, encrypt and return (ciphertext, tag); with one, decrypt and verify."""
    if tag is None:
        c = Cipher(algorithms.AES(key), modes.GCM(iv)).encryptor()
        c.authenticate_additional_data(aad)
        out = c.update(data) + c.finalize()
        return out, c.tag
    d = Cipher(algorithms.AES(key), modes.GCM(iv, tag)).decryptor()
    d.authenticate_additional_data(aad)
    return d.update(data) + d.finalize()


def frame35(key: typing.Any, cmd: int, payload: bytes, seq: int = 1, iv: typing.Any = None) -> bytes:
    """One 3.5 message under `key`: a random 12-byte IV unless one is given (the suite's)."""
    iv = iv or os.urandom(12)
    head = struct.pack(">IHIII", PREFIX_35, 0, seq, cmd, 12 + len(payload) + 16)
    enc, tag = _gcm(key, iv, head[4:], payload)
    return head + iv + enc + tag + struct.pack(">I", SUFFIX_35)


def unframe35(key: bytes | str, raw: bytes) -> list[tuple[int, int, bytes]]:
    """Every complete 3.5 message a device sent in `raw`, as (cmd, return_code, payload). Every
    one opens with a four-byte return code, the handshake's RESP included."""
    out: list = []
    i = 0
    while True:
        i = raw.find(struct.pack(">I", PREFIX_35), i)
        if i < 0 or len(raw) < i + 18:
            return out
        _pre, _z, _seq, cmd, length = struct.unpack(">IHIII", raw[i:i + 18])
        end = i + 18 + length
        if len(raw) < end + 4:
            return out
        iv, body, tag = raw[i + 18:i + 30], raw[i + 30:end - 16], raw[end - 16:end]
        try:
            plain = _gcm(key, iv, raw[i + 4:i + 18], body, tag)
        except Exception as e:
            logger.exception("wire_tcp_tuya: unframe35")
            raise wire.Unanswered(f"a 3.5 frame this key cannot open ({type(e).__name__})") from e
        code = None
        if len(plain) >= 4:
            code = struct.unpack(">I", plain[:4])[0]
            plain = plain[4:]
        if plain.startswith(b"3.5"):
            plain = plain[15:]
        out.append((cmd, code, plain))
        i = end + 4


def session_key(key: bytes | str, local_nonce: typing.Any, remote_nonce: bytes) -> bytes:
    """AES-GCM under the local key, IV the local nonce's first 12 bytes, of the two nonces
    XORed; the 16 bytes after the IV."""
    x = bytes(a ^ b for a, b in zip(local_nonce, remote_nonce))
    iv = local_nonce[:12]
    enc, _tag = _gcm(key, iv, b"", x)
    return (iv + enc)[12:28]


class ConnectFailed(wire.Unanswered):
    """The TCP connect itself failed — refused, timed out, unroutable — so nothing was sent.
    `tuya.arm` refuses it as `connect-failed`, apart from `unreachable`, which the wire raises after
    the send; every other caller reads it as the Unanswered it also is."""


class TuyaWire:
    def __init__(self, recorder: 'wire.Recorder | None' = None) -> None:
        self.recorder = recorder
        self.secrets = wire.Secrets()
        self.sent: list[typing.Any] = []
        self.connections = 0

    def close(self) -> None:
        pass

    def _connect(self, address: str, timeout: float) -> socket.socket:
        try:
            opened = socket.create_connection((address, PORT), timeout=timeout)
        except OSError as e:
            raise ConnectFailed(
                f"{address}:{PORT} did not answer: {e}. Tuya firmware accepts ONE local "
                f"connection at a time, so a phone app talking to it on the same LAN looks "
                f"exactly like a device that is switched off.") from e
        self.connections += 1
        return opened

    def talk(self, cls: str, address: str, key: bytes | str, cmd: int, obj: dict[str, typing.Any],
             version: str = "3.3") -> dict[str, dict[str, typing.Any]]:
        """One connection: `obj` enciphered and framed as `cmd`, the reply opened. A CONTROL's ack
        carries no state and answers {}. `version` is the device's, carried with its key."""
        if version not in VERSIONS:
            raise wire.Unanswered(f"Tuya protocol {version!r} is not one this wire speaks "
                                  f"({', '.join(VERSIONS)})")
        if version == "3.5":
            got = self._talk35(cls, address, key, cmd, obj)
            self._keep(cmd, obj, got, version)
            return got
        timeout = TIMEOUTS[cls]
        self.sent.append((cls, address, cmd, dict(obj)))
        body = json.dumps(obj, separators=(",", ":")).encode()
        enc = encrypt(key, body)
        if cmd == CONTROL:
            enc = b"3.3" + b"\x00" * 12 + enc
        s = self._connect(address, timeout)
        try:
            s.sendall(frame(cmd, enc))
            s.settimeout(timeout)
            raw = s.recv(4096)
        except (TimeoutError, OSError) as e:
            raise wire.Unanswered(f"{address}:{PORT} accepted the connection and did not "
                                  f"reply in {timeout}s") from e
        finally:
            s.close()
        code, payload = unframe(raw)
        if code:
            raise wire.Unanswered(f"{address} refused: return code {code}")
        if not payload:
            if cmd == CONTROL:
                got = {}
            else:
                raise wire.Unanswered(
                    f"{address} replied with no payload — on a query that usually means a wrong "
                    f"local key, which this protocol cannot report as an error")
        else:
            try:
                got = json.loads(decrypt(key, payload).decode())
            except Exception as e:
                logger.exception("wire_tcp_tuya: talk")
                raise wire.Unanswered(
                    f"{address} replied with something this key cannot open "
                    f"({type(e).__name__}). The local key is per device and is re-issued by "
                    f"the Tuya IoT platform.") from e
        self._keep(cmd, obj, got, "3.3")
        return got

    def _keep(self, cmd: int, obj: dict[str, typing.Any], got: dict[str, dict[str, typing.Any]], version: str) -> None:
        """The recording, at the plaintext seam: a 3.3 exchange keeps its key; another version's
        key carries the version. Nonces, IVs and the session key are never kept."""
        if self.recorder is None:
            return
        sent = {k: ("{volatile}" if k in VOLATILES else v) for k, v in obj.items()}
        send = self.secrets(json.dumps([cmd, sent] if version == "3.3" else [cmd, sent, version],
                                       sort_keys=True))
        self.recorder.keep(json.dumps([KIND, [send]], separators=(",", ":")),
                           [{"sent": send,
                             "received": self.secrets(json.dumps(got, sort_keys=True))}])

    def _talk35(self, cls: str, address: str, key: typing.Any, cmd: int, obj: dict[str, typing.Any]) -> dict[str, dict[str, typing.Any]]:
        """The session handshake, then the 3.3 command mapped to its 3.5 form."""
        timeout = TIMEOUTS[cls]
        self.sent.append((cls, address, cmd, dict(obj), "3.5"))
        if cmd == DP_QUERY:
            ncmd, body = DP_QUERY_NEW, b"{}"
        elif cmd == CONTROL:
            ncmd = CONTROL_NEW
            body = b"3.5" + b"\x00" * 12 + json.dumps(
                {"protocol": 5, "t": obj.get("t"), "data": {"dps": obj.get("dps") or {}}},
                separators=(",", ":")).encode()
        else:
            raise wire.Unanswered(f"no 3.5 form for Tuya command {cmd:#x}")
        s = self._connect(address, timeout)
        try:
            s.settimeout(timeout)
            local = os.urandom(16)
            s.sendall(frame35(key, SESS_KEY_NEG_START, local, seq=1))
            resp = self._read35(s, key, address, want=SESS_KEY_NEG_RESP)
            if len(resp) < 48 or not hmac.compare_digest(
                    resp[16:48], hmac.new(key, local, hashlib.sha256).digest()):
                raise wire.Unanswered(
                    f"{address} answered the 3.5 handshake with a proof this local key does not "
                    f"make: the key is wrong. It is per device, and re-issued when the device is "
                    f"added again in the Tuya app.")
            remote = resp[:16]
            s.sendall(frame35(key, SESS_KEY_NEG_FINISH,
                              hmac.new(key, remote, hashlib.sha256).digest(), seq=2))
            skey = session_key(key, local, remote)
            s.sendall(frame35(skey, ncmd, body, seq=3))
            code, payload = self._answer35(s, skey, address, ncmd)
        except TimeoutError as e:
            raise wire.Unanswered(f"{address}:{PORT} accepted the connection and did not "
                                  f"reply in {timeout}s") from e
        except ConnectionResetError as e:
            raise wire.Unanswered(
                f"{address}:{PORT} closed the 3.5 exchange: this protocol version or this key "
                f"is not the device's") from e
        except OSError as e:
            raise wire.Unanswered(f"{address}:{PORT}: {e}") from e
        finally:
            s.close()
        if code:
            raise wire.Unanswered(f"{address} refused: return code {code}")
        if not payload:
            return {}
        try:
            got = json.loads(payload.decode())
        except ValueError as e:
            raise wire.Unanswered(f"{address} answered something that is not JSON") from e
        if isinstance(got.get("data"), dict) and "dps" in got["data"]:
            got = {"dps": got["data"]["dps"]}
        return got

    def _read35(self, s: socket.socket, key: bytes | str, address: str, want: int) -> bytes:
        """Frames until one of command `want`; its plaintext."""
        buf = b""
        while True:
            chunk = s.recv(4096)
            if not chunk:
                raise ConnectionResetError("closed")
            buf += chunk
            for cmd, _code, plain in unframe35(key, buf):
                if cmd == want:
                    return plain

    def _answer35(self, s: socket.socket, skey: bytes, address: str, ncmd: int) -> tuple[int, bytes]:
        """The answer to a 3.5 command: a query's is the frame carrying its payload; a control's
        ack may come alone, before a STATUS push — the ack is the answer (the read-back
        verifies)."""
        buf = b""
        while True:
            chunk = s.recv(4096)
            if not chunk:
                raise ConnectionResetError("closed")
            buf += chunk
            for cmd, code, plain in unframe35(skey, buf):
                if code:
                    return code, plain
                if ncmd == CONTROL_NEW and cmd == CONTROL_NEW:
                    return code, b""
                if ncmd == DP_QUERY_NEW and plain:
                    return code, plain


def new(recorder: typing.Any = None) -> 'TuyaWire':
    return TuyaWire(recorder)
