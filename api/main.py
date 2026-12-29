"""rakhwala API.

It owns no facts: the device inventory is the sweep's rows in the store and the register is
read from the store. This assembles them and states which is which.

    GET /health        is this process up
    GET /v1/devices    the device table

No login for these reads. That is a decision, not an absence.
"""

import asyncio
import concurrent.futures
import functools
import logging

import act
import actuator
import catalog
import estate
import fastapi
import grid
import listeners
import ownership
import pydantic
import register
import register_publish
import store_cache

import homes
import request_trace

# THE OWNER'S INSTANCE HOLDS THE api KEY: its holds read the register's tables
# with it, and it writes no register table.
register_publish.READ_ONLY = True

log = logging.getLogger("rakhwala")


def attach_app_logging():
    """Give this application's loggers somewhere to write, and say whether it worked.

    Without it every log.info and log.warning in this application is discarded silently,
    including a warning whose entire job is to be seen when something breaks.

    The cause is not a bug in any of those calls. uvicorn configures logging for ITS OWN
    loggers and leaves the root logger without a handler, so a logger this application creates
    resolves to nothing and `logging` drops the record without complaint — the failure mode of
    the logging module is silence, which is the worst possible failure mode for logging.

    So the handlers are BORROWED from `uvicorn.error`, which demonstrably reaches the journal,
    rather than a second handler being installed beside them: one writer to the stream, and no
    guess about where this process's output is meant to go (it is the unit's business, not the
    application's).

    IT RETURNS A VERDICT AND THE CALLER REPORTS IT. A logging fixer that quietly fails leaves
    exactly the state it was written to end, and the next reader has no way to tell a silent
    application from a working one with nothing to say.
    """
    handlers = _effective_handlers(logging.getLogger("uvicorn.error"))
    if not handlers:
        return False
    # Children ('rakhwala.actuator') propagate UP to this logger and stop here, so one
    # attachment covers every sub-logger this application will ever add.
    log.handlers = handlers
    log.setLevel(logging.INFO)
    log.propagate = False
    return True


def _effective_handlers(logger):
    """The handlers a record from this logger would ACTUALLY reach, found the way logging finds them.

    THE FIRST VERSION OF attach_app_logging() ASKED `uvicorn.error` FOR ITS OWN HANDLERS AND GOT
    NONE, so it refused and said so — and it was right to say so and wrong about why. Captured
    from the ground's own venv, applying uvicorn's real LOGGING_CONFIG, rather than reasoned
    about a second time:

        (root)           handlers=0  propagate=True
        uvicorn          handlers=1  propagate=False   <- the handler lives HERE
        uvicorn.error    handlers=0  propagate=True    <- what I asked, and it owns nothing
        uvicorn.access   handlers=1  propagate=False

    `uvicorn.error` emits perfectly well; it just does so through its PARENT. A logger owning no
    handler says nothing about whether its records are seen, and that is the distinction the
    first version missed — which is why its verdict line read NOT ATTACHED on a process whose
    own startup message came out through the very logger it had declared handler-less.

    So this walks the chain exactly as `Logger.callHandlers` does, and stops at a logger that
    does not propagate — because past that point nothing goes anywhere either.
    """
    while logger:
        if logger.handlers:
            return logger.handlers
        if not logger.propagate:
            return []
        logger = logger.parent
    return []

# THREADS OF ITS OWN: synchronous work the process starts for itself
# runs on an executor it owns, never the loop's default executor and never the handler pool.
_OWN_THREADS = concurrent.futures.ThreadPoolExecutor(max_workers=2,
                                                     thread_name_prefix="rakhwala-own")


# Tasks the door owns: an act's entry runs on one, detached from the request, so a caller that
# leaves cancels nothing. Held here so the loop does not collect them mid-flight.
_DETACHED = set()


def _detach(coro):
    task = asyncio.get_running_loop().create_task(coro)
    _DETACHED.add(task)
    task.add_done_callback(_DETACHED.discard)
    return task


app = fastapi.FastAPI(title="rakhwala", version="0.1.0")
# ONE TRACE ID PER REQUEST: in the answer, and on every line logged while serving it.
request_trace.install(app)

@app.on_event("startup")
async def _startup():
    # The prefix goes on first: the application's loggers borrow these same handlers below.
    request_trace.prefix_logging()
    # Wired HERE, not at import: uvicorn configures its own logging before it imports the app
    # on some paths and after on others, and the only moment both are certainly true is
    # startup. The verdict is printed through uvicorn's own logger, which is known to reach
    # the journal — announcing "logging works" through the logging that may not work is the
    # one place this cannot be self-referential.
    logging.getLogger("uvicorn.error").info(
        "rakhwala: application logging %s",
        "attached to uvicorn's handlers" if attach_app_logging()
        else "NOT ATTACHED — uvicorn.error has no handlers; every log line from this "
             "application will be discarded silently")
    # THE OWNER'S NEEDS, BEFORE ANYTHING ELSE STARTS: its world, its
    # owned set and directory, its owned set against the credentials rendered, and every need
    # its role's `required_by` requires here. A refusal stops the process, by name.
    import entry
    import start
    start.enforce(entry.API)
    ownership.load()
    # THE HOLDS ARE WARMED BY THEIR OWN THREADS, started here with
    # nothing held and never by a caller. Their four numbers are graded first: a period at or
    # under its floor, or a budget over its ttl, is red at start by name.
    store_cache.SERVING["on"] = True
    red = [p for h in STORE_HOLDS() for p in h.problems()
           if "requests a day" not in p]
    if red:
        raise RuntimeError("rakhwala: a hold's numbers are red at start: " + "; ".join(red))
    for h in STORE_HOLDS():
        h.start()
    # ONE PROCESS HOLDS EVERY REACH IT OWNS: a loop, a lock, a queue and a session
    # per reach. The pool carries the store holds' tokens until a reach's depth is derived.
    if ownership.owned():
        import owner
        owner.start(ownership.owned(), store_holds=len(STORE_HOLDS()))
    else:
        # A NO-REACH INSTANCE: two holds of the front, warmed by their own threads;
        # it composes nothing and opens no gateway.
        import front
        register.FRONT_SOURCE["on"] = True
        for h in front.holds():
            h.start()


def STORE_HOLDS():
    """The four holds: register-store, estate-store, estate-store-leases and
    actuator-doors."""
    import actuator
    import estate_store
    import register_store
    return (register_store._held, estate_store._held, estate_store._leases_held,
            actuator._held_doors)


# HOW LONG A DOOR TOOK, AND WHETHER IT FINISHED AT ALL.
#
# uvicorn logs a request only when the response is written, so a process that stops answering
# leaves silence indistinguishable from an idle one in its own journal.
#
# So each request is announced at its START when it is slow enough to matter, and again at
# its end with the elapsed time. A request that never finishes leaves the `slow` line
# and no `done` line — which NAMES the door that hung instead of leaving a gap in the log.
# Names and durations only; no bodies, no headers, no values.
SLOW_REQUEST_SECONDS = 3.0


@app.middleware("http")
async def _time_requests(request, call_next):
    import time as _t
    started = _t.monotonic()
    slow = asyncio.get_running_loop().call_later(
        SLOW_REQUEST_SECONDS,
        lambda: log.warning("slow: %s %s still running after %.0fs",
                            request.method, request.url.path, SLOW_REQUEST_SECONDS))
    try:
        return await call_next(request)
    finally:
        slow.cancel()
        took = _t.monotonic() - started
        if took >= SLOW_REQUEST_SECONDS:
            log.warning("slow: %s %s finished in %.1fs",
                        request.method, request.url.path, took)


def _own_world():
    return (__import__("os").environ.get("RAKHWALA_ENVIRONMENT") or "").strip()


def admitted_identity(request, x_client_identity):
    """The identity the listener admitted this request as, or None: the entry's
    forwarded header, the logic peer as this instance's own name, nothing on the anonymous
    listener — where every header typed is ignored."""
    return listeners.identity_of(request.scope.get("client"), x_client_identity, _own_world())


def require_identity(request, x_client_identity, verb=None, target=None):
    """The admitted identity, or the refusal `not-admitted`: an absent identity is
    refused at every identity family, on either listener, before any world is compared."""
    who = admitted_identity(request, x_client_identity)
    if who:
        return who
    why = ("no identity was admitted — this family is the identity listener's: the entry's "
           "verified certificate, or the logic peer by its uid")
    if verb is not None:
        act._journal_refusal("not-admitted", target, verb, why)
    raise _refusal(register.Refused("not-admitted", why))


@app.get("/actuator/info")
async def actuator_info(request: fastapi.Request, x_client_identity: str = fastapi.Header(default="")):
    """What this process is and lacks. Certificate-gated, and it FAILS CLOSED.

    503 when no token is placed, 401 when the wrong one is presented. An unprotected
    reporting endpoint that silently works is how this becomes phpinfo for real, so the
    unconfigured case must refuse rather than serve.
    """
    # THE IDENTITY IS THE LISTENER'S VERDICT: the header is honoured only where
    # the entry is the peer, and the logic peer is this instance's own name.
    x_client_identity = admitted_identity(request, x_client_identity) or ""
    try:
        ok, why, via = actuator.check_caller(x_client_identity)
    except actuator.NotConfigured as e:
        raise fastapi.HTTPException(status_code=503, detail=str(e))
    # THE RAIL IS NAMED, ADMITTED OR NOT. One line per call records which rail carried it,
    # so who uses a rail can be counted.
    # THE CN IS LOGGED: a CN is a NAME, not a secret, and only values are forbidden in the
    # journal. Without the CN the journal can say a certificate was admitted and never which one.
    #
    # It is not caller-supplied, either: nginx CLEARS X-Client-Identity on every request and
    # sets it only from a chain it verified, so what lands here was issued by the home's own CA.
    logging.getLogger("rakhwala.actuator").info(
        "actuator/info %s by %s (%s)", "ADMITTED" if ok else "refused",
        x_client_identity or "no certificate", via)
    if not ok:
        # The reason is named. A door that answers 401 with one sentence for four different
        # refusals makes the caller guess, and the guess is usually "my token is wrong" when
        # the truth was "your certificate is for another world".
        #
        # AND THE STATUS NAMES THE SAME THING THE SENTENCE DOES. A certificate that the CA
        # issued and nginx verified, refused here, is an AUTHORIZATION verdict and must not wear
        # an AUTHENTICATION code. A caller that reads the code before the body — a shell wrapper
        # does — would conclude its certificate never arrived and go looking at nginx, the trust
        # store and the identity directory for a fault that is not there.
        #
        # The split is `via`, which distinguishes "presented a credential this door refused"
        # from "presented nothing at all".
        #
        # 401 only where nothing was presented; 403 where something was and this door said no.
        raise fastapi.HTTPException(
            status_code=401 if via == actuator.NONE else 403, detail=why)
    try:
        # The report reads the checkout with git — subprocesses — so it runs on a thread this
        # process owns, never on the loop and never on the handler pool.
        return await asyncio.get_running_loop().run_in_executor(
            _OWN_THREADS, request_trace.carried(actuator.info))
    except actuator.NotConfigured as e:
        # The handed required-set is a prerequisite of reporting, same posture as the
        # badge: refuse loudly rather than serve a partial page.
        raise fastapi.HTTPException(status_code=503, detail=str(e))


@app.get("/actuator/health")
async def actuator_health():
    return actuator.health()


@app.get("/health")
async def health():
    """Alias — external monitors pull this path.

    Open, unlike /actuator/info: it carries a verdict about this process and nothing
    about what it can reach.
    """
    return actuator.health()


@app.get("/v1/devices")
async def devices():
    return catalog.build()


# ---------------------------------------------------------------- the register
#
# Reads are open, exactly like /v1/devices: rakhwala's page has no login, by decision, and
# the register is what the page shows. The ACTION door below
# is a different door and is gated -- a page that shows you things and a door that moves
# things in the house do not get the same posture because they sit in the same service.


def _warming():
    """Every input with nothing held, as the `{hold, attempt, last_error}` object health serves
: the store holds, and each routed gateway reach with no members reading."""
    out = [h.warming_object() for h in STORE_HOLDS() if h.rows is None]
    import owner
    rt = owner.runtime()
    if rt is not None:
        try:
            gateways = register.members_templates()
        except Exception:                                        # noqa: BLE001
            gateways = {}
        out += [{"hold": r.key, "attempt": r.cycles, "last_error": r.members_error}
                for k, r in sorted(rt.reaches.items()) if k in gateways and r.members is None]
    return out


def _composition_503(e):
    """THE ONE SHAPE EVERY COMPOSITION DOOR'S 503 TAKES: a body of `detail`, the
    sentence, and `warming`, each input with nothing held as its hold object. Answered at once;
    nothing here waits for a hold."""
    import fastapi.responses
    return fastapi.responses.JSONResponse(status_code=503,
                                          content={"detail": str(e), "warming": _warming()})


def _refusal(e):
    """A refusal is a 4xx that NAMES its reason from the register, never a bare 400. It is the
    act's outcome too: `accepted: false` with the refusal's name."""
    return fastapi.HTTPException(status_code=409, detail={"accepted": False, "reason": e.reason,
                                                          "detail": e.detail})


@app.get("/v1/register")
async def register_all():
    try:
        return register.everything()
    except (register.Unreachable, register.NotConfigured) as e:
        return _composition_503(e)
    except register.Unreachable as e:
        # everything() composes devices(), and nothing else catches the refusal it is designed
        # to raise: uncaught, an unreachable gateway is a bare, untyped 500 that reads as "the
        # service is broken". /v1/register/devices names the same cause as a 503. Same cause,
        # same answer.
        raise fastapi.HTTPException(status_code=503, detail=str(e))
    except register.NotConfigured as e:
        raise fastapi.HTTPException(status_code=503, detail=str(e))


@app.get("/v1/register/schema")
async def register_schema():
    return register.schema()


@app.get("/v1/register/devices")
async def register_devices(fresh: bool = False):
    """`fresh=true`: the composition over the store's rows read now (the register job's publish,
    after its before-pass wrote); the families still compose from their held readings."""
    try:
        if fresh:
            # It reads the store before it composes, so it runs off the event loop.
            rows, lost = await asyncio.get_running_loop().run_in_executor(
                _OWN_THREADS, request_trace.carried(functools.partial(register.devices_whole,
                                                                      fresh=True)))
        else:
            rows, lost = register.devices_whole()
    except (register.Unreachable, register.NotConfigured) as e:
        # A store that did not answer is named, never silently omitted -- a short list
        # and a complete list must not look the same.
        return _composition_503(e)
    # A GATEWAY THAT DID NOT ANSWER IS NAMED IN `lost` and its rows are the store's last
    # publish, each marked `$held` -- the answer is whole either way. Another server's
    # gateway is no loss: `another_servers` names it, and its rows are marked `$another_server`.
    return {"devices": rows, "another_servers": register.another_servers(),
            "lost": [{"family": u.get("family"), "reason": u.get("detail"),
                      "types": u.get("categories") or []} for u in lost]}


@app.get("/v1/register/houses")
async def register_houses():
    """The homes, in the order pages show them: the code a device's `house` holds, what a person calls
    the home, and its position as `homes.json` writes it, or null."""
    return {"houses": homes.houses()}


@app.get("/v1/register/partial")
async def register_partial():
    """THE PARTIAL PAIR: the rows that composed, and per lost family its name, its
    reason and the types it fills. For `identity`, `command-check`, `register --check` and the
    grid — readers that run to the end with one family dark and name it. The `register` job's
    publish reads `/v1/register/devices`, where a lost family is its stored rows."""
    try:
        rows, lost = register.devices_partial()
    except (register.Unreachable, register.NotConfigured) as e:
        return _composition_503(e)
    return {"devices": rows, "another_servers": register.another_servers(),
            "lost": [{"family": u.get("family"), "reason": u.get("detail"),
                      "types": u.get("categories") or []} for u in lost]}


def _from_store(name, reader):
    """One information kind, from the store. A store that does not answer is
    a 503 naming it — never an empty list that reads as an empty house."""
    try:
        return {name: reader()}
    except register.Unreachable as e:
        raise fastapi.HTTPException(status_code=503, detail=str(e))


@app.get("/v1/register/things")
async def register_things():
    """Physical items with no network presence — often the larger half of a home."""
    return _from_store("things", register.things)


@app.get("/v1/register/artefacts")
async def register_artefacts():
    """Data and documents. `writer: null` means nothing refreshes it."""
    return _from_store("artefacts", register.artefacts)


@app.get("/v1/register/services")
async def register_services():
    """Outside accounts the houses depend on. Never a secret — auth_ref names a vault item."""
    return _from_store("services", register.services)


@app.get("/v1/register/networks")
async def register_networks():
    """The network segments that can be reached, and those established not to be."""
    return _from_store("networks", register.networks)


@app.get("/v1/register/credentials")
async def register_credentials(request: fastapi.Request,
                               x_client_identity: str = fastapi.Header(default="")):
    """Secret-store item NAMES, never secrets — and an IDENTITY family, unlike every other read here.

    Open reads are for a page showing which devices exist. This endpoint is a different
    animal: rows naming every secret-store item, what each one unlocks, who uses it and which
    items are NOT held. No secret value is in it, and it is
    still a MAP OF WHERE THE SECRETS ARE. So it is read by `rakhwala@<own world>` only,
    on the identity listener; an absent identity is refused `not-admitted`, any other
    name `wrong-world` by name.
    """
    identity = require_identity(request, x_client_identity)
    why = ownership.admit("credentials", identity)
    if why:
        raise _refusal(register.Refused("wrong-world", why))
    return _from_store("credentials", register.credentials)


@app.get("/v1/register/endpoints")
async def register_endpoints():
    """Doors that answer with machine-readable data, whether or not anything drives them."""
    return _from_store("endpoints", register.endpoints)


@app.get("/v1/register/device_types")
async def register_device_types():
    return {"device_types": register.device_types()}


@app.get("/v1/register/drivers")
async def register_drivers():
    return {"drivers": register.drivers()}


@app.get("/v1/register/knowledge")
async def register_knowledge():
    return {"knowledge": register.knowledge()}


# ------------------------------------------------------------ the category grid
#
# One row per device category, one column per house. This door serves the JSON
# because it owns the facts; the surface that RENDERS it is not decided here and must hold no
# second copy of anything in it.
#
# Open, like every other read on this service. `?read=false` returns the structure with no
# driver call at all -- for a caller that wants the shape, and for anyone who would rather
# not have a page refresh ask the houses' gateways.


@app.get("/v1/grid")
async def category_grid(read: bool = True):
    try:
        return grid.build(read=read)
    except register.NotConfigured as e:
        raise fastapi.HTTPException(status_code=503, detail=str(e))
    except register.Unreachable as e:
        # A gateway that did not answer is NAMED. A short grid and a complete one must not
        # look the same -- the same rule /v1/register/devices already applies.
        raise fastapi.HTTPException(status_code=503, detail=str(e))


# ---------------------------------------------------------------- the estate
#
# The container the register sits inside: estate, parties, properties, areas, systems,
# accounts, vendors. Open like the register's reads, and for the same reason. It holds
# no device rows -- a system entry points at the register instead, so there is one copy
# of every fact and the estate is the level above it, not a second version of it.


def _estate_or_503(fn, *a):
    try:
        return fn(*a)
    except estate.NotConfigured as e:
        raise fastapi.HTTPException(status_code=503, detail=str(e))


@app.get("/v1/estate")
async def estate_all():
    return _estate_or_503(estate.everything)


@app.get("/v1/estate/kinds")
async def estate_kinds():
    return _estate_or_503(estate.kinds)


@app.get("/v1/estate/gaps")
async def estate_gaps():
    """What nobody could find, by the entry that should have carried it."""
    return _estate_or_503(estate.gaps)


@app.get("/v1/estate/entry/{key:path}")
async def estate_entry(key: str):
    try:
        return estate.entry(key)
    except estate.NotConfigured as e:
        raise fastapi.HTTPException(status_code=503, detail=str(e))
    except KeyError:
        raise fastapi.HTTPException(status_code=404, detail=f"no estate entry '{key}'")


@app.get("/v1/estate/{kind}")
async def estate_of_kind(kind: str):
    try:
        return estate.of_kind(kind)
    except estate.NotConfigured as e:
        raise fastapi.HTTPException(status_code=503, detail=str(e))
    except KeyError:
        raise fastapi.HTTPException(
            status_code=404,
            detail=f"'{kind}' is not an estate kind — ask /v1/estate/kinds",
        )


# ADDRESSED BY KEY, AND IT IS DECLARED BEFORE THE NAME ROUTE ON PURPOSE — FastAPI matches in
# declaration order and `/v1/state/{device_name}` would otherwise swallow `by-key/...` as a
# device called "by-key". A browser filling grid cells one at a time holds keys and
# not names, and several Lutron outputs can share a name such as `Zone 01`, so those cells cannot be
# addressed by name at all. The same holds for `/v1/act/by-key/...` before `/v1/act/{device_name}`.
def _resolve_key(key):
    """One key resolved from the held inputs that compose it — refused by name when its own
    family's reading is absent or aged, and for no other family's."""
    return register.find_key(key)


async def _fresh_read(identity, device=None, key=None, floor=""):
    """`state(key, fresh=true)` on an owning instance, for an admitted identity: the
    world wall, then the vendor paid on the reach's queue. THE SETTLE READ:
    the floor waived, for the settle measurement after landing — admitted as `act` is and to
    nothing else, never served held."""
    import owner
    if owner.runtime() is None:
        raise _refusal(register.Refused(
            "not-owner", "this instance owns no reach; its fresh reads are the front's"))
    waived = floor == "waived"
    if floor and not waived:
        raise _refusal(register.Refused("bad-parameter", f"floor={floor!r}: the one value is "
                                                         f"`waived`"))
    why = ownership.admit("act" if waived else "fresh", identity)
    if why:
        raise _refusal(register.Refused("wrong-world", why))
    try:
        if device is None:
            device = _resolve_key(key)
        return await owner.fresh_state(device, floor=not waived)
    except register.Refused as e:
        raise _refusal(e)


def _held_arm_retired(fresh, held):
    """The identity family serves the fresh read alone: `fresh=false` names the
    anonymous family that serves the held reading."""
    if not fresh:
        raise _refusal(register.Refused(
            "bad-parameter", f"fresh=false: this family serves the fresh read alone; the held "
                             f"reading is the anonymous {held}"))


async def _forward_fresh(key):
    """A no-reach instance's fresh read: forwarded to the front on a front hold's pool token,
    presenting this instance's identity pair; the front's answer is the answer."""
    import front
    try:
        return await front.forward_fresh(key)
    except front.Busy as e:
        raise _refusal(register.Refused("busy", str(e)))
    except front.Refused as e:
        raise fastapi.HTTPException(status_code=e.status, detail=e.detail)
    except (front.Unreachable, front.NotConfigured) as e:
        raise fastapi.HTTPException(status_code=503, detail=str(e))


@app.get("/v1/state")
async def keyless_state():
    """`state()` with no key: every held reading of every device with its `as_of`,
    from memory, paying no vendor — the partial shape: each lost family named with its reason,
    never refused for one family."""
    import front
    import owner
    if owner.runtime() is None and not ownership.owned():
        try:
            return front.held_keyless()
        except front.NotHeld as e:
            return _composition_503(e)
    import estate_store
    import register_store
    try:
        return owner.keyless_state()
    except (register.Unreachable, register.NotConfigured, register_store.StoreUnavailable,
            estate_store.StoreUnavailable) as e:
        # A store that holds nothing yet is the api warming after a restart: 503, never 500.
        return _composition_503(e)


@app.get("/v1/attention")
async def attention_calls():
    """The devices whose own held readings say they need a person, each with why in plain words. From memory, paying no vendor."""
    import attention
    state = await keyless_state()
    if isinstance(state, fastapi.Response):
        return state
    try:
        rows, _lost = register.devices_partial()
    except (register.Unreachable, register.NotConfigured) as e:
        return _composition_503(e)
    return attention.calls(rows, state)


@app.get("/v1/state/by-key/{key:path}")
async def device_state_by_key(key: str, fresh: bool = False, driver: str | None = None):
    """One key's held reading, anonymous. `fresh=true` is refused
    `bad-parameter`: the fresh read is the identity family `GET /v1/act/by-key/{key}`.
    `driver=<driver>` serves ONE ROUTE's held reading as it is, with that route's own meaning —
    `state(key, driver=…)`, held, no vendor paid."""
    if fresh:
        raise _refusal(register.Refused(
            "bad-parameter", "fresh=true is not served here: the fresh read is the identity "
                             "family GET /v1/act/by-key/{key}"))
    if driver is not None:
        import owner
        if owner.runtime() is None:
            raise _refusal(register.Refused(
                "not-owner", "a route's own reading is the owner's; this instance owns no reach"))
        try:
            return owner.route_state(register.find_key(key), driver)
        except register.Refused as e:
            raise _refusal(e)
        except (register.Unreachable, register.NotConfigured) as e:
            return _composition_503(e)
    try:
        return act.state_by_key(key)
    except register.Refused as e:
        raise _refusal(e)
    except (register.Unreachable, register.NotConfigured) as e:
        return _composition_503(e)


@app.get("/v1/state/{device_name}")
async def device_state(device_name: str):
    try:
        return act.state(device_name)
    except register.Refused as e:
        raise _refusal(e)
    except (register.Unreachable, register.NotConfigured) as e:
        return _composition_503(e)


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


@app.get("/v1/act/by-key/{key:path}")
async def read_state_by_key(key: str, request: fastapi.Request, fresh: bool = True,
                            floor: str = "", x_client_identity: str = fastapi.Header(default="")):
    """`state(key, fresh=true)` by key — the fresh read's identity family, the
    floor-waived arm with it. A NO-REACH INSTANCE FORWARDS BEFORE ADMISSION: it selects on
    the owned set, and an empty one forwards to the front's same family presenting this
    instance's own identity pair; the front decides."""
    _held_arm_retired(fresh, "GET /v1/state/by-key/{key}")
    if not ownership.owned():
        return await _forward_fresh(key)
    identity = require_identity(request, x_client_identity)
    return await _fresh_read(identity, key=key, floor=floor)


@app.get("/v1/act/{device_name}")
async def read_state(device_name: str, request: fastapi.Request, fresh: bool = True,
                     floor: str = "", x_client_identity: str = fastapi.Header(default="")):
    """`state(key, fresh=true)` by name — the fresh read alone; a device's
    held read is the anonymous `/v1/state/{device}`. A no-reach
    instance answers `not-owner` before admission; it forwards by key alone."""
    _held_arm_retired(fresh, "GET /v1/state/{device}")
    if not ownership.owned():
        raise _refusal(register.Refused(
            "not-owner", "this instance owns no reach; its fresh read forwards by key, at "
                         "GET /v1/act/by-key/{key}"))
    identity = require_identity(request, x_client_identity)
    try:
        device = register.find_device(device_name)
    except register.Refused as e:
        raise _refusal(e)
    except (register.Unreachable, register.NotConfigured) as e:
        return _composition_503(e)
    return await _fresh_read(identity, device=device, floor=floor)


@app.get("/v1/recording")
async def recording(request: fastapi.Request, x_client_identity: str = fastapi.Header(default="")):
    """`recording()`: per reach, the latest raw answer for every recording
    key it has exchanged, each with its own `as_of`, substituted — the bytes each driver parsed.
    It moves nothing and pays no vendor. An identity family: the owning agent from any
    world, this instance's own name from its own world; an absent identity — every caller at the
    anonymous listener — refused `not-admitted`."""
    identity = require_identity(request, x_client_identity)
    why = ownership.admit_recording(identity)
    if why:
        logging.getLogger("rakhwala").info("recording refused: %s", why)
        raise _refusal(register.Refused("not-admitted", why))
    import owner
    return owner.recording()


async def _act_on_the_door(body, identity, received):
    """The act's one queue entry and its ledger row — on a task of the door's own."""
    import ledger
    import owner
    device = register.find_key(body.key) if body.key is not None else None
    plan = act.prepare(body.device, body.verb, body.params, route_kind=body.route,
                       confirm=body.confirm, device=device)
    # AN ACT SENT WITH NO `deadline` IS HELD TO ITS DEFAULT: the action's
    # per-reach ceiling less the terms after the write take — except where that ceiling is not yet
    # computed (a listing reach before its first listing), where it is never dropped.
    span = body.deadline if body.deadline is not None else owner.default_deadline(plan)
    deadline = owner.Deadline(span, received) if span is not None else None
    result = await owner.act_entry(plan, wait=body.wait, deadline=deadline)
    dest = result.pop("_dest", None)
    if result.get("accepted"):
        ledger.record(dest, result, identity, body.by)
    return result


@app.post("/v1/act")
async def do_act(body: ActRequest, request: fastapi.Request,
                 x_client_identity: str = fastapi.Header(default=""),
                 authorization: str = fastapi.Header(default="")):
    """One call, one device, one verb. See ACT-API.md for the contract."""
    import time as _t
    received = _t.monotonic()
    # A NO-REACH INSTANCE REFUSES `not-owner` BEFORE RESOLVING THE KEY: before any
    # admission, with the composition unheld, and it forwards nothing.
    if not ownership.owned():
        why = ("this instance owns no reach, so it writes no device — an act is the owner's, "
               "and this instance forwards none")
        act._journal_refusal("not-owner", body.key or body.device, body.verb, why)
        raise _refusal(register.Refused("not-owner", why))
    if authorization.strip():
        # A PERSON'S ACT: a bearer is
        # admitted by person.py or refused — never downgraded to the listener's identity. The world
        # wall is the token's issuer, so ownership.admit's rakhwala@<world> comparison is not asked.
        import person
        try:
            identity = person.admit(authorization)
        except person.NotAdmitted as e:
            act._journal_refusal("not-admitted", body.key or body.device, body.verb, str(e))
            raise _refusal(register.Refused("not-admitted", str(e)))
    else:
        identity = require_identity(request, x_client_identity, verb=body.verb,
                                    target=body.key or body.device)
        why = ownership.admit("act", identity)
        if why:
            act._journal_refusal("wrong-world", body.key or body.device, body.verb, why)
            raise _refusal(register.Refused("wrong-world", why))
    # THE ENTRY RUNS ON A TASK OF THE DOOR'S OWN, DETACHED FROM THE REQUEST: once
    # the write is out the act runs to its verify whoever is listening, and its outcome is the
    # ledger row's. A caller that leaves cancels nothing.
    task = _detach(_act_on_the_door(body, identity, received))
    try:
        return await asyncio.shield(task)
    except register.Refused as e:
        # EVERY REFUSAL IS JOURNALED WITH ITS REASON: the access line says only "409", which
        # leaves nothing naming why a scheduled act was refused.
        act._journal_refusal(e.reason, body.key or body.device, body.verb, e.detail)
        raise _refusal(e)
    except (register.Unreachable, register.NotConfigured) as e:
        # A MISSING VALUE MUST NOT SURFACE AS A BARE 500: 503, named.
        raise fastapi.HTTPException(status_code=503, detail=str(e))
