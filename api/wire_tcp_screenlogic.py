"""The ScreenLogic wire kind, `wire: tcp-screenlogic` — the Pentair pool adapter's binary protocol on
port 80.

THIS IS NOT A WEB SERVER AND CURL PROVES NOTHING AGAINST IT. Port 80 on the adapter carries
Pentair's own length-prefixed message protocol. The exchange, in order, and every step is required:

    TCP connect to :80
    send  b"CONNECTSERVERHOST\\r\\n\\r\\n"   the literal preamble; nothing answers without it
    send  msgCode 14, empty                ChallengeQuery
    recv  msgCode 15                       the adapter's own MAC as a length-prefixed string
    send  msgCode 27, the login block      LocalLogin
    recv  msgCode 28                       16 zero bytes; that IS the success reply

Framing is `<HHI`: sender, message code, payload length — little-endian, then the payload.

ONE HELD CONNECTION PER REACH. The adapter is single-minded about clients and reads its replies
in order, so the reach IS this connection — and since a late reply would answer the next
ask, EVERY socket error and every timeout on it is the kind's lost session. A held
connection's recording unit is the segment: one message and its reply, keyed by the message sent;
the login's segments are one unit of their own.

THE LOGIN IS THEATRE. The password field is sixteen bytes and a LOCAL connection is not checked
against it — these constants are a handshake every ScreenLogic client sends, not a credential.
"""
import json
import socket
import struct
import typing

import wire

KIND = "tcp-screenlogic"
SHAPE = "socket"
PORT = 80
PREAMBLE = b"CONNECTSERVERHOST\r\n\r\n"

CHALLENGE, CHALLENGE_REPLY = 14, 15
LOGIN, LOGIN_REPLY = 27, 28
ERROR_BAD_PARAMETER = 31
# How many messages of another code an ask reads past before its reply: the adapter's own
# unasked messages, and a late reply to an ask before.
STRAYS_READ_PAST = 4

# The login block's constants: a handshake, not configuration and not a credential.
SCHEMA, CONNECTION_TYPE, CLIENT, PASSWORD, PROC_ID = 348, 0, "Android", "0000000000000000", 2
CONSTANTS = ("SCHEMA", "CONNECTION_TYPE", "CLIENT", "PASSWORD", "PROC_ID")

# TIMEOUTS PER VERB CLASS, the numbers in force: the dispatch raised every call to 20 s and
# the owner handed 30.
TIMEOUTS = {"sign-in": 30, "read": 30, "write": 30}
# A state read is three messages on the held connection (config, status, pump); the identity read
# one; the login two (the challenge and the LocalLogin). A write is at most three: the config (the
# circuit names or the set-point ranges), the write, and the status read back.
EXCHANGES = {"read": 3, "write": 3}
SIGN_IN_EXCHANGES = 2
SESSION_LOST = ("every socket error, every timeout and every reply of another code on the held "
                "connection")
VOLATILES = ()


class Refused(Exception):
    """The adapter answered its bad-parameter code to a message — an absence, not a fault."""


def string(text: str) -> bytes:
    raw = text.encode()
    return struct.pack("<I", len(raw)) + raw + b"\x00" * ((-len(raw)) % 4)


def text(buf: bytes, off: int) -> tuple[str, int]:
    if off + 4 > len(buf):
        raise wire.Unanswered(f"the message ended at {len(buf)} bytes with a string wanted at "
                              f"{off}")
    n = struct.unpack_from("<i", buf, off)[0]
    off += 4
    if n < 0 or off + n > len(buf):
        raise wire.Unanswered(f"a string at offset {off} claims {n} bytes and the message holds "
                              f"{len(buf) - off}")
    return buf[off:off + n].decode(errors="replace"), off + n + ((-n) % 4)


class Session:
    """One LocalLogin connection. The owner's reach holds one for its life; a process that holds no
    reach opens one per read and closes it."""

    Refused = Refused

    def __init__(self, address: str, recorder: 'wire.Recorder | None' = None, secrets: typing.Any = None) -> None:
        self.address, self.sock, self.recorder = address, None, recorder
        self.secrets = secrets or wire.Secrets()
        self.mac = None
        self._pentair_version: dict[str, str | None] | None = None   # the adapter's, asked once
        self.messages = 0
        try:
            self.sock = socket.create_connection((address, PORT), timeout=TIMEOUTS["sign-in"])
            self.sock.settimeout(TIMEOUTS["sign-in"])
            self.sock.sendall(PREAMBLE)
            got = self._ask(CHALLENGE, b"", CHALLENGE_REPLY, login=True)
            self.mac, _ = text(got, 0)
            self._ask(LOGIN, (struct.pack("<II", SCHEMA, CONNECTION_TYPE)
                              + string(CLIENT) + string(PASSWORD)
                              + struct.pack("<I", PROC_ID)), LOGIN_REPLY, login=True)
        except (OSError, TimeoutError, struct.error, wire.WireFailure) as e:
            self.close()
            raise wire.Unanswered(
                f"{address}:{PORT} did not complete the ScreenLogic handshake: {e}. That port "
                f"carries Pentair's binary protocol and no credential is involved — an adapter "
                f"that does not answer is a network or a lease problem, never an authentication "
                f"one.") from e
        self.sock.settimeout(TIMEOUTS["read"])

    def close(self) -> None:
        if self.sock is not None:
            try:
                self.sock.close()
            finally:
                self.sock = None

    def ask(self, code: int, payload: bytes, expect: int) -> bytes:
        """One message and its reply on the held connection. A socket error or a timeout is the
        session lost: the adapter answers in order and a late reply would answer the next ask.

        MORE MESSAGES OF ANOTHER CODE THAN THE BOUND IS THE SAME LOSS, for the same reason: the
        connection is out of step, and every ask after it would be answered by the one before.
        An adapter has answered every config ask with a version reply (8121) on one held
        connection. The bad-parameter refusal is an
        answer, and keeps it."""
        try:
            return self._ask(code, payload, expect)
        except (OSError, TimeoutError, struct.error) as e:
            self.close()
            raise wire.SessionLost(f"message {code} to {self.address} failed: {e}") from e
        except wire.Unanswered as e:
            self.close()
            raise wire.SessionLost(f"message {code} to {self.address} is out of step: {e} — "
                                   f"the held connection is dropped") from e

    def _ask(self, code: int, payload: bytes, expect: int, login: bool = False) -> bytes:
        if self.sock is None:
            raise OSError("this side closed the connection")
        self.sock.sendall(struct.pack("<HHI", 0, code, len(payload)) + payload)
        self.messages += 1
        strays: list = []
        # THE ADAPTER SPEAKS UNASKED: on one adapter a fresh
        # connection's first ask met a 4-byte message 9806 before its reply. A
        # message of another code is read past, up to STRAYS_READ_PAST of them, and the reply is
        # the next message of the code asked for; past the bound the connection is out of step.
        while True:
            _, got, length = struct.unpack("<HHI", self._recv_exact(8))
            body = self._recv_exact(length) if length else b""
            if got == expect or got == ERROR_BAD_PARAMETER or len(strays) >= STRAYS_READ_PAST:
                break
            strays.append(got)
        if self.recorder is not None:
            key = [KIND, ["login"] if login else [code, payload.hex()]]
            self.recorder.keep(json.dumps(key, separators=(",", ":")),
                               [{"sent": [code, payload.hex()], "received": [got, body.hex()]}])
        if got == expect:
            return body
        if got == ERROR_BAD_PARAMETER:
            raise Refused(f"the controller refused message {code} as a bad parameter (it "
                          f"answered {ERROR_BAD_PARAMETER}) — most often an index for equipment "
                          f"that is not fitted")
        raise wire.Unanswered(f"asked {code} for a {expect} and the controller answered "
                              f"{strays + [got]} — {len(strays) + 1} messages of other codes")

    def _recv_exact(self, n: int) -> bytes:
        sock, out = self.sock, b""
        while len(out) < n:
            chunk = sock.recv(n - len(out)) if sock is not None else b""
            if not chunk:
                raise OSError("the controller closed the connection mid-message")
            out += chunk
        return out


def connect(address: str, recorder: 'wire.Recorder | None' = None) -> 'Session':
    """THE ADAPTER'S ONE LocalLogin CONNECTION, created and held by the reach."""
    return Session(address, recorder)
