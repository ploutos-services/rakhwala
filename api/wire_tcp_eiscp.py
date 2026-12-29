"""The eISCP wire kind, `wire: tcp-eiscp` — Onkyo and Integra receivers on TCP 60128, no credential.

A CONNECTION PER EXCHANGE (`session: per-exchange`): the lines a driver hands over go out one at a time, each
read to its own answer, then the close. A packet is a 16-byte header (`ISCP`, the header's length, the data's
length, version 1) and `!1<command><value>` with a carriage return.

THE RECEIVER SPEAKS UNASKED: it announces what it plays on connect and between answers. An answer is the
message that carries the asked line's own three letters; every other message is passed over.

A LINE IT DOES NOT KNOW GETS NO ANSWER, so a line with no answer in its time is `None`, not a failure: the
driver says what silence means.
"""
import json
import socket
import struct
import time
import typing

import wire

KIND = "tcp-eiscp"
SHAPE = "socket"
PORT = 60128

TIMEOUTS = {"read": 3, "write": 3}
EXCHANGES = {"read": 8, "write": 2}
SIGN_IN_EXCHANGES = 0
SESSION_LOST = None
VOLATILES = ()

HEADER = 16
LONGEST = 1 << 20


def packet(line: str) -> bytes:
    data = b"!1" + line.encode("ascii") + b"\r"
    return b"ISCP" + struct.pack(">II", HEADER, len(data)) + b"\x01\x00\x00\x00" + data


def unpack(buf: bytes) -> tuple[list[str], bytes]:
    """(the messages in `buf`, the rest that is not a whole packet yet)."""
    out = []
    while len(buf) >= HEADER:
        if buf[:4] != b"ISCP":
            raise ValueError("it does not start with ISCP")
        head, size = struct.unpack(">II", buf[4:12])
        if head < HEADER or size > LONGEST:
            raise ValueError(f"a header of {head} bytes and {size} bytes of data")
        if len(buf) < head + size:
            break
        text = buf[head:head + size].decode("utf-8", "replace").strip("\r\n\x1a\x00")
        buf = buf[head + size:]
        if text.startswith("!1"):
            out.append(text[2:])
    return out, buf


class EiscpWire:
    def __init__(self, recorder: 'wire.Recorder | None' = None) -> None:
        self.recorder = recorder
        self.secrets = wire.Secrets()
        self.sent: list[typing.Any] = []
        self.connections = 0

    def close(self) -> None:
        pass

    def ask(self, cls: str, host: str, lines: tuple[typing.Any, ...], port: int | None = None) -> dict[str, typing.Any]:
        """One connection: each line sent and read to its answer. Returns {line: answer}, the answer without
        its three letters, or None where the receiver stayed silent."""
        timeout = TIMEOUTS[cls]
        port = int(port or PORT)
        self.sent.append((cls, host, port, tuple(lines)))
        try:
            s = socket.create_connection((host, port), timeout=timeout)
        except OSError as e:
            raise wire.Unanswered(f"the receiver at {host}:{port} did not answer: {e}") from e
        self.connections += 1
        got, buf = {}, b""
        try:
            for line in lines:
                s.sendall(packet(line))
                got[line], buf = self._answer(s, buf, line[:3], timeout)
        except ValueError as e:
            raise wire.Unanswered(f"{host}:{port} answered something that is not eISCP: {e}") from e
        except OSError as e:
            raise wire.Unanswered(f"the receiver at {host}:{port} dropped the connection: {e}") from e
        finally:
            s.close()
        if self.recorder is not None:
            self.recorder.keep(json.dumps([KIND, list(lines)], separators=(",", ":")),
                               [{"sent": k, "received": v} for k, v in got.items()])
        return got

    @staticmethod
    def _answer(s: socket.socket, buf: bytes, letters: str, timeout: float) -> tuple[str | None, bytes]:
        ends = time.monotonic() + timeout
        while True:
            messages, buf = unpack(buf)
            mine = [m[3:] for m in messages if m[:3] == letters]
            if mine:
                return mine[-1], buf
            left = ends - time.monotonic()
            if left <= 0:
                return None, buf
            s.settimeout(left)
            try:
                chunk = s.recv(65536)
            except TimeoutError:   # the time is over: what came is given
                return None, buf
            if not chunk:
                raise OSError("closed by the receiver")
            buf += chunk


def new(recorder: 'wire.Recorder | None' = None) -> 'EiscpWire':
    return EiscpWire(recorder)
