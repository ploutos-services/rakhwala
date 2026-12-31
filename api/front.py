"""The front's door — what a job reads instead of composing.

THE FRONT COMPOSES; A JOB READS. Composing asks each gateway what it holds, a read on that
reach's one session, so a job composing beside the owner is a second holder of every reach it
touches. The `register` job and the `identity` job are handed the production front's door URL
in every world — one named need, the same in each — and read the composition, the partial
pair and `state()` there, each by its own certificate. They open no gateway.

The URL is handed in, never known (an application must not know its environment): unset
is a refusal by the need's name.
"""
import collections.abc
import json
import os
import ssl
import typing
import urllib.error
import urllib.parse
import urllib.request

import request_trace

if typing.TYPE_CHECKING:
    import store_cache



class NotConfigured(Exception):
    """The front's door URL is not handed to this process."""


class Unreachable(Exception):
    """The front did not answer — `owner-unreachable`."""


class Refused(Exception):
    """The front answered and refused; `status` and `detail` are its own."""

    def __init__(self, status: int, detail: dict[str, typing.Any] | str) -> None:
        super().__init__(f"{status}: {detail}")
        self.status = status
        self.detail = detail


# One literal read, so the manifest's emitter sees the need (an indirect read is invisible).
def url() -> str:
    v = (os.environ.get("RAKHWALA_FRONT_URL") or "").strip().rstrip("/")
    if not v:
        raise NotConfigured(
            "RAKHWALA_FRONT_URL is not set — the production front's door, the same need in "
            "every world. This process reads the composition there and composes "
            "nothing itself.")
    return v


# Every request made of the front, counted for a check that prints its cost.
READS = {"requests": 0}


def identity_context() -> ssl.SSLContext:
    """This instance's own pair, shown at an address that asks who is reading; without ESTATE_IDENTITY_DIR, none is shown."""
    ident = (os.environ.get("ESTATE_IDENTITY_DIR") or "").strip()
    ctx = ssl.create_default_context()
    if ident:
        try:
            ctx.load_cert_chain(os.path.join(ident, "cert.pem"), os.path.join(ident, "key.pem"))
        except OSError as e:
            raise NotConfigured(f"ESTATE_IDENTITY_DIR={ident!r}: its cert.pem and key.pem could not be loaded: {e}") from e
    return ctx


def own_url() -> str:
    """This server's own address, which its own programs ask by name. Literal read, as above."""
    v = (os.environ.get("RAKHWALA_API_URL") or "").strip().rstrip("/")
    if not v:
        raise NotConfigured("RAKHWALA_API_URL is not set — this server's own address")
    return v


def _ask(path: str, timeout: float, context: ssl.SSLContext, headers: dict[str, str], base: str | None = None) -> typing.Any:
    READS["requests"] += 1
    base = base or url()
    req = urllib.request.Request(base + path, method="GET", headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=context) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")[:600]
        try:
            detail = json.loads(body).get("detail", body)
        except ValueError:   # no JSON: the text is the detail
            detail = body
        raise Refused(e.code, detail) from e
    except (urllib.error.URLError, OSError, TimeoutError, ValueError) as e:
        raise Unreachable(f"the front at {base} did not answer {path}: {e}") from e


def get(path: str, timeout: float = 60) -> dict[str, typing.Any]:
    """GET one read at the front, by this instance's own name; the parsed body, or a named failure."""
    return _ask(path, timeout, identity_context(), {})


def own_devices(timeout: float = 30) -> list[dict[str, typing.Any]]:
    """The composition as this server itself serves it, whichever server is its front."""
    return _ask("/v1/register/devices", timeout, identity_context(), {}, own_url())["devices"]


def health(timeout: int = 30) -> dict[str, typing.Any]:
    return get("/actuator/health", timeout=timeout)


def devices(timeout: float = 120, fresh: bool = False) -> list[dict[str, typing.Any]]:
    """The complete composition — `/v1/register/devices` — or Refused (503 while not held).
    `fresh`: composed over the front's store rows read now, not its hold's copy."""
    return get("/v1/register/devices" + ("?fresh=true" if fresh else ""),
               timeout=timeout)["devices"]


def partial(timeout: int = 120) -> tuple[list[dict[str, typing.Any]], list[typing.Any]]:
    """The partial pair: (rows that composed, [{family, reason, types}] per lost family)."""
    body = get("/v1/register/partial", timeout=timeout)
    return body.get("devices") or [], body.get("lost") or []


def state(key: str, timeout: int = 60) -> dict[str, typing.Any]:
    return get("/v1/state/by-key/" + urllib.parse.quote(key, safe=""), timeout=timeout)


# ── A NO-REACH INSTANCE HOLDS WHAT IT FORWARDS ──────────────────────────
#
# Two holds of the front's reads, each with its own ttl, budget, floor,
# thread, and requests a day printed by `--check`: the front's held readings (`state()` with no
# key) and the front's composition, overlay applied on each refresh. The logic is served from
# memory; `fresh=true` alone is forwarded per call, on a pool token counted per front hold.

import logging as _logging

import store_cache as _store_cache

_flog = _logging.getLogger("rakhwala")


class NotHeld(Exception):
    """A front hold holds nothing (or refused a fresh read), named."""


class Busy(Exception):
    """Every front hold's forward token is in flight."""


# THE TWO HOLDS' FOUR NUMBERS: one request a period each. Composition: 300 − 60 − 60 =
# 180s, 480 a day; readings: 120 − 30 − 30 = 60s, 1,440 a day. The ceilings are the numbers.
COMPOSITION_TTL_SECONDS = 300
COMPOSITION_BUDGET_SECONDS = 60
COMPOSITION_REQUEST_TIMEOUT_SECONDS = 60
COMPOSITION_CEILING_REQUESTS_A_DAY = 1000
READINGS_TTL_SECONDS = 120
READINGS_BUDGET_SECONDS = 30
READINGS_REQUEST_TIMEOUT_SECONDS = 30
READINGS_CEILING_REQUESTS_A_DAY = 2000


def _read_composition(budget: float, on_table: collections.abc.Callable[..., typing.Any]) -> list[dict[str, typing.Any]]:
    return devices(timeout=min(COMPOSITION_REQUEST_TIMEOUT_SECONDS, budget))


def _read_readings(budget: float, on_table: collections.abc.Callable[..., typing.Any]) -> dict[str, typing.Any]:
    return get("/v1/state", timeout=min(READINGS_REQUEST_TIMEOUT_SECONDS, budget))


COMPOSITION = _store_cache.Held(
    name="front-composition", read=_read_composition,
    unavailable=lambda why: NotHeld(f"the front's composition {why}"), log=_flog,
    ttl=COMPOSITION_TTL_SECONDS, budget=COMPOSITION_BUDGET_SECONDS,
    floor=COMPOSITION_REQUEST_TIMEOUT_SECONDS, ceiling=COMPOSITION_CEILING_REQUESTS_A_DAY,
    request_timeout=COMPOSITION_REQUEST_TIMEOUT_SECONDS, requests_per_attempt=1, reraise=False)

READINGS = _store_cache.Held(
    name="front-readings", read=_read_readings,
    unavailable=lambda why: NotHeld(f"the front's held readings {why}"), log=_flog,
    ttl=READINGS_TTL_SECONDS, budget=READINGS_BUDGET_SECONDS,
    floor=READINGS_REQUEST_TIMEOUT_SECONDS, ceiling=READINGS_CEILING_REQUESTS_A_DAY,
    request_timeout=READINGS_REQUEST_TIMEOUT_SECONDS, requests_per_attempt=1, reraise=False)


def holds() -> 'tuple[store_cache.Held, store_cache.Held]':
    return (COMPOSITION, READINGS)


def front_field() -> str:
    """`front: held | warming | unreachable | not-composed` — read by no gate, printed by
    `api --check`."""
    st = COMPOSITION.state()
    err = COMPOSITION.last_error
    if st["held"] and READINGS.state()["held"] and not err:
        return "held"
    if isinstance(err, Refused) and err.status == 503:
        return "not-composed"
    if err is not None or READINGS.last_error is not None:
        return "unreachable"
    return "warming"


def held_composition() -> list[dict[str, typing.Any]]:
    """The front's composition, as held — raises NotHeld naming the hold."""
    return COMPOSITION.get()


def held_keyless() -> dict[str, typing.Any]:
    """The front's keyless state, as held, with this instance's `front` verdict beside it."""
    got = dict(READINGS.get())
    got["front"] = front_field()
    return got


NO_OWNER_READING = "no-owner-reading"


def held_state_of(key: str) -> dict[str, typing.Any]:
    """One key's readings from the front's held state; a key the front does not know is
    `(null, null, "no-owner-reading")` — not an error."""
    got = READINGS.get()
    fields = (got.get("readings") or {}).get(key)
    if fields is None:
        return {"key": key, "fields": None,
                "reading": {"value": None, "as_of": None, "source": NO_OWNER_READING}}
    return {"key": key, "fields": fields,
            "state": {f: (c or {}).get("value") for f, c in fields.items()},
            "front": front_field()}


# ── the forwarded fresh read ───────────────────────────────────────────────────────────────
FORWARD = {"in_use": 0}
_POOL = None


def _forward_sync(key: str) -> typing.Any:
    # THE FRONT'S FRESH READ IS ITS IDENTITY FAMILY.
    return _ask("/v1/act/by-key/" + urllib.parse.quote(key, safe=""),
                READINGS_REQUEST_TIMEOUT_SECONDS, identity_context(), request_trace.headers())


async def forward_fresh(key: str) -> typing.Any:
    """One forwarded fresh read on a front hold's pool token — `busy` when every one is in
    flight, never queued."""
    import asyncio

    import reaches
    global _POOL
    if FORWARD["in_use"] >= len(holds()):
        raise Busy(f"all {len(holds())} front-hold token(s) carry a forwarded fresh read")
    if _POOL is None:
        _POOL = reaches.Pool()
    FORWARD["in_use"] += 1
    try:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(_POOL.executor,
                                          request_trace.carried(_forward_sync), key)
    finally:
        FORWARD["in_use"] -= 1
