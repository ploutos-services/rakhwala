"""The NUT wire kind, `wire: tcp-nut` — the upsd for each home's UPS, NUT's own line protocol on
TCP 3493.

A CONNECTION PER EXCHANGE (`session: per-exchange`): one `LIST VAR <ups>`, the reply read up to the
protocol's own terminator, then `LOGOUT`, then the close. `LIST VAR` needs no login on a default
upsd — the read-only user in upsd.users is for upsmon, which this is not — so a read is
credential-free; where the daemon sits is the route's `auth_env` need, `host[:port]`, handed in.

A COMMAND IS ITS OWN CONNECTION too: `USERNAME`, `PASSWORD`, one `INSTCMD`, `LOGOUT` (`command`),
each line answered by one `OK` or `ERR` line. The login is a write's alone — a read sends none — and
the wire substitutes it in what it returns and records.

NOT SHELLED OUT TO `upsc`: that binary is installed where somebody happened to install it, and the
owner must run wherever it is placed. The driver (`nut.py`) parses; this module owns the socket.
"""
import json
import socket
import typing

import wire

KIND = "tcp-nut"
SHAPE = "socket"
PORT = 3493

# TIMEOUTS PER VERB CLASS, the numbers in force: the read at what `ups` used.
TIMEOUTS = {"read": 10, "write": 10}
# A command is three lines, each answered: USERNAME, PASSWORD, INSTCMD.
EXCHANGES = {"read": 1, "write": 3}
SIGN_IN_EXCHANGES = 0
SESSION_LOST = None
VOLATILES = ()


def one_line(text: str) -> str:
    """The line as it is; one that would be read as two commands is not sent."""
    if any(ord(c) < 32 or ord(c) == 127 for c in text):
        raise wire.Unanswered("a line for upsd holds a control character, so nothing was sent")
    return text


class NutWire:
    def __init__(self, recorder: 'wire.Recorder | None' = None) -> None:
        self.recorder = recorder
        self.secrets = wire.Secrets()
        self.sent: list[typing.Any] = []
        self.connections = 0

    def close(self) -> None:
        pass

    def list_var(self, cls: str, host: str, port: int | None, upsname: str) -> str:
        """One connection: `LIST VAR <ups>`, the reply up to its terminator or an `ERR` line, then
        `LOGOUT` and the close. Returns the reply's text for the driver to parse."""
        timeout = TIMEOUTS[cls]
        port = int(port or PORT)
        send = one_line(f"LIST VAR {upsname}")
        end = f"END LIST VAR {upsname}".encode()
        self.sent.append((cls, host, port, send))
        try:
            s = socket.create_connection((host, port), timeout=timeout)
        except OSError as e:
            raise wire.Unanswered(f"upsd at {host}:{port} did not answer: {e}") from e
        self.connections += 1
        buf = b""
        try:
            s.settimeout(timeout)
            s.sendall(send.encode() + b"\n")
            while end not in buf and b"ERR " not in buf:
                chunk = s.recv(4096)
                if not chunk:
                    break
                buf += chunk
        except (TimeoutError, OSError) as e:
            raise wire.Unanswered(f"upsd at {host}:{port} accepted the connection and did not "
                                  f"finish its reply in {timeout}s") from e
        finally:
            try:
                s.sendall(b"LOGOUT\n")
            except OSError:
                pass   # a goodbye to a server that already left; the answer or its error stands
            s.close()
        text = buf.decode("utf-8", "replace")
        if self.recorder is not None:
            self.recorder.keep(json.dumps([KIND, [send, "LOGOUT"]], separators=(",", ":")),
                               [{"sent": send, "received": text},
                                {"sent": "LOGOUT", "received": ""}])
        return text

    def command(self, cls: str, host: str, port: int | None, user: str, password: str, line: str) -> list[tuple[str, str]]:
        """One connection: `USERNAME`, `PASSWORD`, the command line, each read to its one-line
        answer, then `LOGOUT` and the close. Returns [(sent, answer)] with the login as its
        placeholders; stops at the first line that is not answered `OK`."""
        self.secrets.add(user, "{user}")
        self.secrets.add(password, "{password}")
        timeout = TIMEOUTS[cls]
        port = int(port or PORT)
        # Each line beside the form it is served as: the login only ever as its placeholders.
        lines = [(f"USERNAME {user}", "USERNAME {user}"),
                 (f"PASSWORD {password}", "PASSWORD {password}"), (line, self.secrets(line))]
        for text, _shown in lines:
            one_line(text)
        self.sent.append((cls, host, port, self.secrets(line)))
        try:
            s = socket.create_connection((host, port), timeout=timeout)
        except OSError as e:
            raise wire.Unanswered(f"upsd at {host}:{port} did not answer: {e}") from e
        self.connections += 1
        out, buf = [], b""
        try:
            s.settimeout(timeout)
            for text, shown in lines:
                s.sendall(text.encode() + b"\n")
                while b"\n" not in buf:
                    chunk = s.recv(1024)
                    if not chunk:
                        break
                    buf += chunk
                got, _sep, buf = buf.partition(b"\n")
                answer = got.decode("utf-8", "replace").strip()
                out.append((shown, self.secrets(answer)))
                if not answer.startswith("OK"):
                    break
        except (TimeoutError, OSError) as e:
            raise wire.Unanswered(f"upsd at {host}:{port} accepted the connection and did not "
                                  f"answer the command in {timeout}s") from e
        finally:
            try:
                s.sendall(b"LOGOUT\n")
            except OSError:
                pass   # a goodbye to a server that already left; the answer or its error stands
            s.close()
            if self.recorder is not None and out:
                self.recorder.keep(json.dumps([KIND, [a for a, _ in out] + ["LOGOUT"]],
                                              separators=(",", ":")),
                                   [{"sent": a, "received": b} for a, b in out]
                                   + [{"sent": "LOGOUT", "received": ""}])
        return out


def new(recorder: 'wire.Recorder | None' = None) -> 'NutWire':
    return NutWire(recorder)
