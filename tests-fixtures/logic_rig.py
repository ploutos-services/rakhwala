"""The device-layer half the suite constructs for the logic's proofs.

Two stand-ins, each a real HTTP server on the loopback, so the logic is exercised through its own
door client and its own ledger client and nothing of theirs is patched:

    StubDoor    an instance's door, split by verb as the logic's is: keyless
                `state()`, the health body (for an act's ceiling) and the partial pair at a loopback
                port; `POST /v1/act` and `GET /actuator/health` at a unix socket. Readings and act
                answers are the test's to set; every request is counted, with the listener it
                arrived at, and every act body kept. `refuse_peer` makes the socket write its
                named refusal before reading the header; `close_unanswered` closes it unanswered.
    StubStore   khajana's stand-in (khajana_stub.py), and switches that take it down.

Nothing in the application imports this.

    import logic_rig
    door = logic_rig.StubDoor(); door.env()        # RAKHWALA_API_BIND, RAKHWALA_API_SOCKET
    store = logic_rig.StubStore(); store.env()     # KHAJANA_URL, the three keys, the world
"""
import datetime
import http.server
import json
import os
import socket
import socketserver
import tempfile
import pathlib
import sys
import threading

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import khajana_stub   # noqa: E402



def now_iso(offset=0.0):
    return (datetime.datetime.now(datetime.timezone.utc)
            + datetime.timedelta(seconds=offset)).isoformat(timespec="seconds")


def cell(value, age=0.0, source="suite", max_age=900):
    """One held cell: (value, as_of, source) and the type's max age."""
    return {"value": value, "as_of": now_iso(-age), "source": source, "max_age_seconds": max_age}


def absent(source, max_age=900):
    return {"value": None, "as_of": None, "source": source, "max_age_seconds": max_age}


class _Server:
    def __init__(self, handler):
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.srv.rig = self
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.port = self.srv.server_port

    def stop(self):
        self.srv.shutdown()
        self.srv.server_close()


class _UnixHTTPServer(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True


def socket_path(tag="door"):
    """A unix socket path short enough for the kernel's bound."""
    return os.path.join(tempfile.gettempdir(), f"rk-{tag}-{os.getpid()}-{id(object())}.sock")


class _Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body):
        raw = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _body(self):
        n = int(self.headers.get("content-length") or 0)
        return json.loads(self.rfile.read(n).decode() or "{}") if n else {}


# ── the door ────────────────────────────────────────────────────────────────────────────────────

class _DoorHandler(_Handler):
    def do_GET(self):                                            # noqa: N802
        rig = self.server.rig
        path = self.path.split("?")[0]
        rig.requests.append(("GET", path))
        if rig.down:
            return self._send(503, {"detail": "suite: the door is down"})
        if path == "/v1/state":
            rig.counts["state"] += 1
            if rig.state_down:
                return self._send(503, {"detail": "suite: state() is down"})
            return self._send(200, {"readings": rig.readings, "lost": rig.lost})
        if path == "/actuator/health":
            rig.counts["health"] += 1
            return self._send(200, rig.health)
        if path == "/v1/register/partial":
            rig.counts["partial"] += 1
            return self._send(200, {"devices": rig.devices, "lost": rig.lost})
        return self._send(404, {"detail": "suite: no such door"})

    def do_POST(self):                                           # noqa: N802
        return self._send(404, {"detail": "suite: an act is the socket's"})


REFUSAL = (b"HTTP/1.1 403 not-admitted\r\ncontent-type: application/json\r\n"
           b"content-length: 2\r\nconnection: close\r\n\r\n{}")


class _SocketHandler(_Handler):
    """The identity socket's half: acts, and the check's one health read."""

    def address_string(self):
        return "unix"

    def handle(self):
        rig = self.server.rig
        if rig.refuse_peer:
            rig.requests.append(("SOCKET", "refused"))
            self.request.sendall(REFUSAL)
            self.request.shutdown(socket.SHUT_WR)
            return
        if rig.close_unanswered:
            rig.requests.append(("SOCKET", "closed"))
            return
        super().handle()

    def do_GET(self):                                            # noqa: N802
        rig = self.server.rig
        path = self.path.split("?")[0]
        rig.requests.append(("SOCKET GET", path))
        if path == "/actuator/health":
            rig.counts["socket_health"] += 1
            return self._send(200, rig.health)
        return self._send(404, {"detail": "suite: the socket serves acts and health"})

    def do_POST(self):                                           # noqa: N802
        rig = self.server.rig
        rig.requests.append(("POST", self.path))
        if self.path != "/v1/act":
            return self._send(404, {"detail": "no"})
        body = self._body()
        rig.acts.append({"body": body, "headers": sorted(k.lower() for k in self.headers.keys()),
                         "identity": self.headers.get("X-Client-Identity")})
        key, verb = body.get("key"), body.get("verb")
        got = rig.answer(key, verb, body)
        if isinstance(got, tuple):                               # (409, reason): a refusal
            code, reason = got
            if reason is None:                                   # an answer naming none
                return self._send(code, {"detail": [{"msg": "suite: unprocessable"}]})
            return self._send(code, {"detail": {"accepted": False, "reason": reason,
                                                "detail": f"suite: {reason}"}})
        return self._send(200, got)


class StubDoor(_Server):
    """An instance's door. `readings` is keyless state's answer; `script` maps (key, verb) to a
    list of answers taken in order — an outcome dict, or (409, reason) for a refusal."""

    def __init__(self):
        self.readings = {}
        self.lost = []
        self.devices = []
        self.health = {"status": "UP", "reaches": []}
        self.script = {}
        self.acts = []
        self.requests = []
        self.counts = {"state": 0, "health": 0, "partial": 0, "socket_health": 0}
        self.down = False
        self.state_down = False
        self.refuse_peer = False
        self.close_unanswered = False
        self.on_act = None
        self.ledger_seq = 0
        super().__init__(_DoorHandler)
        self.path = socket_path()
        self.usrv = _UnixHTTPServer(self.path, _SocketHandler)
        self.usrv.rig = self
        threading.Thread(target=self.usrv.serve_forever, daemon=True).start()

    def env(self):
        os.environ["RAKHWALA_API_BIND"] = f"127.0.0.1:{self.port}"
        os.environ["RAKHWALA_API_SOCKET"] = self.path
        return self

    def stop(self):
        super().stop()
        self.usrv.shutdown()
        self.usrv.server_close()
        try:
            os.unlink(self.path)
        except OSError:
            pass

    def answer(self, key, verb, body):
        if self.on_act is not None:
            got = self.on_act(key, verb, body)
            if got is not None:
                return got
        queue = self.script.get((key, verb))
        if queue:
            got = queue.pop(0) if len(queue) > 1 else queue[0]
        else:
            got = {"accepted": True, "verified": True}
        if isinstance(got, tuple):
            return got
        self.ledger_seq += 1
        return dict({"key": key, "verb": verb, "params": body.get("params"), "reason": None,
                     "verify_error": None, "state": None,
                     "ledger_ref": f"suite-ref-{self.ledger_seq}"}, **got)

    def acted(self, key=None, verb=None):
        return [a["body"] for a in self.acts if (key is None or a["body"].get("key") == key)
                and (verb is None or a["body"].get("verb") == verb)]


# ── the store ───────────────────────────────────────────────────────────────────────────────────

class _Rows:
    """What the store holds: `rows(table)`, and `rows.clear()` for the next proof."""

    def __init__(self, store):
        self._store = store

    def __call__(self, table):
        return khajana_stub.Khajana.rows(self._store, table)

    def clear(self):
        self._store.things.clear()
        self._store.held.clear()


class StubStore(khajana_stub.Khajana):
    """khajana's stand-in, with the logic's rows at hand. `writes_down` refuses the saves while the
    gets are served."""

    def __init__(self):
        self.rows = _Rows(self)
        super().__init__()

    def decisions(self, rule=None, subject=None):
        """The decision rows as they were sent: `on`, `readings` and `emitted` are objects."""
        rows = [{**r, **{c: t["thing"].get(c) for c in ("on", "readings", "emitted")}}
                for r, t in zip(self.rows("ha_decision_ledger"), self._now("decision_ledger"))]
        return sorted((r for r in rows if (rule is None or r.get("rule") == rule)
                       and (subject is None or r.get("subject") == subject)),
                      key=lambda r: (str(r.get("at")), int(r.get("seq") or 0)))

    def rewrite(self, row, **cells):
        """A row a test makes into what an older build left behind."""
        for t in self._now("decision_ledger"):
            if khajana_stub.keep.row_of("ha_decision_ledger", t["thing"])["at"] == row["at"] \
                    and t["thing"]["seq"] == row["seq"] and t["thing"]["rule"] == row["rule"]:
                t["thing"].update(cells)


def quiet_book(rule, store=None, lines=None):
    """A Book whose journal lines are kept, for a proof that reads them."""
    from logic import memory as m
    said = lines if lines is not None else []
    return m.Book(rule, say=said.append), said
