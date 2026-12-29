"""The call to khajana, and what its answer means: a refusal, a clash, or a store that is away.

keep.py is its one user for rows. Each process presents the key of its own role, so it reaches only what its work needs.
"""
import json
import os
import ssl
import typing
import urllib.error
import urllib.parse
import urllib.request

MOVE_KEY = ""       # handed to move-to-khajana.py for the move alone, and declared nowhere

READS = {"requests": 0}


class KeepError(Exception):
    """A save or a get that did not happen; the words say why and for whom."""


class NotConfigured(KeepError):
    """A need is not placed on this ground; named."""


class Away(KeepError):
    """khajana, or its database, did not take the call this time; the same call may be sent again."""


class Refused(KeepError):
    """khajana does not know this key, or the key may not do this."""


class Malformed(KeepError):
    """The call holds something khajana cannot keep, or a kind it has not been told of."""


class Clash(KeepError):
    """Not saved: what is there is not what the caller had got. `why` is khajana's list."""

    def __init__(self, why: list[dict[str, typing.Any]] | None) -> None:
        self.why = why or []
        super().__init__("; ".join(
            f"{w.get('kind')} {json.dumps(w.get('which'), ensure_ascii=False)}: {w.get('reason')}"
            for w in self.why[:5]) or "not saved")


def _key(role: str) -> tuple[str, str]:
    """The role's key. Each name is spelled here literally: the env emitter sees no other."""
    if role == "api":
        return "KHAJANA_KEY_API", os.environ.get("KHAJANA_KEY_API") or ""   # pragma: allowlist secret
    if role == "logic":
        return "KHAJANA_KEY_LOGIC", os.environ.get("KHAJANA_KEY_LOGIC") or ""   # pragma: allowlist secret
    if role == "jobs":
        return "KHAJANA_KEY_JOBS", os.environ.get("KHAJANA_KEY_JOBS") or ""   # pragma: allowlist secret
    if role == "move":
        return "the move's key", MOVE_KEY
    raise ValueError(f"{role} is no role of rakhwala's")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect is an answer, never followed: urllib would carry the key to wherever it points."""

    def redirect_request(self, req: typing.Any, fp: typing.Any, code: int, msg: str, headers: typing.Any, newurl: str) -> None:
        return None


def sealed(url: str) -> bool:
    """Whether a key may travel to `url`: over https, or without leaving this machine."""
    at = urllib.parse.urlsplit(url)
    return bool(at.hostname) and (at.scheme == "https" or at.scheme == "http" and at.hostname in ("127.0.0.1", "localhost", "::1"))


def missing(role: str) -> list[str]:
    """The names this role needs and this ground does not hold."""
    name, key = _key(role)
    return [n for n, v in (("KHAJANA_URL", os.environ.get("KHAJANA_URL")), (name, key)) if not v]


def ask(method: str, path: str, body: dict[str, typing.Any] | None = None, role: str = "jobs",
        timeout: float = 30) -> dict[str, typing.Any]:
    """One call. The world is checked before the first byte leaves (environment.py)."""
    gone = missing(role)
    if gone:
        raise NotConfigured(f"not configured: {', '.join(gone)} — declared in service.json, "
                            f"placed per ground; no defaults")
    import environment
    ok, why = environment.store_world_verdict()
    if not ok:
        raise environment.StoreWorldRefusal(why)
    import request_trace
    url = os.environ["KHAJANA_URL"].rstrip("/")
    if not sealed(url):
        raise NotConfigured(f"KHAJANA_URL is {url!r}: the key is sent to an https address, or to this machine, and nowhere else")
    req = urllib.request.Request(
        f"{url}{path}", method=method,
        data=None if body is None else json.dumps(body, ensure_ascii=False, allow_nan=False).encode(),
        headers={"Content-Type": "application/json", "X-Khajana-Key": _key(role)[1],
                 **request_trace.headers()})
    READS["requests"] += 1
    opener = urllib.request.build_opener(_NoRedirect, urllib.request.HTTPSHandler(context=ssl.create_default_context()))
    try:
        with opener.open(req, timeout=timeout) as r:
            return json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        raw = e.read().decode(errors="replace")
        try:
            said = json.loads(raw)
        except ValueError:   # no JSON: the raw text is said below
            said = {}
        said = said if isinstance(said, dict) else {}
        words = said.get("refused") or "; ".join(
            str(w.get("reason")) for w in said.get("why") or [] if isinstance(w, dict)) or raw[:300]
        words = f"{method} {path} refused {e.code}: {words[:600]}"
        if e.code == 409:
            raise Clash(said.get("why")) from e
        if e.code in (401, 403):
            raise Refused(words) from e
        if e.code in (413, 422):
            raise Malformed(words) from e
        raise Away(words) from e
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise Away(f"{method} {path} did not answer: {e}") from e
