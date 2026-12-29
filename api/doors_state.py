"""The doors of a device: its held reading, its fresh read, the recording, and the one act.

THE KEY ROUTE IS DECLARED BEFORE THE NAME ROUTE: the first one that matches answers, and `/v1/state/{device_name}` would take
`by-key/...` for a device of that name.
"""
import asyncio
import typing

import act
import compose
import door_app
import fastapi
import lookup
import ownership
import readings
import refusals
import who_may

_refusal = who_may.refusal


# ADDRESSED BY KEY, AND IT IS DECLARED BEFORE THE NAME ROUTE ON PURPOSE — FastAPI matches in
# declaration order and `/v1/state/{device_name}` would otherwise swallow `by-key/...` as a
# device called "by-key". A browser filling grid cells one at a time holds keys and
# not names, and several Lutron outputs can share a name such as `Zone 01`, so those cells cannot be
# addressed by name at all. The same holds for `/v1/act/by-key/...` before `/v1/act/{device_name}`.
def _resolve_key(key: str | None) -> dict[str, typing.Any]:
    """One key resolved from the held inputs that compose it — refused by name when its own
    family's reading is absent or aged, and for no other family's."""
    return lookup.find_key(key)


async def _fresh_read(device: dict[str, typing.Any] | None = None, key: str | None = None, floor: str = "") -> dict[str, typing.Any]:
    """`state(key, fresh=true)` on an owning instance: the owner's own read, `floor=waived` for the settle measurement
    after landing. Who may ask was decided at the door (who_may.py)."""
    import fresh_reads
    import owner
    if owner.runtime() is None:
        raise _refusal(refusals.Refused(
            "not-owner", "this instance owns no reach; its fresh reads are the front's"))
    try:
        if device is None:
            device = _resolve_key(key)
        return await fresh_reads.fresh_state(device, floor=floor != "waived")
    except refusals.Refused as e:
        raise _refusal(e)


async def _forward_fresh(key: str) -> typing.Any:
    """A no-reach instance's fresh read: forwarded to the front on a front hold's pool token,
    presenting this instance's identity pair; the front's answer is the answer."""
    import front
    try:
        return await front.forward_fresh(key)
    except front.Busy as e:
        raise _refusal(refusals.Refused("busy", str(e)))
    except front.Refused as e:
        raise fastapi.HTTPException(status_code=e.status, detail=e.detail)
    except (front.Unreachable, front.NotConfigured) as e:
        raise fastapi.HTTPException(status_code=503, detail=str(e))


@door_app.app.get("/v1/state", dependencies=[door_app.ANYONE], response_model=None)
async def keyless_state() -> typing.Any:
    """`state()` with no key: every held reading of every device with its `as_of`,
    from memory, paying no vendor — the partial shape: each lost family named with its reason,
    never refused for one family."""
    import front
    import held_readings
    import owner
    if owner.runtime() is None and not ownership.owned():
        try:
            return front.held_keyless()
        except front.NotHeld as e:
            return door_app._composition_503(e)
    import estate_store
    import register_store
    try:
        return held_readings.keyless_state()
    except (refusals.Unreachable, refusals.NotConfigured, register_store.StoreUnavailable,
            estate_store.StoreUnavailable) as e:
        # A store that holds nothing yet is the api warming after a restart: 503, never 500.
        return door_app._composition_503(e)


@door_app.app.get("/v1/attention", dependencies=[door_app.ANYONE], response_model=None)
async def attention_calls() -> typing.Any:
    """The devices whose own held readings say they need a person, each with why in plain words. From memory, paying no vendor."""
    import attention
    state = await keyless_state()
    if isinstance(state, fastapi.Response):
        return state
    try:
        rows, _lost = compose.devices_partial()
    except (refusals.Unreachable, refusals.NotConfigured) as e:
        return door_app._composition_503(e)
    return attention.calls(rows, state)


@door_app.app.get("/v1/state/by-key/{key:path}", dependencies=[door_app.ANYONE], response_model=None)
async def device_state_by_key(key: str, fresh: bool = False, driver: str | None = None) -> typing.Any:
    """One key's held reading, anonymous. `fresh=true` is refused
    `bad-parameter`: the fresh read is the identity family `GET /v1/act/by-key/{key}`.
    `driver=<driver>` serves ONE ROUTE's held reading as it is, with that route's own meaning —
    `state(key, driver=…)`, held, no vendor paid."""
    if fresh:
        raise _refusal(refusals.Refused(
            "bad-parameter", "fresh=true is not served here: the fresh read is the identity "
                             "family GET /v1/act/by-key/{key}"))
    if driver is not None:
        import held_readings
        import owner
        if owner.runtime() is None:
            raise _refusal(refusals.Refused(
                "not-owner", "a route's own reading is the owner's; this instance owns no reach"))
        try:
            return held_readings.route_state(lookup.find_key(key), driver)
        except refusals.Refused as e:
            raise _refusal(e)
        except (refusals.Unreachable, refusals.NotConfigured) as e:
            return door_app._composition_503(e)
    try:
        return readings.state_by_key(key)
    except refusals.Refused as e:
        raise _refusal(e)
    except (refusals.Unreachable, refusals.NotConfigured) as e:
        return door_app._composition_503(e)


@door_app.app.get("/v1/state/{device_name}", dependencies=[door_app.ANYONE], response_model=None)
async def device_state(device_name: str) -> typing.Any:
    try:
        return readings.state(device_name)
    except refusals.Refused as e:
        raise _refusal(e)
    except (refusals.Unreachable, refusals.NotConfigured) as e:
        return door_app._composition_503(e)


@door_app.app.get("/v1/act/by-key/{key:path}", response_model=None)
async def read_state_by_key(key: str, floor: str = "",
                            _identity: str | None = fastapi.Depends(who_may.fresh_read_or_front)) -> dict[str, typing.Any]:
    """`state(key, fresh=true)` by key — the fresh read's identity family, the
    floor-waived arm with it. A NO-REACH INSTANCE FORWARDS BEFORE ADMISSION: it selects on
    the owned set, and an empty one forwards to the front's same family presenting this
    instance's own identity pair; the front decides."""
    if not ownership.owned():
        return await _forward_fresh(key)
    return await _fresh_read(key=key, floor=floor)


@door_app.app.get("/v1/act/{device_name}", response_model=None)
async def read_state(device_name: str, floor: str = "", _identity: str = fastapi.Depends(who_may.fresh_read)) -> typing.Any:
    """`state(key, fresh=true)` by name — the fresh read alone; a device's
    held read is the anonymous `/v1/state/{device}`. A no-reach
    instance answers `not-owner` before admission; it forwards by key alone."""
    try:
        device = lookup.find_device(device_name)
    except refusals.Refused as e:
        raise _refusal(e)
    except (refusals.Unreachable, refusals.NotConfigured) as e:
        return door_app._composition_503(e)
    return await _fresh_read(device=device, floor=floor)


@door_app.app.get("/v1/recording", dependencies=[fastapi.Depends(who_may.recording)], response_model=None)
async def recording() -> dict[str, dict[str, dict[str, typing.Any]]]:
    """`recording()`: per reach, the latest raw answer for every recording
    key it has exchanged, each with its own `as_of`, substituted — the bytes each driver parsed.
    It moves nothing and pays no vendor. An identity family: the owning agent from any
    world, this instance's own name from its own world; an absent identity — every caller at the
    anonymous listener — refused `not-admitted`."""
    import held_readings
    return held_readings.recording()


async def _act_on_the_door(body: 'who_may.ActRequest', identity: str, received: float) -> dict[str, typing.Any]:
    """The act's one queue entry and its ledger row — on a task of the door's own."""
    import acts
    import ledger
    device = lookup.find_key(body.key) if body.key is not None else None
    plan = act.prepare(body.device, body.verb, body.params, route_kind=body.route,
                       confirm=body.confirm, device=device)
    # AN ACT SENT WITH NO `deadline` IS HELD TO ITS DEFAULT: the action's
    # per-reach ceiling less the terms after the write take — except where that ceiling is not yet
    # computed (a listing reach before its first listing), where it is never dropped.
    span = body.deadline if body.deadline is not None else acts.default_deadline(plan)
    deadline = acts.Deadline(span, received) if span is not None else None
    result = await acts.act_entry(plan, wait=body.wait, deadline=deadline)
    dest = result.pop("_dest", None)
    if result.get("accepted"):
        ledger.record(dest, result, identity, body.by)
    return result


@door_app.app.post("/v1/act", response_model=None)
async def do_act(body: who_may.ActRequest, request: fastapi.Request,
                 identity: str = fastapi.Depends(who_may.act)) -> dict[str, typing.Any]:
    """One call, one device, one verb. See ACT-API.md for the contract."""
    # THE ENTRY RUNS ON A TASK OF THE DOOR'S OWN, DETACHED FROM THE REQUEST: once
    # the write is out the act runs to its verify whoever is listening, and its outcome is the
    # ledger row's. A caller that leaves cancels nothing.
    task = door_app._detach(_act_on_the_door(body, identity, request.state.received))
    try:
        return await asyncio.shield(task)
    except refusals.Refused as e:
        # EVERY REFUSAL IS JOURNALED WITH ITS REASON: the access line says only "409", which
        # leaves nothing naming why a scheduled act was refused.
        act._journal_refusal(e.reason, body.key or body.device, body.verb, e.detail)
        raise _refusal(e)
    except (refusals.Unreachable, refusals.NotConfigured) as e:
        # A MISSING VALUE MUST NOT SURFACE AS A BARE 500: 503, named.
        raise fastapi.HTTPException(status_code=503, detail=str(e))
