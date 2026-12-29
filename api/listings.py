"""The readings that one answer gives for many devices: a gateway's members, an account's listing, and the gateway row's own."""
import time
import typing

import exchanges
import reaches as _reaches

if typing.TYPE_CHECKING:
    import acts
    import reaches



def _devices_on(reach_key: str, rows: list[dict[str, typing.Any]]) -> list[dict[str, typing.Any]]:
    return [d for d in rows if any(r.get("reach") == reach_key for r in d.get("routes") or [])]


def _type_fields(type_name: typing.Any) -> dict[str, dict[str, typing.Any]]:
    import register
    t = next((t for t in register.device_types() if t.get("type") == type_name), None) or {}
    return {f.get("field"): f for f in t.get("state") or []}


def _take_members(reach: typing.Any, tmpl: str, deadline: 'acts.Deadline | None' = None) -> dict[str, typing.Any]:
    """One members read on the reach — the cycle's, or a fresh read's — held as the one copy."""
    import gateway_members
    value = exchanges._on_reach(reach, gateway_members.read_members, tmpl, deadline=deadline)
    held: dict[str, float | str | typing.Any] | None = reach.members
    if held is not None and held["value"] == value:
        # THE SAME MEMBERS, RE-STAMPED IN PLACE: the composition's memo keys on the reading's
        # identity, so an unchanged gateway costs no recomposition.
        held.update(as_of=_reaches.now_iso(), at=time.time())
    else:
        held = reach.members = {"value": value, "as_of": _reaches.now_iso(), "at": time.time(),
                                "source": f"{reach.key}: members"}
    reach.members_error = None
    return held


def _take_listing(reach: 'reaches.Reach', driver: dict[str, typing.Any], devs: list[dict[str, typing.Any]],
                  deadline: 'acts.Deadline | None' = None) -> dict[str, dict[str, typing.Any]]:
    """One account listing on the reach: {gateway id: reading}. The reach keeps the house
    count its last listing spanned — what each later listing costs."""
    import calls
    d0, r0 = next((d, r) for d in devs for r in d.get("routes") or []
                  if r.get("reach") == reach.key and r.get("driver") == driver["driver"])
    status, got = exchanges._on_reach(reach, calls._call, driver, "list", calls._address(driver, d0, r0),
                            calls._wire_values(driver, d0, r0), reach.key, deadline=deadline)
    if status != 200 or not isinstance(got, dict):
        raise exchanges.BadAnswer(f"the {driver['driver']} listing answered {status}")
    if got.get("houses") is not None:
        reach.listing_houses = got["houses"]
    return got.get("readings") or {}


def _from_listing(reach: 'reaches.Reach', device: dict[str, typing.Any], route: dict[str, typing.Any],
                  listing: dict[str, dict[str, typing.Any]] | Exception) -> None:
    """A device's reading is its row in the reach's listing."""
    key = (device["key"], route["driver"])
    if isinstance(listing, Exception):
        prev = reach.readings.get(key) or {}
        reach.readings[key] = dict(prev, error=f"{type(listing).__name__}: {listing}",
                                   error_at=time.time())
        return
    gid = route.get("gateway_id") if route.get("gateway_id") is not None else \
        (device.get("ids") or {}).get("gateway_id")
    got = listing.get(str(gid))
    if got is None:
        prev = reach.readings.get(key) or {}
        reach.readings[key] = dict(prev, error=f"the {route['driver']} listing carries no "
                                               f"{gid}", error_at=time.time())
        return
    reach.readings[key] = {"at": time.time(), "as_of": _reaches.now_iso(), "state": got,
                           "error": None}
    reach.last_answered[device["key"]] = time.time()


def _from_members(reach: typing.Any, device: dict[str, typing.Any], route: dict[str, typing.Any]) -> bool:
    """A member whose driver serves its reading from the members answer (the Enphase CTs): held
    from the reach's members reading, its as_of the reading's. True when so served."""
    import readings
    if reach.members is None:
        return False
    got, serves = readings.member_reading(route["driver"], reach.members["value"], device["key"])
    if not serves:
        return False
    key = (device["key"], route["driver"])
    if got is None:
        prev = reach.readings.get(key) or {}
        reach.readings[key] = dict(prev, error="the gateway's members answer carries no live "
                                               "reading for it", error_at=time.time())
        return True
    reach.readings[key] = {"at": reach.members["at"], "as_of": reach.members["as_of"],
                           "state": got, "error": None}
    reach.last_answered[device["key"]] = reach.members["at"]
    return True


def _gateway_from_members(reach: typing.Any, device: dict[str, typing.Any]) -> None:
    """THE GATEWAY ROW'S OWN FIELDS, counted from the members reading the reach holds: no request."""
    import readings
    if reach.members is None:
        return
    for r in device.get("routes") or []:
        if r.get("reach") != reach.key:
            continue
        got = readings.gateway_of_members(r.get("driver"), reach.members["value"])
        if got is not None:
            reach.readings[(device["key"], r["driver"])] = {
                "at": reach.members["at"], "as_of": reach.members["as_of"], "state": got,
                "error": None}


def _lamps_from_members(reach: typing.Any, driver_name: str) -> None:
    """EVERY LAMP'S READING FROM THE MEMBERS READING, after a command to the whole bridge: no lamp
    is served as it was before the command until the cycle reaches it."""
    import compose
    import hue
    rows, _lost = compose.devices_partial()
    for d in _devices_on(reach.key, rows):
        got = hue.lamp_state(reach.members["value"], (d.get("ids") or {}).get("gateway_id"))
        if d.get("type") == "light" and got is not None:
            reach.readings[(d["key"], driver_name)] = {
                "at": reach.members["at"], "as_of": reach.members["as_of"], "state": got,
                "error": None}


def _gateway_route(reach: 'reaches.Reach', device: dict[str, typing.Any],
                   drivers: dict[str, dict[str, typing.Any]]) -> tuple[dict[str, typing.Any] | None, dict[str, typing.Any]]:
    for r in device.get("routes") or []:
        drv = drivers.get(r.get("driver")) or {}
        if r.get("reach") == reach.key and any(c.get("verb") == "gateway"
                                               for c in drv.get("calls") or []):
            return r, drv
    return None, {}


def _gateway_due(reach: 'reaches.Reach', device: dict[str, typing.Any], route: dict[str, typing.Any], started: float) -> bool:
    """THE GATEWAY ROW'S OWN READ IS DUE: on every cycle where its driver declares no
    re-read interval; else while nothing is held, or the held reading is past its age, or the
    interval has run since the last ATTEMPT, answered or not — tested on the cycle's start."""
    import readings
    every = readings.gateway_reread(route["driver"])
    if every is None:
        return True
    held = reach.readings.get((device["key"], route["driver"])) or {}
    if not held.get("state"):
        return True
    fields = _type_fields(device.get("type"))
    ages: list[float] = [f["max_age_seconds"] for name, f in fields.items()
            if name in held["state"] and isinstance(f.get("max_age_seconds"), (int, float))]
    if ages and started - held.get("at", 0) > min(ages):
        return True
    last = reach.gateway_attempts.get(device["key"])
    return last is None or started - last >= every


def _gateway_read(reach: 'reaches.Reach', device: dict[str, typing.Any], drivers: dict[str, dict[str, typing.Any]],
                  started: float, force: bool = False) -> bool:
    """The gateway row's `gateway` read, when due — tested and its attempt stamped in the one lock
    take that sends it, with `started` (the cycle's start, or a fresh read's admission). The last
    attempt only moves forward; an answer stamps its fields' as_of with that same instant; a
    failed read keeps what is held."""
    import calls
    route, driver = _gateway_route(reach, device, drivers)
    if route is None:
        return False

    def take() -> dict[str, str] | None:
        if not force and not _gateway_due(reach, device, route, started):
            return None
        reach.gateway_attempts[device["key"]] = max(
            started, reach.gateway_attempts.get(device["key"]) or 0)
        status, got = calls._call(driver, "gateway", calls._address(driver, device, route),
                                calls._wire_values(driver, device, route), reach=reach.key)
        return got if status == 200 else None
    got = exchanges._on_reach(reach, take)
    if got is None:
        return False
    key = (device["key"], route["driver"])
    reach.readings[key] = {"at": started, "as_of": _reaches.now_iso(started), "state": got,
                           "error": None}
    return True


def _gateway_failed(reach: 'reaches.Reach', device: dict[str, typing.Any], drivers: dict[str, dict[str, typing.Any]],
                    e: typing.Any) -> None:
    route, _drv = _gateway_route(reach, device, drivers)
    if route is not None:
        key = (device["key"], route["driver"])
        reach.readings[key] = dict(reach.readings.get(key) or {}, error=f"{type(e).__name__}: {e}",
                                   error_at=time.time())
