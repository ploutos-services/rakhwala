"""The WattBox wire kind, `wire: telnet-wattbox` — the WB-800-IPVM-12 in front of a UPS, telnet
on port 23.

THE BOX SERVES ONE TELNET SESSION AT A TIME, so a connection per exchange: the login conversation
(`Username:`, `Password:`, `Successfully Logged In` — three segments before the first query), one
`?UPSStatus`, and `!Exit` ALWAYS — on the failure path too. A session left open is one the box will
not free, and every later read then fails on a box that is perfectly healthy, which grades the UPS
behind it BAD while it is full.

A SILENT BOX IS BUSY, NOT DARK. When its one session is held elsewhere the box completes the TCP
handshake and then says nothing; a reader that plunges on sends credentials into a socket nobody
reads and gets a reset — the same sentence a dead box produces. Measured: ping in 2 ms, TCP 23
accepted, no byte. So no banner is `Busy`, unanswered by name, and the
password is never sent to something that is not the login prompt.

AN OUTLET COMMAND IS A CONVERSATION ON ONE SESSION (`converse`): the driver reads the outlet list,
decides, and only then yields the `!OutletSet` line; a refusal of its own still ends in `!Exit`.

The wire owns the socket and every encoding of the credential; the driver (`wattbox.py`) parses.
"""
import collections.abc
import json
import socket
import typing

import wire

KIND = "telnet-wattbox"
SHAPE = "socket"
PORT = 23

TIMEOUTS = {"sign-in": 12, "read": 12, "write": 12}
# A read on its own connection is its login and one `?UPSStatus`, or for the outlets `?OutletName`
# and `?OutletStatus`; an outlet command reads `?OutletStatus` and sends one `!OutletSet`.
EXCHANGES = {"read": 2, "write": {"read": 1, "write": 1}}
SIGN_IN_EXCHANGES = 3
SESSION_LOST = None
VOLATILES = ()


class Busy(wire.Unanswered):
    """The box accepted the connection and sent no login prompt — its one session is held."""


class WattBoxWire:
    def __init__(self, recorder: 'wire.Recorder | None' = None) -> None:
        self.recorder = recorder
        self.secrets = wire.Secrets()
        self.sent: list[typing.Any] = []
        self.connections = 0
        self.exits = 0

    def close(self) -> None:
        pass

    def query(self, cls: str, host: str, user: str, password: str, line: str) -> str:
        """One connection: the login, one query line, the reply line; `!Exit` on every exit."""
        def one() -> collections.abc.Iterator[str]:
            return (yield line)
        return self.converse(cls, host, user, password, one())

    def converse(self, cls: str, host: str, user: str, password: str, talk: typing.Any) -> typing.Any:
        """One connection: the login, then the driver's conversation — `talk` is a generator that
        yields each line to send, is sent each reply line, and returns the result — and `!Exit`
        on every exit, a driver's own refusal mid-conversation included. A command line is sent
        only when the driver's generator yields it, after the replies it has read."""
        self.secrets.add(user, "{user}")
        self.secrets.add(password, "{password}")
        timeout = TIMEOUTS["sign-in"]
        try:
            s = socket.create_connection((host, PORT), timeout=timeout)
        except OSError as e:
            raise wire.Unanswered(f"the WattBox at {host}:{PORT} did not answer: {e}") from e
        self.connections += 1
        segments = []
        got = b""

        def until(marker: bytes, limit: int = 4096) -> bytes:
            nonlocal got
            while marker not in got and len(got) < limit:
                b = s.recv(1024)
                if not b:
                    break
                got += b
            return got

        def send(text: str, wire_text: str | None = None) -> None:
            segments.append([self.secrets(text), None])
            s.sendall((wire_text if wire_text is not None else text).encode() + b"\n")

        try:
            s.settimeout(timeout)
            try:
                banner = until(b"sername")
            except TimeoutError:   # no prompt came: what did is recorded
                banner = got
            segments.append(["", banner.decode("utf-8", "replace")])
            if b"sername" not in banner:
                raise Busy(f"{host}:{PORT} accepted the connection and sent no login prompt within "
                           f"{timeout}s. The WB-800 serves one telnet session at a time, so this "
                           f"is a session held open elsewhere — not an unreachable box. It frees "
                           f"itself on the box's own idle timeout.")
            got = b""
            send("{user}", user)
            segments[-1][1] = until(b"assword").decode("utf-8", "replace")
            got = b""
            send("{password}", password)
            segments[-1][1] = until(b"Successfully Logged In").decode("utf-8", "replace")
            s.settimeout(TIMEOUTS[cls])
            line = next(talk)
            while True:
                got = b""
                send(line)
                until(b"\n")
                reply = got.decode("utf-8", "replace").strip()
                segments[-1][1] = reply
                try:
                    line = talk.send(reply)
                except StopIteration as done:
                    return done.value
        except (TimeoutError, OSError) as e:
            raise wire.Unanswered(f"the WattBox at {host}:{PORT} stopped answering mid-session: "
                                  f"{e}") from e
        finally:
            # ALWAYS, the failure path included. Suppressed: a box that has already reset the
            # connection cannot be told goodbye, and failing to say it must not replace the error.
            try:
                s.sendall(b"!Exit\n")
                self.exits += 1
            except OSError:
                pass   # the box closed first, and this must not replace the error
            s.close()
            if self.recorder is not None and segments:
                sends = [seg[0] for seg in segments]
                self.recorder.keep(json.dumps([KIND, sends + ["!Exit"]], separators=(",", ":")),
                                   [{"sent": a, "received": self.secrets(b or "")}
                                    for a, b in segments] + [{"sent": "!Exit", "received": ""}])


def new(recorder: 'wire.Recorder | None' = None) -> 'WattBoxWire':
    return WattBoxWire(recorder)
