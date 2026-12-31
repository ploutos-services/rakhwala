"""The doors that read the register and the grid.

They ask who the caller is, but for the two that hold no home's facts: the kinds of device, and the shape of the lists. The one
that names where the secrets are is for this application alone.
"""
import asyncio
import collections.abc
import functools
import typing

import compose
import door_app
import fastapi
import gateway_members
import grid
import refusals
import register
import who_may

import homes
import request_trace


@door_app.app.get("/v1/register", dependencies=[door_app.READER], response_model=None)
async def register_all() -> typing.Any:
    try:
        return compose.everything()
    except (refusals.Unreachable, refusals.NotConfigured) as e:
        return door_app._composition_503(e)


@door_app.app.get("/v1/register/schema", dependencies=[door_app.ANYONE], response_model=None)
async def register_schema() -> typing.Any:
    return register.schema()


@door_app.app.get("/v1/register/devices", dependencies=[door_app.READER], response_model=None)
async def register_devices(fresh: bool = False) -> typing.Any:
    """`fresh=true`: the composition over the store's rows read now (the register job's publish,
    after its before-pass wrote); the families still compose from their held readings."""
    try:
        if fresh:
            # It reads the store before it composes, so it runs off the event loop.
            rows, lost = await asyncio.get_running_loop().run_in_executor(
                door_app._OWN_THREADS, request_trace.carried(functools.partial(compose.devices_whole,
                                                                      fresh=True)))
        else:
            rows, lost = compose.devices_whole()
    except (refusals.Unreachable, refusals.NotConfigured) as e:
        # A store that did not answer is named, never silently omitted -- a short list
        # and a complete list must not look the same.
        return door_app._composition_503(e)
    # A GATEWAY THAT DID NOT ANSWER IS NAMED IN `lost` and its rows are the store's last
    # publish, each marked `$held` -- the answer is whole either way. Another server's
    # gateway is no loss: `another_servers` names it, and its rows are marked `$another_server`.
    return {"devices": rows, "another_servers": gateway_members.another_servers(),
            "lost": [{"family": u.get("family"), "reason": u.get("detail"),
                      "types": u.get("categories") or []} for u in lost]}


@door_app.app.get("/v1/register/houses", dependencies=[door_app.READER], response_model=None)
async def register_houses() -> dict[str, list[dict[str, typing.Any]]]:
    """The homes, in the order pages show them: the code a device's `house` holds, what a person calls
    the home, and its position as `homes.json` writes it, or null."""
    return {"houses": homes.houses()}


@door_app.app.get("/v1/register/partial", dependencies=[door_app.READER], response_model=None)
async def register_partial() -> typing.Any:
    """THE PARTIAL PAIR: the rows that composed, and per lost family its name, its
    reason and the types it fills. For `identity`, `command-check`, `register --check` and the
    grid — readers that run to the end with one family dark and name it. The `register` job's
    publish reads `/v1/register/devices`, where a lost family is its stored rows."""
    try:
        rows, lost = compose.devices_partial()
    except (refusals.Unreachable, refusals.NotConfigured) as e:
        return door_app._composition_503(e)
    return {"devices": rows, "another_servers": gateway_members.another_servers(),
            "lost": [{"family": u.get("family"), "reason": u.get("detail"),
                      "types": u.get("categories") or []} for u in lost]}


def _from_store(name: str, reader: collections.abc.Callable[..., typing.Any]) -> dict[str, list[dict[str, typing.Any]]]:
    """One information kind, from the store. A store that does not answer is
    a 503 naming it — never an empty list that reads as an empty house."""
    try:
        return {name: reader()}
    except refusals.Unreachable as e:
        raise fastapi.HTTPException(status_code=503, detail=str(e))


@door_app.app.get("/v1/register/things", dependencies=[door_app.READER], response_model=None)
async def register_things() -> typing.Any:
    """Physical items with no network presence — often the larger half of a home."""
    return _from_store("things", register.things)


@door_app.app.get("/v1/register/artefacts", dependencies=[door_app.READER], response_model=None)
async def register_artefacts() -> typing.Any:
    """Data and documents. `writer: null` means nothing refreshes it."""
    return _from_store("artefacts", register.artefacts)


@door_app.app.get("/v1/register/services", dependencies=[door_app.READER], response_model=None)
async def register_services() -> typing.Any:
    """Outside accounts the houses depend on. Never a secret — auth_ref names a vault item."""
    return _from_store("services", register.services)


@door_app.app.get("/v1/register/networks", dependencies=[door_app.READER], response_model=None)
async def register_networks() -> typing.Any:
    """The network segments that can be reached, and those established not to be."""
    return _from_store("networks", register.networks)


@door_app.app.get("/v1/register/credentials", dependencies=[fastapi.Depends(who_may.credentials)], response_model=None)
async def register_credentials() -> dict[str, list[dict[str, typing.Any]]]:
    """Secret-store item NAMES, never secrets — and an IDENTITY family, unlike every other read here.

    Open reads are for a page showing which devices exist. This endpoint is a different
    animal: rows naming every secret-store item, what each one unlocks, who uses it and which
    items are NOT held. No secret value is in it, and it is
    still a MAP OF WHERE THE SECRETS ARE. So it is read by `rakhwala@<own world>` only,
    on the identity listener; an absent identity is refused `not-admitted`, any other
    name `wrong-world` by name.
    """
    return _from_store("credentials", register.credentials)


@door_app.app.get("/v1/register/endpoints", dependencies=[door_app.READER], response_model=None)
async def register_endpoints() -> typing.Any:
    """Doors that answer with machine-readable data, whether or not anything drives them."""
    return _from_store("endpoints", register.endpoints)


@door_app.app.get("/v1/register/device_types", dependencies=[door_app.ANYONE], response_model=None)
async def register_device_types() -> dict[str, typing.Any]:
    return _from_store("device_types", register.device_types)


@door_app.app.get("/v1/register/drivers", dependencies=[door_app.READER], response_model=None)
async def register_drivers() -> dict[str, typing.Any]:
    return _from_store("drivers", register.drivers)


@door_app.app.get("/v1/register/knowledge", dependencies=[door_app.READER], response_model=None)
async def register_knowledge() -> dict[str, typing.Any]:
    return _from_store("knowledge", register.knowledge)


@door_app.app.get("/v1/grid", dependencies=[door_app.READER], response_model=None)
async def category_grid(read: bool = True) -> typing.Any:
    try:
        return grid.build(read=read)
    except refusals.NotConfigured as e:
        raise fastapi.HTTPException(status_code=503, detail=str(e))
    except refusals.Unreachable as e:
        # A gateway that did not answer is NAMED. A short grid and a complete one must not
        # look the same -- the same rule /v1/register/devices already applies.
        raise fastapi.HTTPException(status_code=503, detail=str(e))
