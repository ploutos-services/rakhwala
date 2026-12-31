"""The one app that every door hangs on, and what the files of doors share: their threads, and the answer of a register that is not composed.

main.py takes the files of doors together. A door that does not say who may use it stops the program there (who_may.every_door).
"""
import asyncio
import collections.abc
import concurrent.futures

import fastapi
import gateway_members
import standing
import who_may

import fault_log
import request_trace

went_on_logger = fault_log.went_on_logger

# THREADS OF ITS OWN: synchronous work the process starts for itself
# runs on an executor it owns, never the loop's default executor and never the handler pool.
_OWN_THREADS = concurrent.futures.ThreadPoolExecutor(max_workers=2,
                                                     thread_name_prefix="rakhwala-own")

# Tasks the door owns: an act's entry runs on one, detached from the request, so a caller that
# leaves cancels nothing. Held here so the loop does not collect them mid-flight.
_DETACHED: set = set()

# The open doors say so. WHY each is open is the home's list of doors to say.
ANYONE = fastapi.Depends(who_may.anyone)
# A read that says something of the homes asks who the caller is.
READER = fastapi.Depends(who_may.reader)

app = fastapi.FastAPI(title="rakhwala", version="0.1.0")
# ONE TRACE ID PER REQUEST: in the answer, and on every line logged while serving it.
request_trace.install(app)


def _detach(coro: collections.abc.Coroutine) -> asyncio.Task:
    task = asyncio.get_running_loop().create_task(coro)
    _DETACHED.add(task)
    task.add_done_callback(_DETACHED.discard)
    return task


def _warming() -> list[dict]:
    """Every input with nothing held, as the `{hold, attempt, last_error}` object health serves:
    the store holds, and each routed gateway reach with no members reading."""
    out = [h.warming_object() for h in standing.STORE_HOLDS() if h.rows is None]
    import owner
    rt = owner.runtime()
    if rt is not None:
        try:
            gateways = gateway_members.members_templates()
        except Exception:
            went_on_logger.exception("door_app: warming")
            gateways = {}
        out += [{"hold": r.key, "attempt": r.cycles, "last_error": r.members_error}
                for k, r in sorted(rt.reaches.items()) if k in gateways and r.members is None]
    return out


def _composition_503(e: Exception) -> fastapi.Response:
    """THE ONE SHAPE EVERY COMPOSITION DOOR'S 503 TAKES: a body of `detail`, the
    sentence, and `warming`, each input with nothing held as its hold object. Answered at once;
    nothing here waits for a hold."""
    import fastapi.responses
    return fastapi.responses.JSONResponse(status_code=503,
                                          content={"detail": str(e), "warming": _warming()})
