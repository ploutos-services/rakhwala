"""The HTTP wire — shape 1 — and the generic HTTP kind, `wire: http`.

THE HTTP WIRE ANSWERS BYTES. Status, headers and the body as bytes: the driver parses, so an
answer that is not JSON (Lutron's integration report is XML) is carried like any other. Every HTTP
kind rides `HttpWire`; each kind's own module names its timeouts, its preparer (the standard
library's, or `requests` where a vendor's edge refuses the standard library's fingerprint), its
exclusions and its volatiles.

THE GENERIC KIND'S driver rows are data: each call a method, a path, a query and a body the door
renders. The parsing of what they answer is each driver's own module (`hue.py`, `powerview.py`).
Neither holds a session: one request per exchange.
"""
import collections.abc
import http.cookiejar
import json as _json
import ssl
import sys
import time
import types
import typing
import urllib.error
import urllib.parse
import urllib.request

import own_certificate
import wire

import fault_log

logger = fault_log.logger
went_on_logger = fault_log.went_on_logger

KIND = "http"
SHAPE = "http"

# TIMEOUTS PER VERB CLASS, the numbers in force: a read and a write as the owner sends them, the
# members read as the composition's members readers take it.
TIMEOUTS = {"read": 30, "write": 30, "members": 15}
# EXCHANGES PER CLASS: a templated read or write is one request; a gateway's members read is two
# (Hue's lights and groups, PowerView's shades and rooms).
EXCHANGES = {"read": 1, "write": 1, "members": 2}
SIGN_IN_EXCHANGES = 0
# NO SESSION IS HELD on this kind, so none is lost; a key in the path (Hue's) is a credential the
# wire substitutes in every refusal and recording.
SESSION_LOST = None
VOLATILES = ()


def new(recorder: 'wire.Recorder | None' = None) -> 'HttpWire':
    return HttpWire(sys.modules[__name__], recorder)


# ── the HTTP wire (shape 1) ───────────────────────────────────────────────────────────────────

class HttpWire:
    """One kind's HTTP wire — and, held, the reach's session: its cookie jar, the headers the
    driver set on it, its bearer. The kind's module names its timeouts, its preparer and its
    exclusions; a driver hands it a raw credential and the wire builds the encoding."""

    def __init__(self, kind: types.ModuleType, recorder: 'wire.Recorder | None' = None) -> None:
        self.kind = kind                 # the kind's wire module
        self.recorder = recorder
        self.secrets = wire.Secrets()
        self.headers: dict[typing.Any, typing.Any] = {}                # set by the driver on the session (nexia's api key)
        self.jar = http.cookiejar.CookieJar()
        self.bearer: str | None = None
        self.expires_at: float | None = None           # a token kind's clock, read by the reach
        self.sent: list[typing.Any] = []                   # (class, method, safe url), what the suite counts
        self._requests: typing.Any = None
        self.on_answered: collections.abc.Callable[..., typing.Any] | None = None          # clears a bypass mark at the first answered read
        self.prepared: dict[str, typing.Any] | None = None             # the last request as prepared, substituted

    def answered(self) -> None:
        """The owner's word that an exchange on this session answered: a token a bypass
        minted is an ordinary token from here on."""
        clear, self.on_answered = self.on_answered, None
        if clear is not None:
            clear()

    def expired(self) -> bool:
        return self.expires_at is not None and self.expires_at - 300 <= time.time()

    def close(self) -> None:
        s, self._requests = self._requests, None
        if s is not None:
            try:
                s.close()
            except Exception:
                went_on_logger.exception("wire_http: close")

    def safe(self, url: str) -> str:
        """A URL as a refusal may carry it: no query, every secret substituted."""
        p = urllib.parse.urlparse(url or "")
        bare = f"{p.scheme}://{p.netloc}{p.path}" if p.scheme else (url or "").split("?")[0]
        return self.secrets(bare)

    def send(self, cls: str, method: str, url: str, *, headers: dict[str, str] | None = None,
             json: dict[str, typing.Any] | None = None, form: dict[str, str] | None = None, data: bytes | None = None,
             basic: tuple[str, str] | None = None, bearer: str | None = None, redirects: bool = True,
             query: dict[str, str] | None = None) -> 'wire.Answer':
        """One exchange at the kind's timeout for `cls`. Never raises on an HTTP status: the
        driver and the kind's arms read it. Raises Unanswered on no answer."""
        timeout = self.kind.TIMEOUTS[cls]
        hdrs = {**self.headers, **(headers or {})}
        body = data
        if json is not None:
            body = _json.dumps(json).encode()
            hdrs.setdefault("Content-Type", "application/json")
        elif form is not None:
            body = urllib.parse.urlencode(form).encode()
            hdrs.setdefault("Content-Type", "application/x-www-form-urlencoded")
        if basic is not None:
            import base64
            hdrs["Authorization"] = "Basic " + base64.b64encode(
                f"{basic[0]}:{basic[1]}".encode()).decode()
        tok = bearer if bearer is not None else self.bearer
        if tok:
            hdrs["Authorization"] = "Bearer " + tok
        if query:
            url = url + ("&" if "?" in url else "?") + urllib.parse.urlencode(query)
        self.sent.append((cls, method, self.safe(url)))
        self.prepared = self._prepared_view(method, url, hdrs, json, form, basic, tok)
        if getattr(self.kind, "PREPARER", "urllib") == "requests":
            got = self._send_requests(method, url, hdrs, body, timeout, redirects)
        else:
            got = self._send_urllib(method, url, hdrs, body, timeout, redirects)
        if self.recorder is not None:
            self._record(method, url, hdrs, got)
        return got

    def _prepared_view(self, method: str, url: str, hdrs: dict[str, str], json_body: dict[str, typing.Any] | None,
                       form: dict[str, str] | None, basic: tuple[str, str] | None, tok: str | None) -> dict[str, typing.Any]:
        """THE REQUEST AS THE WIRE PREPARED IT, SUBSTITUTED IN ITS OWN ENCODING: a `Basic`
        header and a form body carry the placeholder encoded as the wire encodes the value —
        never the encoded live value — before the key's exclusions."""
        s = self.secrets
        out = {"method": method, "url": s(url),
               "headers": {k: s(str(v)) for k, v in hdrs.items()
                           if k.lower() != "authorization"}}
        if basic is not None:
            import base64
            out["headers"]["Authorization"] = "Basic " + base64.b64encode(
                f"{s(str(basic[0]))}:{s(str(basic[1]))}".encode()).decode()
        elif tok:
            out["headers"]["Authorization"] = "Bearer " + s(tok)
        if form is not None:
            out["body"] = urllib.parse.urlencode({k: s(str(v)) for k, v in form.items()})
        elif json_body is not None:
            out["body"] = s(_json.dumps(json_body))
        return out

    # THE TWO PREPARERS: the standard library's, and `requests` for a kind whose vendor edge
    # refuses the standard library's client fingerprint. The kind's module names which.
    def _own_box(self, url: str) -> bool:
        """Whether the box at `url` is known by the certificate this home keeps (own_certificate.py): on a kind that says
        OWN_CERTIFICATE, but for its vendor's own hosts, VENDOR_HOSTS. Every other is known by the usual authorities."""
        return getattr(self.kind, "OWN_CERTIFICATE", False) \
            and urllib.parse.urlsplit(url).hostname not in getattr(self.kind, "VENDOR_HOSTS", ())

    def _send_urllib(self, method: str, url: str, hdrs: dict[str, typing.Any], body: bytes | None, timeout: int,
                     redirects: bool) -> 'wire.Answer':
        handlers: list[urllib.request.BaseHandler] = [urllib.request.HTTPCookieProcessor(self.jar)]
        if self._own_box(url):
            if not url.startswith("https://"):
                raise wire.Unrecognised(f"{self.safe(url)} is not https, and a {self.kind.KIND} box is known by its certificate: nothing was sent")
            handlers.append(urllib.request.HTTPSHandler(context=own_certificate.context(self.kind.KIND)))
        if not redirects:
            handlers.append(_NoRedirect())
        opener = urllib.request.build_opener(*handlers)
        req = urllib.request.Request(url, data=body, method=method, headers=hdrs)
        try:
            with opener.open(req, timeout=timeout) as r:
                return wire.Answer(r.status, {k.lower(): v for k, v in r.headers.items()},
                                   r.read(), r.geturl())
        except urllib.error.HTTPError as e:
            try:
                raw = e.read()
            except Exception:
                went_on_logger.exception("wire_http: send_urllib")
                raw = b""
            return wire.Answer(e.code, {k.lower(): v for k, v in (e.headers or {}).items()},
                               raw, getattr(e, "url", None) or url)
        except urllib.error.URLError as e:
            if isinstance(e.reason, ssl.SSLCertVerificationError):
                raise wire.Unrecognised(f"{self.safe(url)} shows another certificate than the one this home keeps, or one no authority "
                                        f"signed ({e.reason.verify_message}): nothing was sent") from e
            raise wire.Unanswered(f"{self.safe(url)} did not answer: {_reason(e)}") from e
        except OSError as e:
            raise wire.Unanswered(f"{self.safe(url)} did not answer: {_reason(e)}") from e

    def _send_requests(self, method: str, url: str, hdrs: dict[str, str], body: typing.Any, timeout: int, redirects: bool) -> typing.Any:
        try:
            import requests
        except ImportError as e:
            raise wire.Unanswered(f"the {self.kind.KIND} wire needs `requests`, which is not "
                                  f"installed on this ground") from e
        if self._requests is None:
            self._requests = requests.Session()
            for name, value, domain, path in getattr(self.kind, "SESSION_COOKIES", ()):
                self._requests.cookies.set(name, value, domain=domain, path=path)
        try:
            r = self._requests.request(method, url, headers=hdrs, data=body, timeout=timeout,
                                       allow_redirects=redirects)
        except Exception as e:
            logger.exception("wire_http: send_requests")
            raise wire.Unanswered(f"{self.safe(url)} did not answer: {type(e).__name__}") from e
        return wire.Answer(r.status_code, {k.lower(): v for k, v in r.headers.items()},
                           r.content, r.url)

    # ── the recording ──────────────────────────────────────────────────────────────
    def key(self, method: str, url: str, hdrs: dict[str, str]) -> typing.Any:
        return http_key(self.kind, self.secrets, method, url, hdrs)

    def _record(self, method: str, url: str, hdrs: dict[str, str], got: 'wire.Answer') -> None:
        record_answer(self.recorder, self.kind, self.secrets, method, url, hdrs, got.status,
                      got.headers, got.text())


def http_key(kind: types.ModuleType, secrets: 'wire.Secrets', method: str, url: str, hdrs: dict[str, str]) -> list[typing.Any]:
    """THE HTTP KEY: the kind, the method, the substituted path and query (the kind's
    volatiles a placeholder), and the substituted headers of the prepared request minus the
    kind's exclusion — the library's defaults and the wire's own credential and cookie headers.
    No body."""
    excluded = {h.lower() for h in getattr(kind, "KEY_EXCLUDED_HEADERS", ())}
    excluded |= {"authorization", "cookie", "content-length", "content-type", "user-agent",
                 "accept-encoding", "accept", "connection", "host"}
    key_url = _volatile(secrets(url), getattr(kind, "VOLATILES", ()))
    return [kind.KIND, method, key_url,
            sorted([k.lower(), secrets(str(v))] for k, v in hdrs.items()
                   if k.lower() not in excluded)]


def record_answer(recorder: typing.Any, kind: types.ModuleType, secrets: 'wire.Secrets', method: str, url: str,
                  hdrs: dict[str, str], status: int, headers: dict[str, str], body: str) -> dict[str, typing.Any]:
    """THE HTTP ANSWER: the status, the headers minus the wire's own, and the body —
    headers kept because drivers parse `Location` and `Set-Cookie`; a cookie kept as its shape.
    Returns the answer kept, so a body read later can be added to it."""
    own = {"authorization"} | {h.lower() for h in getattr(kind, "ANSWER_EXCLUDED_HEADERS", ())}
    kept = {k.lower(): v for k, v in sorted(headers.items()) if k.lower() not in own}
    if "set-cookie" in kept:
        kept["set-cookie"] = _cookie_shape(kept["set-cookie"])
    answer = {"status": status, "headers": kept, "body": body}
    recorder.keep(_json.dumps(http_key(kind, secrets, method, url, hdrs), separators=(",", ":")),
                  answer, secrets)
    return answer


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req: typing.Any, fp: typing.Any, code: typing.Any, msg: typing.Any, headers: typing.Any,
                         newurl: typing.Any) -> None:
        return None


def _reason(e: typing.Any) -> typing.Any:
    return getattr(e, "reason", None) or type(e).__name__


def _volatile(url: str, names: tuple[typing.Any, ...]) -> str:
    """The kind's declared volatile query parameters, substituted by a placeholder."""
    if not names or "?" not in (url or ""):
        return url
    base, q = url.split("?", 1)
    parts = urllib.parse.parse_qsl(q, keep_blank_values=True)
    parts = [(k, "{volatile}" if k in names else v) for k, v in parts]
    return base + "?" + urllib.parse.urlencode(parts, safe="{}")


def _cookie_shape(value: str) -> str:
    """A Set-Cookie line kept as its shape: each cookie's name, its value a placeholder."""
    out = []
    for part in str(value).split(","):
        name = part.split("=", 1)[0].strip()
        if name and ";" not in name and " " not in name:
            out.append(f"{name}={{cookie}}")
    return "; ".join(out)
