"""`state(key, fresh=true)` and every read on an act's path: an entry on the reach's queue, a pool token, one exchange. Inside the
reach's floor the held reading is served, the floor named.
"""
import time
import typing

import exchanges
import held_readings
import listings
import owner
import reaches as _reaches

import fault_log

if typing.TYPE_CHECKING:
    import acts
    import reaches


logger = fault_log.logger


def _floor_holds(reach: 'reaches.Reach', device_key: str, now: float | None = None) -> bool:
    floor = (owner.register_store_reaches().get(reach.key) or {}).get("min_period_seconds")
    if not floor:
        return False
    last = reach.last_answered.get(device_key)
    if last is None:
        return False
    wrote = reach.last_write.get(device_key)
    if wrote is not None and wrote >= last:
        return False
    return (now or time.time()) - last < float(floor)


def _fresh_read_sync(reach: 'reaches.Reach', driver: dict[str, typing.Any], device: typing.Any, route: dict[str, typing.Any],
                     deadline: 'acts.Deadline | None' = None, started: float | None = None) -> typing.Any:
    import calls
    import compose
    import gateway_members
    import readings
    import register
    tmpl = gateway_members.members_templates().get(reach.key)
    if tmpl and "members" in listings._type_fields(device.get("type")):
        # A GATEWAY ROW'S FRESH READ: one fresh members read, and that row's `gateway` read
        # beside it when due under its own rule, the attempt stamped with this read's admission —
        # never the driver's `read` verb on the row.
        got = listings._take_members(reach, tmpl, deadline)
        reach.last_answered[device["key"]] = got["at"]
        listings._gateway_from_members(reach, device)
        drivers = {d["driver"]: d for d in register.drivers()}
        try:
            listings._gateway_read(reach, device, drivers, started or time.time())
        except Exception as e:
            logger.exception("fresh_reads: fresh_read_sync")
            listings._gateway_failed(reach, device, drivers, e)
            if exchanges._stops_cycle(e):
                raise
        return held_readings.held_state(device)["state"]
    if not tmpl and calls.lists(driver):
        # A LISTING REACH'S FRESH READ IS ONE LISTING — the verify after a write included —
        # every device of the reach re-stamped from it.
        rows, _lost = compose.devices_partial()
        devs = listings._devices_on(reach.key, rows)
        listing = listings._take_listing(reach, driver, devs, deadline)
        for d in devs:
            for r in d.get("routes") or []:
                if r.get("reach") == reach.key and r.get("driver") == driver["driver"]:
                    listings._from_listing(reach, d, r, listing)
        return (reach.readings.get((device["key"], route["driver"])) or {}).get("state")
    if tmpl:
        _, serves = readings.member_reading(route["driver"], None, device["key"])
        if serves:
            # A MEMBER SERVED FROM THE MEMBERS ANSWER: its fresh read is one members read.
            got = listings._take_members(reach, tmpl, deadline)
            listings._from_members(reach, device, route)
            reach.last_answered[device["key"]] = got["at"]
            st, _ = readings.member_reading(route["driver"], got["value"], device["key"])
            return st
    address = calls._address(driver, device, route)
    st = exchanges._on_reach(reach, readings._state, driver, address, device, route, deadline=deadline)
    reach.readings[(device["key"], route["driver"])] = {
        "at": time.time(), "as_of": _reaches.now_iso(), "state": st, "error": None}
    reach.last_answered[device["key"]] = time.time()
    return st


async def fresh_reading(device: dict[str, typing.Any], route: dict[str, typing.Any], floor: bool = True,
                        entered: bool = False, deadline: 'acts.Deadline | None' = None) -> tuple[typing.Any, dict[str, typing.Any]]:
    """One live read of `device` through `route`: an entry on the reach's queue (unless the
    caller already holds one), a pool token, one exchange. Inside the floor, the held reading
    with the floor named."""
    import refusals
    import register
    rt = owner.running()
    reach = rt.get(route.get("reach"))
    if reach is None:
        raise refusals.Refused("not-owner", f"{route.get('reach')} is not this instance's reach")
    if floor and _floor_holds(reach, device["key"]):
        got = reach.readings.get((device["key"], route["driver"])) or {}
        return got.get("state"), {"floor": True, "as_of": got.get("as_of"),
                                   "source": f"{reach.key}: floor"}
    driver = {d["driver"]: d for d in register.drivers()}[route["driver"]]
    if not entered:
        _admit(reach)
    try:
        st = await rt.pool.run(_fresh_read_sync, reach, driver, device, route, deadline,
                               time.time())
    finally:
        if not entered:
            reach.release()
    return st, {"floor": False, "as_of": _reaches.now_iso(), "source": route["driver"]}


def _admit(reach: 'reaches.Reach') -> None:
    import refusals
    if reach.waiting():
        # AN ACT OR A FRESH READ INSIDE THE HOUR IS REFUSED BY NAME, BEFORE THE WIRE.
        raise refusals.Refused(
            "token-wait", f"{reach.key}: a refused token or refresh — nothing is sent on the "
                          f"reach until {_reaches.now_iso(reach.wait_until)}")
    try:
        reach.admit()
    except _reaches.Warming as e:
        raise refusals.Refused("warming", str(e)) from e
    except _reaches.Busy as e:
        raise refusals.Refused("busy", str(e)) from e


async def fresh_state(device: dict[str, typing.Any], floor: bool = True) -> dict[str, typing.Any]:
    """state(key, fresh=true): one queue entry on each reach that carries a field; a route
    that refuses answers its fields `unanswered` beside the other's; refused whole only when
    every route refuses."""
    import lookup
    import refusals
    lookup.refuse_elsewhere(device)
    held = held_readings.held_state(device)
    routes = [r for r in device.get("routes") or [] if r.get("kind") == "direct"]
    refused, answered = [], 0
    for r in routes:
        reach = owner.running().get(r.get("reach"))
        if reach is None:
            continue
        tok = reach.tokens.get(device["key"])
        if tok is not None and tok.locked():
            # A read never takes the token; it waits behind an act's verify.
            async with tok:
                pass
        try:
            await fresh_reading(device, r, floor=floor)
            answered += 1
        except refusals.Refused as e:
            refused.append(e)
            continue
    if routes and not answered and refused:
        raise refused[0]
    out = held_readings.held_state(device)
    out["fresh"] = True
    return out if answered else held
