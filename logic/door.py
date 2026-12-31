"""The logic's door client — `state()` and `act()` over HTTP at its own instance's door.

WHAT ASKS FOR A NAME GOES TO THE SOCKET. Keyless `state()`, the partial pair and every act go to the
identity socket at `RAKHWALA_API_SOCKET`, where this process is admitted by its uid and presents
nothing. `/actuator/health` is open and is read at the instance's loopback listener, the address
`RAKHWALA_API_BIND` names. A rule acts BY KEY, and the door resolves the key before its name arm.

THE SOCKET'S REFUSAL OF A PEER IS A WRITTEN ANSWER NAMED `not-admitted`, and it is classed by that
name alone (`refused`, retry `never`). Every transport failure is unanswered, retried on
the clock, under one of two reasons: `owner-not-connected` where the connect itself
failed — a stale socket file, a missing path, a stopped door; nothing was sent — and
`owner-unreachable` for everything after it, a connection closed unanswered as the server's own
restart closes one.

AN ACT'S TIMEOUT IS ITS CEILING: the action's per-reach ceiling as the instance's health body
serves it in the reach's `ceilings`, read at the act. Where none is served — a no-reach instance,
a ceiling `absent` — the client uses the caller's `timeout`, and where the caller passed none it
sets none and the door's own answer bounds it.

THE ANSWER IS AN OUTCOME, never an exception, for everything the door says: a refusal at the door
is `{accepted: false, reason: <its name>, refused: true}`, the socket's refusal is `not-admitted`,
a door that did not answer is `{accepted: false, reason: owner-unreachable, unanswered: true}`
(`owner-not-connected` where it was never connected), and
an HTTP answer naming no refusal (a 422 from an instance mid-restart, a 5xx) is unanswered too.
A read that cannot be served raises `Unreachable` or `Refused`, since there is nothing to decide on.
"""
import collections.abc
import http.client
import json
import os
import socket
import typing
import urllib.error
import urllib.parse
import urllib.request

import fault_log
import request_trace

went_on_logger = fault_log.went_on_logger

# A read of held state is memory at the door — a bound on a dead loopback, not a vendor's.
READ_TIMEOUT_SECONDS = 30

# Every request this client makes, by kind, so a check and the suite can count them.
COUNTS = {"state": 0, "health": 0, "composition": 0, "act": 0, "socket": 0}

# The socket's written refusal of a peer, by its name (listeners.py).
NOT_ADMITTED = "not-admitted"


class NotConfigured(Exception):
    """RAKHWALA_API_BIND or RAKHWALA_API_SOCKET is not handed to this process — the ground's red."""


class Unreachable(Exception):
    """The door did not answer — `owner-unreachable`."""


class NotConnected(Unreachable):
    """The connect to the identity socket failed — nothing was sent (`owner-not-connected`)."""


class Refused(Exception):
    """The door answered and refused; `status`, `reason` and `detail` are its own."""

    def __init__(self, status: int, reason: str, detail: str) -> None:
        super().__init__(f"{status} {reason}: {detail}")
        self.status = status
        self.reason = reason
        self.detail = detail


def base() -> str:
    """The door's URL, from the one need that names the listener. Literal read: an indirect read
    is invisible to the emitter."""
    v = (os.environ.get("RAKHWALA_API_BIND") or "").strip()
    if not v:
        raise NotConfigured("RAKHWALA_API_BIND is not set — the instance's own listener, "
                            "`host:port`, is this rule's door")
    host, sep, port = v.rpartition(":")
    if not sep or not host or not port.isdigit():
        raise NotConfigured(f"RAKHWALA_API_BIND={v!r} is not `host:port`")
    # THE ADDRESS IS THE NEED'S, AS HANDED: the logic holds no address literal of its own.
    return f"http://{host}:{port}"


def socket_path() -> str:
    """The identity socket's path, from its need, as handed. Literal read."""
    v = (os.environ.get("RAKHWALA_API_SOCKET") or "").strip()
    if not v:
        raise NotConfigured("RAKHWALA_API_SOCKET is not set — the instance's identity socket is "
                            "this rule's door for its reads and its acts")
    return v


class _UnixConnection(http.client.HTTPConnection):
    """http.client over AF_UNIX: urllib has no handler for a unix socket."""

    def __init__(self, path: str, timeout: float | None) -> None:
        super().__init__("rakhwala", timeout=timeout)
        self._path = path

    def connect(self) -> None:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        if self.timeout is not None:
            s.settimeout(self.timeout)
        try:
            s.connect(self._path)
        except OSError:
            s.close()
            raise
        self.sock = s


def _at_socket(method: str, path: str, body: bytes | None = None, timeout: float | None = None) -> tuple[int, str, str]:
    """One exchange at the identity socket: (status, reason phrase, raw body); NotConnected where
    the connect failed, Unreachable for every transport failure after it."""
    where = socket_path()
    conn = _UnixConnection(where, timeout)
    headers = request_trace.headers()
    if body is not None:
        headers["Content-Type"] = "application/json"
    try:
        conn.connect()
    except OSError as e:
        conn.close()
        raise NotConnected(f"the identity socket at {where} could not be connected: {e!r}") from e
    try:
        try:
            conn.request(method, path, body=body, headers=headers)
        except (BrokenPipeError, ConnectionResetError):
            # THE SOCKET ANSWERS A REFUSED PEER BEFORE IT READS THE HEADER, so the request may
            # meet a closed write side: the written answer is read all the same.
            if conn.sock is None:
                raise
        r = conn.getresponse()
        raw = r.read().decode(errors="replace")
        return r.status, r.reason, raw
    except (OSError, http.client.HTTPException, ValueError) as e:
        raise Unreachable(f"the identity socket at {where} did not answer: {e!r}") from e
    finally:
        conn.close()


def _detail(raw: bytes | str) -> tuple[str | None, typing.Any]:
    try:
        body = json.loads(raw)
    except ValueError:   # no JSON: the text is the detail
        return None, raw[:300]
    d = body.get("detail", body) if isinstance(body, dict) else body
    if isinstance(d, dict):
        return d.get("reason"), d.get("detail") or d
    return None, d


def _get(path: str, kind: str, timeout: int = READ_TIMEOUT_SECONDS) -> typing.Any:
    COUNTS[kind] += 1
    url = base() + path
    try:
        with urllib.request.urlopen(
                urllib.request.Request(url, method="GET", headers=request_trace.headers()),
                timeout=timeout) as r:
            return json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        reason, detail = _detail(e.read().decode(errors="replace"))
        raise Refused(e.code, reason or f"http-{e.code}", detail) from e
    except (urllib.error.URLError, OSError, TimeoutError, ValueError) as e:
        raise Unreachable(f"the door at {url} did not answer: {e}") from e


def _read(path: str, kind: str, timeout: int = READ_TIMEOUT_SECONDS) -> typing.Any:
    """One read at the identity socket: the parsed body, Refused with the door's own reason, or Unreachable."""
    COUNTS[kind] += 1
    status, phrase, raw = _at_socket("GET", path, timeout=timeout)
    if status != 200:
        reason, detail = _detail(raw)
        raise Refused(status, NOT_ADMITTED if phrase == NOT_ADMITTED else reason or f"http-{status}", detail)
    try:
        return json.loads(raw or "{}")
    except ValueError as e:
        raise Unreachable(f"the identity socket answered {path} with no JSON: {e}") from e


def state(timeout: int = READ_TIMEOUT_SECONDS) -> dict[str, typing.Any]:
    """Keyless `state()`: {"readings": {key: {field: cell}}, "lost": [...]} — every held
    reading of every device, a lost family's keys served `(null, null, "<family>: <reason>")`."""
    return _read("/v1/state", "state", timeout=timeout)


def health(timeout: int = READ_TIMEOUT_SECONDS) -> dict[str, typing.Any]:
    return _get("/actuator/health", "health", timeout=timeout)


def partial(timeout: int = READ_TIMEOUT_SECONDS) -> tuple[list[dict[str, typing.Any]], list[typing.Any]]:
    """The partial pair: (the rows that composed, each lost family with its reason)."""
    got = _read("/v1/register/partial", "composition", timeout=timeout)
    return got.get("devices") or [], got.get("lost") or []


def composition(timeout: int = READ_TIMEOUT_SECONDS) -> list[dict[str, typing.Any]]:
    """The partial pair's rows — each device's type and routes — read for an act's ceiling and
    for a walk's roster."""
    return partial(timeout=timeout)[0]


def cell(readings: dict[str, typing.Any] | None, key: typing.Any, field: str) -> typing.Any:
    """One cell of a keyless `state()` answer, or None where the door carries no such key or
    field."""
    fields = ((readings or {}).get("readings") or {}).get(key)
    if fields is None:
        return None
    return fields.get(field)


def ceiling(key: str, verb: str, rows: typing.Any = None, body: typing.Any = None) -> typing.Any:
    """The action's ceiling in seconds, as the instance's health body serves it for the key's type
    and verb on the reach of its preferred route; None where none is served."""
    try:
        rows = rows if rows is not None else composition()
        body = body if body is not None else health()
    except (Unreachable, Refused):
        went_on_logger.exception("door: reach of a verb")
        return None
    dev = next((d for d in rows if d.get("key") == key), None)
    if dev is None:
        return None
    routes = dev.get("routes") or []
    route = next((r for r in routes if r.get("preferred")), routes[0] if routes else None)
    if route is None:
        return None
    entry = next((r for r in (body or {}).get("reaches") or []
                  if r.get("reach") == route.get("reach")), None)
    got = ((entry or {}).get("ceilings") or {}).get(f"{dev.get('type')}.{verb}")
    if isinstance(got, dict) and isinstance(got.get("ceiling"), (int, float)):
        return float(got["ceiling"])
    return None


def act(key: str, verb: str, params: dict[str, typing.Any] | None = None, by: str | None = None, wait: bool = True,
        deadline: typing.Any = None, timeout: typing.Any = None) -> dict[str, typing.Any]:
    """One act by key at the door; the outcome, never an exception (see the module's docstring).
    `timeout` is used where `ceiling()` serves none."""
    COUNTS["act"] += 1
    body = {"key": key, "verb": verb, "params": params or {}, "by": by or "logic", "wait": wait}
    if deadline is not None:
        body["deadline"] = deadline
    served = ceiling(key, verb)
    timeout = served if served is not None else timeout
    try:
        status, phrase, raw = _at_socket("POST", "/v1/act", json.dumps(body).encode(), timeout)
    except NotConnected as e:
        return {"key": key, "verb": verb, "accepted": False, "unanswered": True,
                "reason": "owner-not-connected", "detail": str(e), "verified": None,
                "ledger_ref": None, "state": None}
    except Unreachable as e:
        return {"key": key, "verb": verb, "accepted": False, "unanswered": True,
                "reason": "owner-unreachable", "detail": str(e), "verified": None,
                "ledger_ref": None, "state": None}
    if 200 <= status < 300:
        try:
            return json.loads(raw or "{}")
        except ValueError as e:
            return {"key": key, "verb": verb, "accepted": False, "unanswered": True,
                    "reason": "owner-unreachable", "detail": f"an unreadable answer: {e}",
                    "verified": None, "ledger_ref": None, "state": None}
    reason, detail = _detail(raw)
    if phrase == NOT_ADMITTED:
        reason = NOT_ADMITTED
    if not reason:
        # AN ANSWER THAT NAMES NO REFUSAL IS NOT ONE: a 422 from an instance mid-restart, a
        # 5xx — the door did not decide, so the act is unanswered and retried on the clock.
        return {"key": key, "verb": verb, "accepted": False, "unanswered": True,
                "reason": f"http-{status}", "detail": detail, "status": status,
                "verified": None, "ledger_ref": None, "state": None}
    return {"key": key, "verb": verb, "accepted": False, "refused": True,
            "reason": reason, "detail": detail, "status": status,
            "verified": None, "ledger_ref": None, "state": None}


def socket_row(out: collections.abc.Callable[..., typing.Any]) -> bool:
    """Each logic `--check`'s socket row: one request that moves nothing, `GET
    /actuator/health` at the socket, graded on admission alone; then the same at the loopback listener, where an act
    asks for its ceiling. Returns whether both are green."""
    try:
        socket_path()
    except NotConfigured as e:
        out(f"FAIL  env:RAKHWALA_API_SOCKET  {e}")
        return False
    COUNTS["socket"] += 1
    try:
        status, phrase, raw = _at_socket("GET", "/actuator/health", timeout=READ_TIMEOUT_SECONDS)
    except Unreachable as e:
        out(f"FAIL  socket  owner-unreachable — {e}")
        return False
    if phrase == NOT_ADMITTED or _detail(raw)[0] == NOT_ADMITTED:
        out(f"FAIL  socket  {NOT_ADMITTED} — the identity socket refused this process's uid")
        return False
    out(f"ok    socket  admitted — GET /actuator/health answered {status}")
    try:
        health()
    except NotConfigured as e:
        out(f"FAIL  env:RAKHWALA_API_BIND  {e}")
        return False
    except Unreachable as e:
        out(f"FAIL  door  owner-unreachable — {e}")
        return False
    except Refused as e:   # it answers, and an api that is starting says 503
        out(f"ok    door  answers, {e}")
    return True


def quote(key: str) -> typing.Any:
    return urllib.parse.quote(key, safe="")
