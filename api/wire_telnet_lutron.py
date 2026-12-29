"""The Lutron RadioRA 2 wire kind, `wire: telnet-lutron` — line-oriented telnet on port 23
.

A login prompt followed by a command stream, and the processor emits UNSOLICITED lines whenever
anything in the house changes — including a hand at a keypad. Lutron does not frame its replies,
so this module records at the socket, never at a driver's needle: a connection opened per exchange
is one unit, an ordered list of (sent, received) segments, `received` being everything that
arrived between one send and the next or the close; its key is the sequence of substituted sends.
The login is three segments before the first query.

The driver (`lutron.py`) says what to send and what to read up to; this module owns the socket,
the login and every encoding of the credential.
"""
import collections.abc
import json
import re
import socket
import threading
import time
import typing

import wire

import fault_log

went_on_logger = fault_log.went_on_logger

KIND = "telnet-lutron"
SHAPE = "socket"
PORT = 23

# The processor's prompt once authenticated. Everything after it is a reply or an event.
PROMPT = b"GNET> "

# TIMEOUTS PER VERB CLASS, the numbers in force: the login and each read at what the owner
# handed the driver.
TIMEOUTS = {"sign-in": 30, "read": 30, "write": 30, "gateway": 30}
# A read on its own connection is its login and one query; a write is its login and the write.
EXCHANGES = {"read": 1, "write": 1, "gateway": 3}
SIGN_IN_EXCHANGES = 3
# A HELD connection the far end closed — a socket error or the end of the stream — is the kind's
# lost session; a timeout on it is unanswered.
SESSION_LOST = "the held connection's socket error or end of stream"
VOLATILES = ()

# MONITORING IS ENABLED, NOT ASSUMED. The held connection enables output-change reporting
# and the prompt at login, and grades the processor's reply against these. The type numbers are
# Lutron's integration protocol, document 040249 revision AH, page 12 — kept in the tree as
# api/lutron-integration-protocol-monitoring.txt: Zone Monitoring is type 5 ("if enabled, zone
# levels will be reported, i.e. dimmer, shade, contact closure output level"), Prompt State is
# type 12, and Enable is action number 1.
MONITORING_ZONE = 5
MONITORING_PROMPT = 12
MONITORING_ENABLE = 1
MONITORING = (MONITORING_ZONE, MONITORING_PROMPT)


class OpenRefused(wire.Unanswered):
    """The processor refused the connection's open — an act's signal to ride the held one."""


class MonitoringDisagrees(wire.WireFailure):
    """The processor's reply to the monitoring command disagrees with the protocol's constant:
    the reach's red by name."""

    cost = "lutron-monitoring"


class Connection:
    """One telnet connection: the login, then sends, each segment kept for the recording."""

    def __init__(self, wire_: 'LutronWire', address: str, user: str, password: str) -> None:
        self.wire = wire_
        self.address = address
        self.segments: list[typing.Any] = []               # [sent, received]
        self.sock = None
        self.wire.secrets.add(user, "{user}")
        self.wire.secrets.add(password, "{password}")
        timeout = TIMEOUTS["sign-in"]
        try:
            self.sock = socket.create_connection((address, PORT), timeout=timeout)
        except ConnectionRefusedError as e:
            raise OpenRefused(f"{address}:{PORT} refused the connection: {e}") from e
        except OSError as e:
            raise wire.Unanswered(
                f"{address}:{PORT} did not answer: {e}. This is the RadioRA 2 MAIN REPEATER's "
                f"integration port — a Connect Bridge on the same house LAN does not carry "
                f"it.") from e
        self.wire.connections += 1
        try:
            self._segment(None, b"login: ", timeout)
            self.send(user, b"password: ", timeout)  # a prompt — pragma: allowlist secret
            self.send(password, PROMPT, timeout)
        except wire.WireFailure:
            self.close()
            raise wire.Unanswered(
                f"{address} did not accept the integration login. A "
                f"re-programming of the processor can change it.")

    def _open(self) -> socket.socket:
        if self.sock is None:
            raise wire.SessionLost("this side closed the connection")
        return self.sock

    def send(self, line: bytes | str, until: bytes | None = None, timeout: float | None = None) -> bytes:
        """Send one line; with `until`, read up to it and return what arrived."""
        if isinstance(line, str):
            line = line.encode()
        try:
            self._open().sendall(line + b"\r\n")
        except OSError as e:
            raise wire.SessionLost(f"the processor at {self.address} closed the connection: "
                                   f"{e}") from e
        if until is None:
            self.segments.append([line.decode(errors="replace"), ""])
            return b""
        return self._segment(line.decode(errors="replace"), until, timeout)

    def _segment(self, sent: str | None, needle: bytes, timeout: float | None) -> bytes:
        buf = self.read_until(needle, timeout or TIMEOUTS["read"])
        self.segments.append([sent, buf.decode(errors="replace")])
        return buf

    def read_until(self, needle: bytes, timeout: float) -> bytes:
        """Read until `needle` appears. Lutron does not frame its replies: an answer can arrive
        interleaved with unsolicited lines, so the caller matches what it wanted out of the
        whole buffer."""
        sock, buf = self._open(), b""
        sock.settimeout(timeout)
        while needle not in buf:
            try:
                chunk = sock.recv(4096)
            except TimeoutError as e:
                raise wire.Unanswered(f"the processor stopped answering after {timeout}s") from e
            except OSError as e:
                raise wire.SessionLost(f"the processor at {self.address}: {e}") from e
            if not chunk:
                raise wire.SessionLost("the processor closed the connection")
            buf += chunk
        return buf

    def close(self) -> None:
        if self.sock is not None:
            try:
                self.sock.close()
            finally:
                self.sock = None
        rec = self.wire.recorder
        if rec is not None and self.segments:
            s = self.wire.secrets
            sends = [s(x) for x, _ in self.segments if x is not None]
            rec.keep(json.dumps([KIND, sends], separators=(",", ":")),
                     [{"sent": s(a) if a is not None else None, "received": s(b)}
                      for a, b in self.segments])

    def __enter__(self) -> typing.Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


# ── THE HELD CONNECTION ───────────────────────────────────────────────────────────

class HeldConnection:
    """The reach's one connection, held for the process's life.

    ONE READER THREAD OWNS `recv`. It consumes lines as they complete into a stream of its own and
    discards none; an unsolicited `~OUTPUT` is handed to `on_event` the moment it arrives, so an
    event's latency is the processor's, never the polling period. An exchange hands the reader its
    send and the reader's stream position at that send is the MARK: the reply is the first matching
    line after it; every line before it is an event. A read waits for its reply; a write waits for
    none, since the processor answers nothing to a write that changes nothing.

    A socket error or the end of the stream is the session lost; a timeout is unanswered."""

    def __init__(self, wire_: 'LutronWire', address: str, user: str, password: str) -> None:
        self.wire = wire_
        self.address = address
        self.on_event: collections.abc.Callable[..., typing.Any] | None = None             # (output id, level, arrival time) -> None
        self.lines: list[typing.Any] = []                  # (line, arrival time), the stream
        self.cond = threading.Condition()
        self.dead: str | None = None
        self.sends = 0
        login = Connection(wire_, address, user, password)    # the login: one unit of its own
        sock, login.sock = login._open(), None
        self.sock: socket.socket | None = sock
        self._segments = login.segments
        try:
            # THE MONITORING COMMAND, BEFORE THE FIRST QUERY, and its grade against the constant.
            for t in MONITORING:
                self._raw_send(f"#MONITORING,{t},{MONITORING_ENABLE}")
            buf = b""
            for t in MONITORING:
                self._raw_send(f"?MONITORING,{t}")
            want = [f"~MONITORING,{t},{MONITORING_ENABLE}".encode() for t in MONITORING]
            sock.settimeout(TIMEOUTS["sign-in"])
            deadline = time.time() + TIMEOUTS["sign-in"]
            while not all(w in buf for w in want) and time.time() < deadline:
                chunk = sock.recv(4096)
                if not chunk:
                    raise wire.SessionLost("the processor closed the connection at login")
                buf += chunk
                got = re.findall(rb"~MONITORING,(\d+),(\d+)", buf)
                if any(int(a) in MONITORING and int(b) != MONITORING_ENABLE for a, b in got):
                    break
            self._segments.append(["#MONITORING", buf.decode(errors="replace")])
            missing = [w.decode() for w in want if w not in buf]
            if missing:
                raise MonitoringDisagrees(
                    f"the processor at {address} answered the monitoring command without "
                    f"{', '.join(missing)} — the protocol's constants (040249 rev AH p.12) and "
                    f"the processor disagree, and a held connection that is not told of output "
                    f"changes would serve a stale level as live")
        except wire.WireFailure:
            self.close()
            raise
        except OSError as e:
            self.close()
            raise wire.Unanswered(f"the processor at {address} did not answer the monitoring "
                                  f"command: {e}") from e
        rec = wire_.recorder
        if rec is not None:
            s = wire_.secrets
            rec.keep(json.dumps([KIND, "login", [s(x) for x, _ in self._segments if x]],
                                separators=(",", ":")),
                     [{"sent": s(a) if a else None, "received": s(b)} for a, b in self._segments])
        sock.settimeout(None)
        self.reader = threading.Thread(target=self._read, args=(sock,), daemon=True, name="lutron-reader")
        self.reader.start()

    def _raw_send(self, line: str) -> None:
        sock = self.sock
        if sock is None:
            raise OSError("this side closed the connection")
        sock.sendall(line.encode() + b"\r\n")

    def _read(self, sock: socket.socket) -> None:
        buf = b""
        while True:
            try:
                chunk = sock.recv(4096)
            except OSError as e:
                return self._die(f"the processor at {self.address}: {e}")
            if not chunk:
                return self._die("the processor closed the connection")
            buf += chunk
            *done, buf = buf.split(b"\n")
            for raw in done:
                line = raw.decode(errors="replace").replace("GNET> ", "").strip()
                if not line:
                    continue
                at = time.time()
                with self.cond:
                    self.lines.append((line, at))
                    self.cond.notify_all()
                m = re.search(r"~OUTPUT,(\d+),1,([0-9.]+)", line)
                if m and self.on_event is not None:
                    try:
                        self.on_event(int(m.group(1)), float(m.group(2)), at)
                    except Exception:   # never the reader
                        went_on_logger.exception("wire_telnet_lutron: read")

    def _die(self, why: str) -> None:
        with self.cond:
            self.dead = self.dead or why
            self.cond.notify_all()

    def expired(self) -> bool:
        return self.dead is not None

    def query(self, line: str, pattern: str, cls: str = "read") -> re.Match[str]:
        """Send `line`; the first line after its mark matching `pattern` (a regex), as a match."""
        timeout = TIMEOUTS[cls]
        with self.cond:
            if self.dead:
                raise wire.SessionLost(self.dead)
            mark = len(self.lines)
        try:
            self._raw_send(line)
        except OSError as e:
            self._die(f"the processor at {self.address}: {e}")
            raise wire.SessionLost(self.dead) from e
        self.sends += 1
        deadline = time.time() + timeout
        with self.cond:
            while True:
                for got, _at in self.lines[mark:]:
                    m = re.search(pattern, got)
                    if m:
                        self._record(line, got)
                        return m
                if self.dead:
                    raise wire.SessionLost(self.dead)
                left = deadline - time.time()
                if left <= 0:
                    # A QUERY UNANSWERED ON THE HELD CONNECTION IS THE CONNECTION LOST. The
                    # processor answers every `?` it is sent, so silence here is a connection
                    # with no processor behind it: the repeater rebooted (its power is a plug's)
                    # and the socket was left half open, with no RST and no end of
                    # stream. Kept as only `unanswered`, every cycle asked again into the same
                    # dead socket and the reach served one level, held past its age.
                    self.dead = (f"the processor did not answer {line!r} in {timeout}s on the "
                                 f"held connection")
                    self.cond.notify_all()
                    raise wire.SessionLost(self.dead)
                self.cond.wait(left)

    def send(self, line: str) -> None:
        """A write on the held connection: sent, and nothing waited for."""
        with self.cond:
            if self.dead:
                raise wire.SessionLost(self.dead)
        try:
            self._raw_send(line)
        except OSError as e:
            self._die(f"the processor at {self.address}: {e}")
            raise wire.SessionLost(self.dead) from e
        self.sends += 1
        self._record(line, None)

    def _record(self, sent: str, received: str | None) -> None:
        rec = self.wire.recorder
        if rec is not None:
            s = self.wire.secrets
            rec.keep(json.dumps([KIND, [s(sent)]], separators=(",", ":")),
                     [{"sent": s(sent), "received": s(received) if received else ""}])

    def close(self) -> None:
        self._die("this side closed the connection")
        s, self.sock = getattr(self, "sock", None), None
        if s is not None:
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass   # the other end closed first
            s.close()


class LutronWire:
    def __init__(self, recorder: 'wire.Recorder | None' = None) -> None:
        self.recorder = recorder
        self.secrets = wire.Secrets()
        self.connections = 0

    def connect(self, address: str, user: str, password: str) -> 'Connection':
        return Connection(self, address, user, password)

    def hold(self, address: str, user: str, password: str) -> 'HeldConnection':
        return HeldConnection(self, address, user, password)

    def close(self) -> None:
        pass


def new(recorder: 'wire.Recorder | None' = None) -> 'LutronWire':
    return LutronWire(recorder)
