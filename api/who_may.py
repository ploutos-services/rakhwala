"""Who may use each door of the API: every door names one of these policies where it is declared, and the policy has
decided before the door's handler runs. A handler never asks who the caller is.

A policy is a FastAPI dependency. It answers the admitted identity, or raises the refusal and writes its journal line.
Its `asks` says in words what it asks of a caller; the home's list of doors is made from it.
"""
import asyncio
import collections.abc
import concurrent.futures
import logging
import os
import time
import typing

import act as _act
import actuator
import fastapi
import fastapi.routing
import listeners
import ownership
import pydantic
import reads
import refusals
import standing

CERTIFICATE = "identity:estate-CA client certificate"
CERTIFICATE_OR_PERSON = ("identity+bearer:estate-CA client certificate or a person's door token "
                         "(aud rakhwala, role operator on client rakhwala)")
READER = ("identity+bearer:estate-CA client certificate of a named reader, or a person's door token "
          "(aud rakhwala, role operator or viewer on client rakhwala)")
OPEN = "open"

# FastAPI's own pages: the list of the doors and what each takes. No reading, no name of a device and no key is in them.
PAGES = {"/openapi.json": "openapi", "/docs": "swagger_ui_html", "/docs/oauth2-redirect": "swagger_ui_redirect",
         "/redoc": "redoc_html"}


class ActRequest(pydantic.BaseModel):
    # BY KEY OR BY NAME: `key` is resolved exactly, before the name arm a person
    # uses, and a key no device carries is `no-such-device`. A rule acts by key.
    key: str | None = None
    device: str | None = None
    verb: str
    params: dict = {}
    route: str | None = None
    confirm: bool = False
    wait: bool = True
    # The caller's own word for what it is (`arrive`, `presence`, `command-check`), recorded on
    # the ledger row beside the admitted identity and never read for admission.
    by: str = "act-door"
    # A SPAN IN SECONDS FROM THE DOOR'S RECEIPT, tested at every take before the
    # write. Absent, it is the action's default — its per-reach ceiling less the terms after the
    # write take — or, where that ceiling is not yet computed, never dropped.
    deadline: float | None = None


def refusal(e: 'refusals.Refused') -> typing.Any:
    """A refusal is a 4xx that NAMES its reason from the register, never a bare 400. It is the
    act's outcome too: `accepted: false` with the refusal's name."""
    return fastapi.HTTPException(status_code=409, detail={"accepted": False, "reason": e.reason,
                                                          "detail": e.detail})


def _refuse(reason: str, why: str) -> typing.Any:
    return refusal(refusals.Refused(reason, why))


def policy(asks: str) -> collections.abc.Callable[..., typing.Any]:
    def mark(fn: typing.Any) -> collections.abc.Callable[..., typing.Any]:
        fn.asks = asks
        return fn
    return mark


# ── the identity, as the listener settled it ──────────────────────────────────────────────────

def admitted_identity(request: typing.Any, x_client_identity: str) -> str | None:
    """The identity the listener admitted this request as, or None: the entry's
    forwarded header, the logic peer as this instance's own name, nothing on the anonymous
    listener — where every header typed is ignored."""
    return listeners.identity_of(request.scope.get("client"), x_client_identity,
                                 (os.environ.get("RAKHWALA_ENVIRONMENT") or "").strip())


def require_identity(request: typing.Any, x_client_identity: str, verb: str | None = None, target: str | None = None) -> str:
    """The admitted identity, or the refusal `not-admitted`: an absent identity is
    refused at every identity family, on either listener, before any world is compared."""
    who = admitted_identity(request, x_client_identity)
    if who:
        return who
    why = ("no identity was admitted — this family is the identity listener's: the entry's "
           "verified certificate, or the logic peer by its uid")
    if verb is not None:
        _act._journal_refusal("not-admitted", target, verb, why)
    raise _refuse("not-admitted", why)


# ── the policies ──────────────────────────────────────────────────────────────────────────────

@policy(OPEN)
async def anyone() -> None:
    """Every caller. The home's list says why each such door is open and what it discloses."""


# A bearer may need the sign-in door's keys, which is a request of its own: it waits here and never on the loop.
_SIGN_IN = concurrent.futures.ThreadPoolExecutor(max_workers=2, thread_name_prefix="rakhwala-sign-in")


@policy(READER)
async def reader(request: fastapi.Request, x_client_identity: str = fastapi.Header(default=""),
                 authorization: str = fastapi.Header(default="")) -> str | None:
    """A read that says something of the homes: a program by its certificate or a rule by its socket
    (ownership.admit_reader), or a person who may command or only look. A bearer that fails is not tried as a
    certificate. Where the reads are only watched, a caller this refuses is answered and written down (reads.py)."""
    identity = admitted_identity(request, x_client_identity) or ""
    if authorization.strip():
        import person
        try:
            return await asyncio.get_running_loop().run_in_executor(
                _SIGN_IN, person.admit, authorization, None, person.READERS)
        except person.NotAdmitted as e:
            identity, why = "a person's token", str(e)
    else:
        refused = ownership.admit_reader(identity)
        if refused is None:
            return identity
        why = refused
    if not reads.watching():
        raise _refuse("not-admitted", why)
    reads.unnamed(reads.came_from(request.scope.get("client"), request.headers), request.scope["route"].path, identity, why)
    return None


@policy(CERTIFICATE)
async def watcher(request: fastapi.Request, x_client_identity: str = fastapi.Header(default="")) -> str:
    """`monitoring`, the auditor, or this application itself (actuator.check_caller). It fails closed: 401 where nothing
    was presented, 403 where a certificate was and this door says no, so a caller that reads the code alone does not go
    looking for a fault in the edge."""
    identity = admitted_identity(request, x_client_identity) or ""
    try:
        ok, why, via = actuator.check_caller(identity)
    except standing.NotConfigured as e:
        raise fastapi.HTTPException(status_code=503, detail=str(e))
    # The CN is a name and no secret, issued by the home's own CA: the line says which certificate was admitted.
    logging.getLogger("rakhwala.actuator").info(
        "actuator/info %s by %s (%s)", "ADMITTED" if ok else "refused", identity or "no certificate", via)
    if not ok:
        raise fastapi.HTTPException(status_code=401 if via == actuator.NONE else 403, detail=why)
    return identity


@policy(CERTIFICATE)
async def credentials(request: fastapi.Request, x_client_identity: str = fastapi.Header(default="")) -> str:
    """`rakhwala@<own world>` alone: the rows are a map of where the secrets are."""
    identity = require_identity(request, x_client_identity)
    why = ownership.admit("credentials", identity)
    if why:
        raise _refuse("wrong-world", why)
    return identity


@policy(CERTIFICATE)
async def recording(request: fastapi.Request, x_client_identity: str = fastapi.Header(default="")) -> str:
    """The owning agent from any world, this instance's own name from its own world."""
    identity = require_identity(request, x_client_identity)
    why = ownership.admit_recording(identity)
    if why:
        logging.getLogger("rakhwala").info("recording refused: %s", why)
        raise _refuse("not-admitted", why)
    return identity


def _held_arm_retired(fresh: bool, held: str) -> None:
    """The identity family serves the fresh read alone: `fresh=false` names the
    family that serves the held reading."""
    if not fresh:
        raise _refuse("bad-parameter", f"fresh=false: this family serves the fresh read alone; the held "
                                       f"reading is {held}")


def _fresh(request: typing.Any, x_client_identity: str, floor: str) -> str:
    """The fresh read, and with `floor=waived` the settle measurement after landing, which is admitted as an act is."""
    identity = require_identity(request, x_client_identity)
    waived = floor == "waived"
    if floor and not waived:
        raise _refuse("bad-parameter", f"floor={floor!r}: the one value is `waived`")
    why = ownership.admit("act" if waived else "fresh", identity)
    if why:
        raise _refuse("wrong-world", why)
    return identity


@policy(CERTIFICATE)
async def fresh_read(request: fastapi.Request, fresh: bool = True, floor: str = "",
                     x_client_identity: str = fastapi.Header(default="")) -> str:
    """The fresh read by name. An instance that owns no reach answers `not-owner` before admission."""
    _held_arm_retired(fresh, "GET /v1/state/{device}")
    if not ownership.owned():
        raise _refuse("not-owner", "this instance owns no reach; its fresh read forwards by key, at "
                                   "GET /v1/act/by-key/{key}")
    return _fresh(request, x_client_identity, floor)


@policy(CERTIFICATE)
async def fresh_read_or_front(request: fastapi.Request, fresh: bool = True, floor: str = "",
                              x_client_identity: str = fastapi.Header(default="")) -> str | None:
    """The fresh read by key. AN INSTANCE THAT OWNS NO REACH ADMITS EVERY CALLER: it forwards to the front's same door
    with this instance's own pair, and the front decides."""
    _held_arm_retired(fresh, "GET /v1/state/by-key/{key}")
    if not ownership.owned():
        return None
    return _fresh(request, x_client_identity, floor)


@policy(CERTIFICATE_OR_PERSON)
async def act(body: ActRequest, request: fastapi.Request, x_client_identity: str = fastapi.Header(default=""),
              authorization: str = fastapi.Header(default="")) -> str:
    """One act: a person by a bearer token, or this application in its own world."""
    request.state.received = time.monotonic()      # the act's deadline counts from here, admission included
    target = body.key or body.device
    # A NO-REACH INSTANCE REFUSES `not-owner` BEFORE RESOLVING THE KEY: before any
    # admission, with the composition unheld, and it forwards nothing.
    if not ownership.owned():
        why = ("this instance owns no reach, so it writes no device — an act is the owner's, "
               "and this instance forwards none")
        _act._journal_refusal("not-owner", target, body.verb, why)
        raise _refuse("not-owner", why)
    if authorization.strip():
        # A PERSON'S ACT: a bearer is
        # admitted by person.py or refused — never downgraded to the listener's identity. The world
        # wall is the token's issuer, so ownership.admit's rakhwala@<world> comparison is not asked.
        import person
        try:
            return person.admit(authorization)
        except person.NotAdmitted as e:
            _act._journal_refusal("not-admitted", target, body.verb, str(e))
            raise _refuse("not-admitted", str(e))
    identity = require_identity(request, x_client_identity, verb=body.verb, target=target)
    wall = ownership.admit("act", identity)
    if wall:
        _act._journal_refusal("wrong-world", target, body.verb, wall)
        raise _refuse("wrong-world", wall)
    return identity


# ── no door without one ───────────────────────────────────────────────────────────────────────

class NoPolicy(Exception):
    """A door that does not say who may use it. The program does not start."""


def every_door(app: typing.Any) -> list[tuple[str, list[str], typing.Any]]:
    """[(path, methods, policy)] of every door, or NoPolicy naming the first that has none, has two, is declared
    twice (the first would answer, whatever the second says), or is a kind of route no policy can stand before (a mounted app,
    a plain route, a websocket)."""
    out: list = []
    seen: set = set()
    for r in app.routes:
        path = getattr(r, "path", None) or repr(r)
        if not isinstance(r, fastapi.routing.APIRoute):
            if path in PAGES and getattr(r, "name", None) == PAGES[path]:
                continue
            raise NoPolicy(f"{path} is a {type(r).__name__}, and no policy can stand before one: declare it as a door")
        methods = sorted(r.methods or ())
        twice = seen & {(m, path) for m in methods}
        if twice:
            raise NoPolicy(f"{'/'.join(methods)} {path} is declared twice")
        seen |= {(m, path) for m in methods}
        mine = [d.call for d in r.dependant.dependencies if hasattr(d.call, "asks")]
        if len(mine) != 1:
            raise NoPolicy(f"{'/'.join(methods)} {path} names {len(mine) or 'no'} "
                           f"polic{'y' if len(mine) == 1 else 'ies'} of who_may.py, and every door names one")
        out.append((path, methods, mine[0]))
    return out
