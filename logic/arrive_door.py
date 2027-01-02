"""The endpoint of `arrive`: what an iOS Shortcut POSTs to, and the chat command that answers an opening.

It fails closed: a call names its token or is refused, and the refusals of a burst are one alert and a count.
"""
import collections.abc
import hmac
import json
import os
import threading
import time
import typing
import urllib.parse

import door_server
import edge
import fault_log
import liveness
import request_trace
from logic import arrive, process
from logic.running import Out

logger = fault_log.logger


COMMAND_PATH = "/garage"
COMMAND_MAX_BYTES = 8192
REFUSE_WINDOW_SECONDS = 300

# The running server, for the suite to stop.
serving: dict[str, edge.Server | None] = {"server": None}


class Unavailable(Exception):
    """Named failure: a setting this ground does not hold."""


class RefusalWindow:
    """THE REFUSAL ALERT IS BOUNDED: the first refusal is announced at once, the rest of the
    window counted, and the count said once when the window closes — a burst that simply STOPS is
    still summarised. A burst of wrong-token requests would otherwise be a wall of alerts, and a
    real single probe would then arrive inside noise. What is bounded
    is the number of MESSAGES, never the number of facts."""

    def __init__(self, post: collections.abc.Callable[[str, str], typing.Any], seconds: float = REFUSE_WINDOW_SECONDS,
                 clock: collections.abc.Callable[[], float] = time.time) -> None:
        self.post = post
        self.seconds = seconds
        self.clock = clock
        self.open_at, self.count = 0.0, 0
        self.sources: set[str] = set()
        self.lock = threading.Lock()

    def announce(self, source: str, why: str) -> None:
        with self.lock:
            now = self.clock()
            if now - self.open_at > self.seconds:
                self.open_at, self.count, self.sources = now, 1, {source}
                say = f"iPhone arrival endpoint REFUSED a request from {source}: {why}"
            else:
                self.count += 1
                self.sources.add(source)
                say = None
        # OUTSIDE the lock: a post is a network call, and a burst must not queue behind it.
        if say:
            self.post("arrive-refused", say)

    def close(self, force: bool = False) -> None:
        with self.lock:
            if not self.open_at or (not force and self.clock() - self.open_at <= self.seconds):
                return
            extra, sources = self.count - 1, sorted(self.sources)
            self.open_at, self.count, self.sources = 0.0, 0, set()
        if extra > 0:
            self.post("arrive-refused",
                      f"iPhone arrival endpoint refused {extra} further request(s) "
                      f"in the {self.seconds // 60} minutes after the first, from "
                      f"{', '.join(sources)}.")


def seen_from(peer: str, headers: typing.Any, relays: collections.abc.Container[str]) -> str | None:
    """The address a call is judged by: the TCP peer, or for a call from the proxy beside this program the address
    that proxy saw, which it always overwrites. None: it named nobody."""
    if peer not in relays:
        return peer
    return (headers.get("X-Real-IP") or "").strip() or None


def caller_of(peer: str, headers: typing.Any, trusted: collections.abc.Container[str],
              relays: collections.abc.Container[str] = ()) -> str:
    """The address to name in a log line or an alert: the forwarded header ONLY when the TCP peer
    is a trusted edge (a caller who could choose the address in its alert is worse than a useless
    address), both halves when they differ, and the peer when the edge sends nothing."""
    if peer in relays:
        seen = seen_from(peer, headers, relays)
        if seen is None or seen not in trusted:
            return seen or peer
        # Each proxy adds the address it saw at the end: the last is the edge, the one before it the edge's caller.
        # What stands further left is the caller's own typing.
        chain = [a.strip() for a in (headers.get("X-Forwarded-For") or "").split(",")]
        return f"{chain[-2]} via {seen}" if len(chain) > 1 and chain[-1] == seen and chain[-2] else seen
    if peer not in trusted:
        return peer
    fwd = ((headers.get("X-Real-IP") or "").strip()
           or (headers.get("X-Forwarded-For") or "").split(",")[0].strip())
    return f"{fwd} via {peer}" if fwd else peer


def command_refused(form: dict[str, list[str]], peer: str, trusted: collections.abc.Collection[str], token: str,
                    user: str) -> tuple[int, str] | None:
    """Why a chat command is not admitted, or None. THE EDGE PASSES EVERY PATH ON, so a call from it is
    refused, and with no edge named none can be told from it: nothing is admitted."""
    if not (token and user and trusted):
        return 503, "the garage command is not configured here"
    if peer in trusted:
        return 404, "no"
    said = (form.get("token") or [""])[0]
    if not hmac.compare_digest(token.encode(), said.encode()):
        return 401, "no"
    if (form.get("user_id") or [""])[0] != user:
        return 403, "this account may not answer for the garage"
    return None


def _traced(say: Out) -> Out:
    """`say`, each line with its request's trace ID."""
    return lambda line: say(request_trace.prefixed(line))


class Asked(typing.NamedTuple):
    """What the endpoint is handed by its ground."""
    token: str
    port: int
    bind: str
    trusted: tuple[str, ...]        # who is allowed to tell us who the caller is: the edge itself
    command_token: str
    command_user: str
    relays: tuple[str, ...] = ()    # the proxy beside this program, which every call may come through


def _addresses(said: str) -> tuple[str, ...]:
    return tuple(p.strip() for p in said.split(",") if p.strip())


def asked() -> Asked:
    """The endpoint's settings, or Unavailable naming the one that is missing: handed in, never defaulted."""
    got = Asked(os.environ.get("ARRIVE_TOKEN", ""), int(os.environ.get("ARRIVE_PORT", "0") or 0),
                os.environ.get("RAKHWALA_EDGE_BIND", ""),
                _addresses(os.environ.get("ARRIVE_TRUSTED_PROXIES", "")),
                os.environ.get("GARAGE_COMMAND_TOKEN", ""), os.environ.get("GARAGE_COMMAND_USER", ""),
                _addresses(os.environ.get("ARRIVE_RELAYS", "")))
    if not got.port:
        raise Unavailable("ARRIVE_PORT is not set — the port is handed in, never chosen here.")
    if not got.bind:
        raise Unavailable("RAKHWALA_EDGE_BIND is not set — the one address the public edge reaches this ground on.")
    return got


class Handler(door_server.Handler):
    """One request. `serve` makes the class that knows its rule and its settings."""
    rule: arrive.Arrive
    asked: Asked
    window: RefusalWindow
    say: Out
    firing: threading.Lock
    trace_id: str | None = None

    def parse_request(self) -> bool:
        self.trace_id = None
        ok = super().parse_request()
        if ok:
            self.trace_id = request_trace.begin(self.headers, self.command)
        return ok

    def send_response(self, code: int, message: str | None = None) -> None:
        super().send_response(code, message)
        if self.trace_id:
            self.send_header(request_trace.HEADER, self.trace_id)

    def caller(self) -> str:
        # A request line that cannot be read is logged before there are headers.
        return caller_of(self.address_string(), getattr(self, "headers", None) or {}, self.asked.trusted, self.asked.relays)

    def seen(self) -> str | None:
        return seen_from(self.address_string(), self.headers, self.asked.relays)

    def log_message(self, fmt: str, *a: typing.Any) -> None:
        self.say(f"{self.caller()} {fmt % a}")

    def refused(self, no: door_server.Refused, size: int | None) -> None:
        if no.announce:
            self.window.announce(self.caller(), no.words)
        super().refused(no, size)

    def answer(self, payload: bytes) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def _named(policy: collections.abc.Callable[[Handler, bytes], door_server.Refused | None]) \
        -> collections.abc.Callable[[Handler, bytes], door_server.Refused | None]:
    """`policy`, and before it: a call through the proxy beside this program that does not say whom it saw is refused."""
    def asks(h: Handler, body: bytes) -> door_server.Refused | None:
        if h.seen() is None:
            return door_server.Refused(403, "the proxy named no caller")
        return policy(h, body)
    return asks


def _may_command(h: Handler, body: bytes) -> door_server.Refused | None:
    """The chat server's own token, for the one person, and never through the edge."""
    form = urllib.parse.parse_qs(body.decode(errors="replace"))
    no = command_refused(form, h.seen() or "", h.asked.trusted, h.asked.command_token, h.asked.command_user)
    if no is None:
        return None
    code, words = no
    return door_server.Refused(code, words, announce=code in (401, 403) and bool(form.get("token")))


def _may_arrive(h: Handler, _body: bytes) -> door_server.Refused | None:
    """The Shortcut's token. Fails closed; ANNOUNCED ONLY WHEN A TOKEN WAS PRESENTED: a tokenless probe is
    refused 401 and journalled."""
    presented = (h.headers.get("Authorization") or "").removeprefix("Bearer ").strip()
    if not h.asked.token:
        return door_server.Refused(503, "ARRIVE_TOKEN is not set; this endpoint fails closed")
    if not hmac.compare_digest(h.asked.token, presented):
        return door_server.Refused(401, "no", announce=bool(presented))
    return None


def _command(h: Handler, body: bytes) -> None:
    """The chat server's slash command, answered in the words the person sees."""
    form = urllib.parse.parse_qs(body.decode(errors="replace"))
    h.answer(json.dumps({"response_type": "ephemeral", "text": h.rule.command((form.get("text") or [""])[0])}).encode())


def _arrival(h: Handler, _body: bytes) -> None:
    # ANSWER FIRST, ACT AFTER: iOS's background runner gives up before a fire ends.
    who = h.caller()
    h.send_response(202)
    h.end_headers()
    h.wfile.write(b"accepted\n")
    try:
        h.wfile.flush()
    except OSError:
        pass        # the phone hung up; it arrived all the same
    threading.Thread(target=request_trace.carried(lambda: _fire(h.rule, h.firing, who)), daemon=False).start()


def _fire(rule: arrive.Arrive, firing: threading.Lock, who: str) -> None:
    """The rule once, and never twice at a time."""
    if not firing.acquire(blocking=False):
        rule.event("arrival-coalesced",
                   f"iPhone arrival at {arrive.HOME} ({who}) — a fire is already in progress, so this request was "
                   f"accepted and coalesced rather than run twice.")
        return
    try:
        rule.fire(source=who)
    except Exception as e:
        logger.exception("arrive_door: run")
        rule.event("arrive-raised", f"iPhone arrival at {arrive.HOME} ({who}) — the rule RAISED "
                                    f"{type(e).__name__}: {str(e)[:200]}")
    finally:
        firing.release()


def _health(h: Handler, _body: bytes) -> None:
    h.answer(liveness.body(["ARRIVE_TOKEN is not set"] if not h.asked.token else []))


def _is_command(path: str) -> bool:
    return urllib.parse.urlsplit(path).path == COMMAND_PATH


COMMAND = door_server.Door("POST", _is_command, _named(_may_command), _command, body=COMMAND_MAX_BYTES)
ARRIVAL = door_server.Door("POST", door_server.any_path, _named(_may_arrive), _arrival)
HEALTH = door_server.Door("GET", liveness.is_health, _named(door_server.anyone), _health)


def _tick(rule: arrive.Arrive, window: RefusalWindow, beat: process.Beat | None, out: Out) -> None:
    """One turn of what the rule owes: the lights' debt, the garage's answer, the refusals counted."""
    rc = 0
    try:
        if rule.book.read_due():
            rule.book.read_back(rule.subjects())
        rule.tick()
    except Exception as e:
        logger.exception("arrive_door: ticker")
        rc = 1
        out(f"debt tick failed: {e}")
    try:
        if rule.once:
            rule.once.tick()
    except Exception as e:
        logger.exception("arrive_door: ticker")
        rc = 1
        out(f"garage answer tick failed: {e}")
    if beat and (rc or beat.due()):
        beat.ran(rc)
    try:
        window.close()
    except Exception as e:
        logger.exception("arrive_door: ticker")
        out(f"refusal-window close failed: {e}")


def serve(rule: arrive.Arrive | None = None, out: Out = print, stop: threading.Event | None = None) -> None:
    """The door the Shortcut POSTs to, and the debt's tick every `retry_seconds`."""
    out = _traced(out)
    mine = rule or arrive.Arrive(out=out)
    given = asked()
    window = RefusalWindow(mine.event)
    # The garage's row first, and only where the garage opens once: every other POST is an arrival.
    handler = type("Arrival", (Handler,), {
        "rule": mine, "asked": given, "window": window, "say": staticmethod(out), "firing": threading.Lock(),
        "doors": (*((COMMAND,) if mine.once else ()), ARRIVAL, HEALTH)})
    mine.book.read_back(mine.subjects())
    mine.tick(at_start=True)
    if mine.once:
        mine.once.tick()
    beat = None
    try:
        beat = process.Beat(arrive.RULE.name, process.BEAT_SECONDS, process.late_seconds())
        beat.started()
    except process.NotConfigured as e:
        out(f"arrive: no last run is recorded: {e}")

    def ticker() -> None:
        while stop is None or not stop.is_set():
            time.sleep(arrive.RULE.retry_seconds)
            _tick(mine, window, beat, out)

    threading.Thread(target=ticker, daemon=True).start()
    out(f"arrive: listening on {given.bind}:{given.port}, landscape lights hold {arrive.HOLD_MINUTES}m")
    srv = edge.Server((given.bind, given.port), handler)
    serving["server"] = srv
    try:
        srv.serve_forever()
    finally:
        srv.server_close()
