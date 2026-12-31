"""The doors that read the estate: the container the register sits inside, its parties, properties, areas, systems, accounts and vendors.

Open like the register's reads. It holds no device rows: a system entry points at the register, so there is one copy of every fact.
"""
import typing

import door_app
import estate
import fastapi


def _estate_or_503(fn: typing.Any, *a: typing.Any) -> typing.Any:
    try:
        return fn(*a)
    except estate.NotConfigured as e:
        raise fastapi.HTTPException(status_code=503, detail=str(e))


@door_app.app.get("/v1/estate", dependencies=[door_app.READER], response_model=None)
async def estate_all() -> typing.Any:
    return _estate_or_503(estate.everything)


@door_app.app.get("/v1/estate/kinds", dependencies=[door_app.READER], response_model=None)
async def estate_kinds() -> typing.Any:
    return _estate_or_503(estate.kinds)


@door_app.app.get("/v1/estate/gaps", dependencies=[door_app.READER], response_model=None)
async def estate_gaps() -> typing.Any:
    """What nobody could find, by the entry that should have carried it."""
    return _estate_or_503(estate.gaps)


@door_app.app.get("/v1/estate/entry/{key:path}", dependencies=[door_app.READER], response_model=None)
async def estate_entry(key: str) -> typing.Any:
    try:
        return estate.entry(key)
    except estate.NotConfigured as e:
        raise fastapi.HTTPException(status_code=503, detail=str(e))
    except KeyError:
        raise fastapi.HTTPException(status_code=404, detail=f"no estate entry '{key}'")


@door_app.app.get("/v1/estate/{kind}", dependencies=[door_app.READER], response_model=None)
async def estate_of_kind(kind: str) -> typing.Any:
    try:
        return estate.of_kind(kind)
    except estate.NotConfigured as e:
        raise fastapi.HTTPException(status_code=503, detail=str(e))
    except KeyError:
        raise fastapi.HTTPException(
            status_code=404,
            detail=f"'{kind}' is not an estate kind — ask /v1/estate/kinds",
        )
