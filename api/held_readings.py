"""What the process holds, served from memory: a device per field as (value, as_of, source), one route, the whole house, and the members
reading that the composition asks for. No vendor is paid.
"""
import time
import typing

import listings
import owner

import fault_log

if typing.TYPE_CHECKING:
    import reaches

went_on_logger = fault_log.went_on_logger


# What a held members reading is graded against when no gateway type declares a `members` age —
# the seed's own number for every gateway type, used only where the types cannot be read.
MEMBERS_MAX_AGE_SECONDS = 600


class _HeldMembers:
    """gateway_members.MEMBERS_SOURCE['held'] in the owner: a reach's members reading, refused by
    name when absent or aged past the gateway type's max_age_seconds."""

    def __init__(self, rt: 'reaches.Runtime') -> None:
        self.rt = rt

    def stamp(self) -> tuple[typing.Any, ...]:
        return self.rt.stamp()

    def __call__(self, reach_key: str) -> dict[str, typing.Any]:
        import gateway_members
        import refusals
        reach = self.rt.get(reach_key)
        if reach is None:
            raise refusals.NotOurs(f"{reach_key} is {gateway_members.ANOTHER_SERVERS} reach, so no "
                                   f"members reading is held for it")
        got = reach.members
        if got is None:
            raise refusals.Unreachable(
                f"{reach_key}: no members reading held"
                + (f" — {reach.members_error}" if reach.members_error else " yet"))
        age = time.time() - got["at"]
        limit = members_max_age()
        if age > limit:
            raise refusals.Unreachable(
                f"{reach_key}: the members reading is {int(age)}s old, past its "
                f"{limit}s max_age_seconds"
                + (f" — {reach.members_error}" if reach.members_error else ""))
        return got["value"]


def members_max_age() -> int:
    """The `members` field's max_age_seconds, as the gateway types declare it: the least
    of them, so no gateway's reading is served past its own type's age."""
    import register
    try:
        ages = [f.get("max_age_seconds") for t in register.device_types()
                for f in t.get("state") or [] if f.get("field") == "members"
                and isinstance(f.get("max_age_seconds"), (int, float))]
    except Exception:
        went_on_logger.exception("held_readings: members_max_age")
        ages = []
    return min(ages) if ages else MEMBERS_MAX_AGE_SECONDS


def _carries(driver_row: typing.Any, type_name: typing.Any, fields: dict[str, dict[str, typing.Any]]) -> set[str]:
    import validate_rules
    return validate_rules._carried(driver_row, type_name, fields)


def _vendor_stamp(reading: typing.Any, field: str) -> str | None:
    """WHERE THE VENDOR STAMPS A VALUE, `as_of` IS THE VENDOR'S STAMP: a driver reading's
    `<p>_as_of` stamps every field whose name begins with `<p>` (the oven's `state_as_of` stamps
    `state`, its `cavity_as_of` stamps `cavity_temp_f`, its `cooktop_as_of` stamps `cooktop` and
    `cooktop_raw`). None where the vendor gives no stamp: the read time stands."""
    if not isinstance(reading, dict):
        return None
    for k, v in reading.items():
        if k.endswith("_as_of") and v and field.startswith(k[:-len("_as_of")]):
            return v
    return None


def held_state(device: typing.Any) -> dict[str, typing.Any]:
    """state(key) from memory: per field the preferred route's reading where its driver carries
    the field, else another route's; `not-carried` where no route carries it."""
    import register
    rt = owner.runtime()
    fields = listings._type_fields(device.get("type"))
    drivers = {d["driver"]: d for d in register.drivers()}
    routes = [r for r in device.get("routes") or [] if r.get("kind") == "direct"]
    routes.sort(key=lambda r: not r.get("preferred"))
    out, values = {}, {}
    for name, spec in fields.items():
        if spec.get("freshness") == "meta":
            continue
        cell = None
        if name == "members":
            # A GATEWAY ROW'S `members` IS SERVED FROM THE MEMBERS READING — value, as_of,
            # source — whatever its route carries.
            cell = _members_cell(device, routes, rt)
            if cell is not None:
                cell["max_age_seconds"] = spec.get("max_age_seconds")
                out[name] = cell
                values[name] = cell["value"]
                continue
        for r in routes:
            if name not in _carries(drivers.get(r.get("driver")), device.get("type"), fields):
                continue
            reach = rt.get(r.get("reach")) if rt else None
            got = (reach.readings.get((device["key"], r["driver"])) if reach else None) or {}
            if got.get("state") is None and not got.get("at"):
                cell = {"value": None, "as_of": None, "source": f"{r['driver']}: unanswered"}
                continue
            st = got.get("state") or {}
            cell = {"value": st.get(name) if isinstance(st, dict) else None,
                    "as_of": _vendor_stamp(st, name) or got.get("as_of"), "source": r["driver"]}
            break
        if cell is None:
            cell = {"value": None, "as_of": None, "source": "not-carried"}
        cell["max_age_seconds"] = spec.get("max_age_seconds")
        out[name] = cell
        values[name] = cell["value"]
    # meta, from the reach's identity read
    for r in routes:
        reach = rt.get(r.get("reach")) if rt else None
        m = (reach.meta.get(device["key"]) if reach else None) or {}
        for f, v in (m.get("fields") or {}).items():
            if f in fields:
                out[f] = {"value": v, "as_of": m.get("as_of"), "source": m.get("source"),
                          "max_age_seconds": None}
                values[f] = v
    route = routes[0] if routes else None
    return {"device": device["name"], "type": device["type"],
            "route": {"kind": route["kind"], "driver": route.get("driver")} if route else None,
            "state": values, "fields": out,
            "staleness": {f: s.get("staleness") for f, s in fields.items()}}


def _members_cell(device: dict[str, typing.Any], routes: list[dict[str, typing.Any]], rt: typing.Any) -> dict[str, typing.Any] | None:
    for r in routes:
        reach = rt.get(r.get("reach")) if rt else None
        if reach is None:
            continue
        got = reach.members
        if got is None:
            return {"value": None, "as_of": None, "source": f"{r.get('driver')}: unanswered"}
        return {"value": got["value"], "as_of": got["as_of"], "source": got["source"]}
    return None


def route_state(device: typing.Any, driver_name: str) -> dict[str, typing.Any]:
    """`state(key, driver=<driver>)`: ONE ROUTE's held reading as it is — the
    fields that route's driver carries for the type, each (value, as_of, source) — anonymous,
    held, no vendor paid. The read `record` makes for the device-layer half."""
    import refusals
    import register
    rt = owner.runtime()
    route = next((r for r in device.get("routes") or []
                  if r.get("driver") == driver_name and r.get("kind") == "direct"), None)
    if route is None:
        raise refusals.Refused("no-such-route", f"{device.get('key')} has no route through "
                                                f"{driver_name!r}")
    reach = rt.get(route.get("reach")) if rt else None
    if reach is None:
        raise refusals.Refused("not-owner", f"{route.get('reach')} is not this instance's reach")
    fields = listings._type_fields(device.get("type"))
    drv = {d["driver"]: d for d in register.drivers()}.get(driver_name)
    carried = _carries(drv, device.get("type"), fields)
    got = reach.readings.get((device["key"], driver_name)) or {}
    st: dict = got["state"] if isinstance(got.get("state"), dict) else {}
    out = {}
    for name in carried:
        spec = fields.get(name) or {}
        if name == "members":
            cell = _members_cell(device, [route], rt) or {}
        elif not got.get("at"):
            cell = {"value": None, "as_of": None, "source": f"{driver_name}: unanswered"}
        else:
            cell = {"value": st.get(name), "as_of": _vendor_stamp(st, name) or got.get("as_of"),
                    "source": driver_name}
        cell["max_age_seconds"] = spec.get("max_age_seconds")
        out[name] = cell
    return {"device": device.get("name"), "key": device.get("key"), "type": device.get("type"),
            "route": {"driver": driver_name, "reach": route.get("reach")}, "fields": out,
            **({"error": got.get("error")} if got.get("error") else {})}


def recording() -> dict[str, dict[str, dict[str, typing.Any]]]:
    """recording(): per owned reach, the latest raw answer per recording key,
    each with its own `as_of`, substituted."""
    rt = owner.runtime()
    if rt is None:
        return {"reaches": {}}
    return {"reaches": {k: r.recorder.served() for k, r in sorted(rt.reaches.items())}}


def keyless_state() -> dict[str, typing.Any]:
    """state() with no key: every held reading of every device, the partial shape — and
    each key of a lost family served `(null, null, "<family>: <reason>")`. A device of
    another server's reach is served `(null, null, "another server's: <reach>")`."""
    import compose
    import gateway_members
    import lookup
    rows, lost = compose.devices_partial()
    readings = {}
    for d in rows:
        reach = lookup.elsewhere(d)
        readings[d["key"]] = held_state(d)["fields"] if reach is None else _empty_cells(
            d.get("type"), f"{gateway_members.ANOTHER_SERVERS}: {reach}")
    readings.update(lost_family_cells(rows, lost))
    return {"readings": readings, "another_servers": gateway_members.another_servers(),
            "lost": [{"family": u["family"], "reason": u["detail"], "types": u["categories"]}
                     for u in lost]}


def _empty_cells(type_name: typing.Any, why: str) -> dict[str, dict[str, typing.Any]]:
    return {name: {"value": None, "as_of": None, "source": why,
                   "max_age_seconds": spec.get("max_age_seconds")}
            for name, spec in listings._type_fields(type_name).items() if spec.get("freshness") != "meta"}


def lost_family_cells(rows: list[dict[str, typing.Any]], lost: list[dict[str, typing.Any]]) -> dict[str, dict[str, dict[str, typing.Any]]]:
    """A LOST FAMILY'S KEYS: every store row not composed with a route on one of
    a lost entry's reaches, one cell per type field, each `(null, null, "<family>: <reason>")` —
    so a rule deciding on one records `no-reading` with that reason instead of meeting no key."""
    import register_store
    if not lost:
        return {}
    composed = {d.get("key") for d in rows}
    try:
        raw = register_store._rows()
    except Exception:   # nothing held
        went_on_logger.exception("held_readings: lost_family_cells")
        return {}
    types = {}
    for d in raw.get("devices") or []:
        n = register_store._norm(d)
        types[register_store._pick(n, "key")] = register_store._pick(n, "type")
    out = {}
    for r in raw.get("routes") or []:
        n = register_store._norm(r)
        key, reach = register_store._pick(n, "device_key"), register_store._pick(n, "reach")
        if not key or key in composed or key in out:
            continue
        gone = next((u for u in lost if reach and reach in (u.get("reaches") or [])), None)
        if gone is None:
            continue
        out[key] = _empty_cells(types.get(key), f"{gone.get('family')}: {gone.get('detail')}")
    return out
