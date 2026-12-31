"""rakhwala API.

It owns no facts: the device inventory is the sweep's rows in the store and the register is
read from the store. This assembles them and states which is which.

    GET /health        is this process up
    GET /v1/devices    the device table

The other doors are in doors_register, doors_estate and doors_state.

Every door names who may use it (who_may.py). A read that says something of the homes is for a caller with a name; how this
server is, and the kinds of device there are, is for anybody.
"""

import asyncio
import collections.abc
import logging
import typing

import actuator
import catalog
import compose
import door_app
import doors_estate
import doors_register
import doors_state
import fastapi
import fastapi.routing
import ownership
import refusals
import register_publish
import standing
import store_cache
import who_may

import fault_log
import request_trace

logger = fault_log.logger

# THE OWNER'S INSTANCE HOLDS THE api KEY: its holds read the register's tables
# with it, and it writes no register table.
register_publish.READ_ONLY = True

log = logging.getLogger("rakhwala")


def attach_app_logging() -> bool:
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


def _effective_handlers(logger: typing.Any) -> list[typing.Any]:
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


app = door_app.app      # uvicorn is given `main:app`

@app.on_event("startup")
async def _startup() -> None:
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
    who_may.every_door(app)
    ownership.load()
    # THE HOLDS ARE WARMED BY THEIR OWN THREADS, started here with
    # nothing held and never by a caller. Their four numbers are graded first: a period at or
    # under its floor, or a budget over its ttl, is red at start by name.
    store_cache.SERVING["on"] = True
    red = [p for h in standing.STORE_HOLDS() for p in h.problems()
           if "requests a day" not in p]
    if red:
        raise RuntimeError("rakhwala: a hold's numbers are red at start: " + "; ".join(red))
    for h in standing.STORE_HOLDS():
        h.start()
    # ONE PROCESS HOLDS EVERY REACH IT OWNS: a loop, a lock, a queue and a session
    # per reach. The pool carries the store holds' tokens until a reach's depth is derived.
    owned = ownership.owned()
    if owned:
        import owner
        owner.start(owned, store_holds=len(standing.STORE_HOLDS()))
    else:
        # A NO-REACH INSTANCE: two holds of the front, warmed by their own threads;
        # it composes nothing and opens no gateway.
        import front
        compose.FRONT_SOURCE["on"] = True
        for h in front.holds():
            h.start()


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
async def _time_requests(request: typing.Any, call_next: collections.abc.Callable[..., typing.Any]) -> typing.Any:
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


@app.get("/actuator/info", dependencies=[fastapi.Depends(who_may.watcher)], response_model=None)
async def actuator_info() -> dict[str, typing.Any]:
    """What this process is and lacks: 503 where the ground has not handed it what the report needs."""
    try:
        # The report reads the checkout with git — subprocesses — so it runs on a thread this
        # process owns, never on the loop and never on the handler pool.
        return await asyncio.get_running_loop().run_in_executor(
            door_app._OWN_THREADS, request_trace.carried(actuator.info))
    except standing.NotConfigured as e:
        # The handed required-set is a prerequisite of reporting, same posture as the
        # badge: refuse loudly rather than serve a partial page.
        raise fastapi.HTTPException(status_code=503, detail=str(e))


@app.get("/actuator/health", dependencies=[door_app.ANYONE], response_model=None)
async def actuator_health() -> dict[str, typing.Any]:
    return actuator.health()


@app.get("/health", dependencies=[door_app.ANYONE], response_model=None)
async def health() -> typing.Any:
    """Alias — external monitors pull this path.

    Open, unlike /actuator/info: it carries a verdict about this process and nothing
    about what it can reach.
    """
    return actuator.health()


@app.get("/v1/devices", dependencies=[door_app.READER], response_model=None)
async def devices() -> typing.Any:
    try:
        return catalog.build()
    except (refusals.Unreachable, refusals.NotConfigured) as e:
        return door_app._composition_503(e)


# EVERY FILE OF DOORS HANGS ITS OWN ON THE APP WHEN IT IS READ. One that hung none would leave doors unanswered in silence.
for part in (doors_estate, doors_register, doors_state):
    if not any(isinstance(r, fastapi.routing.APIRoute) and r.endpoint.__module__ == part.__name__ for r in app.routes):
        raise RuntimeError(f"rakhwala: {part.__name__} hung no door on the app")
who_may.every_door(app)      # a door that does not say who may use it stops the program here
