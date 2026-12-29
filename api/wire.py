"""The seam: what every wire kind shares.

    a wire kind     one module per kind under api/ (`wire_<kind>.py`), named by the driver row's
                    `wire` column and by the dispatch table's branch. It holds the kind's
                    network client, its timeouts and exchange counts per verb class, what a
                    lost session is on it, and every encoding of a credential. A driver module
                    imports no network client: it is handed its kind's wire by the owner.
    three shapes    HTTP request/response (this module's `HttpWire`); a socket connection, per
                    exchange or held (the socket kinds' own modules); a library-held session
                    (alarm.com's).
    three errors    a wire raises one of three after its own arms are spent, and the owner reads
                    which: SessionLost (the held session is dropped), Unanswered (the session is
                    kept, the cycle lost), LockedOut (dropped, nothing more sent in the cycle,
                    the reach red by name).

THIS MODULE OPENS NOTHING. It is what a driver may import from the seam — the errors, the
answer's shape, the verb classes — so a driver reaches its kind's wire only as the object the
owner hands it. The HTTP client is the generic kind's (`wire_http.py`).
"""
import collections.abc
import json as _json
import threading
import time
import typing
import urllib.parse

if typing.TYPE_CHECKING:
    import wire_http


# THE VERB CLASSES. A timeout and an exchange count are declared per class by every wire
# module; a verb is graded into one by `verb_class`.
CLASSES = ("sign-in", "read", "write", "members", "gateway")

# THE READ VERBS AT THE SEAM: the state read, the identity read the owner serves as
# `meta`, an account listing, a gateway's members read and a gateway row's own read. Every other
# verb a driver declares writes, and the gate stands in front of it.
READ_VERBS = ("read", "identity", "list", "members", "gateway")


def verb_class(verb: str) -> str:
    """The class a driver verb's exchanges take their timeout from."""
    if verb in ("members", "gateway"):
        return verb
    if verb in READ_VERBS:
        return "read"
    return "write"


class WireFailure(Exception):
    """A wire's verdict on an exchange, after its own arms (re-login, re-send) are spent."""

    cost: str | None = None


class Unanswered(WireFailure):
    """No answer, or an answer that is not data. The session is kept; the cycle is lost."""

    cost = "unanswered"


class Unrecognised(Unanswered):
    """The box shows no certificate this home keeps, or the home keeps none for it: nothing was sent."""


class SessionLost(WireFailure):
    """The kind's declared lost-session answer. The owner drops the held session."""

    cost = "session-lost"


class LockedOut(WireFailure):
    """The vendor locked the account. Dropped, nothing more sent in the cycle, red by name."""

    cost = "locked-out"


class TokenRefused(WireFailure):
    """A token a bypass minted was refused, or the vendor refused a refresh: the reach is red by
    name and its hour's wait starts."""

    cost = "token-refused"

    def __init__(self, message: str, until: float) -> None:
        super().__init__(message)
        self.until = until


class TokenWait(WireFailure):
    """Inside the hour after a refused token or refresh: nothing is sent on the reach, and an act
    or a `fresh=true` read is refused by name before the wire."""

    cost = "token-wait"

    def __init__(self, message: str, until: float) -> None:
        super().__init__(message)
        self.until = until


# ── the bound on a refused token ───────────────────────────────────────────────────────
#
# THE BYPASS IS ONE REFRESH PER REFUSED TOKEN, AND ITS BOUND IS ONE WAIT ON EVERY KIND. A sign-in
# after a lost session refreshes past the cached access token (the cached one is the one refused)
# and marks the token it mints. That mark clears at the first read answered with it, so a token
# that has served is an ordinary token and its later refusal earns one bypass. A marked token
# refused, or a refresh the vendor refused, makes the reach red by name and starts an hour in
# which nothing is sent on the reach; an hour after, one refresh, each refusal starting another
# hour. The mark and the wait's start are written with the token, one write, so a restart neither
# spends a refresh nor shortens the hour.

# The wait after a refused token or refresh, on every kind.
TOKEN_WAIT_SECONDS = 3600


def token_wait_until(state: dict[str, typing.Any]) -> float | None:
    """When the hour that `state` (a token kind's cache) holds runs out, or None."""
    start = (state or {}).get("wait_from")
    return None if not start else float(start) + TOKEN_WAIT_SECONDS


def token_gate(state: dict[str, typing.Any], what: str, now: float | None = None) -> None:
    """Refuse inside the hour, by name and before anything is sent."""
    until = token_wait_until(state)
    now = time.time() if now is None else now
    if until is not None and now < until:
        raise TokenWait(f"{what}: a refused token or refresh — nothing is sent on the reach "
                        f"until {_iso(until)} (the hour after the refusal)", until)


def token_plan(state: dict[str, typing.Any], cause: str | None, now: float | None = None) -> str:
    """What a sign-in does with `state` and the drop's `cause`: "serve" the cached token, "refresh"
    past it, or "red" — the marked token was refused. A wait that ran out owes one refresh."""
    now = time.time() if now is None else now
    until = token_wait_until(state)
    waited = until is not None and now >= until
    if cause == "session-lost" and (state or {}).get("bypass") and not waited:
        return "red"
    if cause == "session-lost" or waited:
        return "refresh"
    return "serve"


def bounded_token(w: 'wire_http.HttpWire', state: dict[str, typing.Any], cause: str | None,
                  refresh: collections.abc.Callable[..., typing.Any], seed: str,
                  write: collections.abc.Callable[..., typing.Any], what: str,
                  refused: type[BaseException] | tuple[type[BaseException], ...], expires_default: int,
                  hint: str = "", now: float | None = None) -> tuple[str, bool]:
    """A token kind's sign-in under the bound: (access token, whether a bypass minted it).

    `state` is the kind's cache as read; `refresh(refresh_token)` sends one refresh and returns
    the vendor's answer, raising one of `refused` when the vendor refuses it and Unanswered when
    nothing answered (a timeout, a closed connection, a 5xx) — which rotated nothing, keeps the
    cause, and is sent again on the next cycle. A seed is tried only when it differs from the
    refresh token refused, and inside the one refresh. `write(state)` persists the token, its
    bypass mark and the wait's start in one write."""
    now = time.time() if now is None else now
    state = dict(state or {})
    token_gate(state, what, now)
    plan = token_plan(state, cause, now)
    if plan == "red":
        write(dict(state, wait_from=now))
        raise TokenRefused(f"{what}: the token a bypass minted was refused before any read answered "
                           f"with it — red, and nothing is sent on the reach until "
                           f"{_iso(now + TOKEN_WAIT_SECONDS)}", now + TOKEN_WAIT_SECONDS)
    if (plan == "serve" and state.get("access_token")
            and (state.get("expires_at") or 0) - 300 > now):
        w.secrets.add(state["access_token"], "{access_token}")
        return state["access_token"], bool(state.get("bypass"))
    current = state.get("refresh_token") or seed
    try:
        got = refresh(current)
    except refused:
        if not (seed and seed != current):
            write(dict(state, wait_from=now))
            raise TokenRefused(f"{what}: the vendor refused the refresh — red, and nothing is sent "
                               f"on the reach until {_iso(now + TOKEN_WAIT_SECONDS)}{hint}",
                               now + TOKEN_WAIT_SECONDS)
        current = seed
        try:
            got = refresh(current)
        except refused:
            write(dict(state, wait_from=now))
            raise TokenRefused(f"{what}: the vendor refused BOTH the cached refresh token and the "
                               f"seed — red, and nothing is sent on the reach until "
                               f"{_iso(now + TOKEN_WAIT_SECONDS)}{hint}", now + TOKEN_WAIT_SECONDS)
    bypass = plan == "refresh"
    new = {"access_token": got["access_token"],
           "refresh_token": got.get("refresh_token") or current,
           "expires_at": now + float(got.get("expires_in") or expires_default),
           "bypass": bypass, "wait_from": None}
    write(new)
    w.secrets.add(new["access_token"], "{access_token}")
    w.secrets.add(new["refresh_token"], "{refresh_token}")
    return new["access_token"], bypass


def _iso(t: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


# ── the answer ────────────────────────────────────────────────────────────────────────────────

class Answer:
    """One HTTP answer: status, headers (lower-case names), body bytes, the final URL."""

    __slots__ = ("body", "headers", "status", "url")

    def __init__(self, status: int, headers: dict[str, str], body: bytes, url: str) -> None:
        self.status = status
        self.headers = headers
        self.body = body
        self.url = url

    def json(self, what: str | None = None) -> typing.Any:
        """The body as JSON, or Unanswered: an answer that is not data is no answer."""
        try:
            return _json.loads(self.body or b"null")
        except ValueError as e:
            raise Unanswered(f"{what or 'the request'} answered {self.status} with a body that "
                             f"is not JSON") from e

    def text(self) -> str:
        return (self.body or b"").decode("utf-8", "replace")

    @property
    def path(self) -> str:
        return urllib.parse.urlparse(self.url or "").path


# ── substitution and the recorder ─────────────────────────────────────────────────────

class Secrets:
    """Every value a wire put on the wire that is the reach's — its credential values and its
    session's minted values — and the placeholder each is served as, in every encoding the wire
    applied. A wire substitutes with it in its refusals and in its recording alike."""

    def __init__(self) -> None:
        self.values: dict[str, str] = {}
        self.lock = threading.Lock()

    def add(self, value: object, placeholder: str) -> None:
        if isinstance(value, bytes):
            value = value.decode("latin-1")
        if value is not None and not isinstance(value, str):
            value = str(value)
        if value and len(value) >= 4:
            with self.lock:
                self.values[value] = placeholder

    def __call__(self, text: typing.Any) -> typing.Any:
        if text is None:
            return None
        with self.lock:
            pairs = sorted(self.values.items(), key=lambda kv: -len(kv[0]))
        for value, placeholder in pairs:
            for enc in _encodings(value):
                if enc in text:
                    text = text.replace(enc, _encode_like(enc, value, placeholder))
        return text


class Recorder:
    """Per reach, the latest raw answer per recording key, each with its own `as_of`.

    A key is the wire kind and its substituted request; the answer is substituted the same way —
    WHEN IT IS SERVED, with every value its wire knew by then, so a token an answer itself minted
    (a refresh's, a mint's) is substituted although the driver learned it after the answer
    arrived. The owner keeps one per reach and serves it as `recording()`; nothing else reads it."""

    def __init__(self) -> None:
        self.answers: dict[typing.Any, dict[str, typing.Any]] = {}
        self.lock = threading.Lock()

    def keep(self, key: str, answer: typing.Any, secrets: 'Secrets | None' = None) -> None:
        with self.lock:
            self.answers[key] = {"answer": answer, "secrets": secrets,
                                 "as_of": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}

    def served(self) -> dict[str, dict[str, typing.Any]]:
        with self.lock:
            items = list(self.answers.items())
        return {k: {"answer": _substituted(v["answer"], v["secrets"]), "as_of": v["as_of"]}
                for k, v in items}


def _substituted(value: typing.Any, secrets: 'Secrets | None') -> typing.Any:
    if secrets is None:
        return value
    if isinstance(value, str):
        return secrets(value)
    if isinstance(value, dict):
        return {k: _substituted(v, secrets) for k, v in value.items()}
    if isinstance(value, list):
        return [_substituted(v, secrets) for v in value]
    return value


def _encodings(value: str) -> list[str]:
    """A value as it may appear on the wire: plain, percent-encoded, form-encoded."""
    out = {value, urllib.parse.quote(value, safe=""), urllib.parse.quote_plus(value)}
    return sorted((v for v in out if v), key=len, reverse=True)


def _encode_like(enc: str, value: str, placeholder: str) -> str:
    if enc == value:
        return placeholder
    if enc == urllib.parse.quote_plus(value):
        return urllib.parse.quote_plus(placeholder)
    return urllib.parse.quote(placeholder, safe="")
