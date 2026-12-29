"""The state of a device: read through its own driver's call, or served from what the owner or the front holds."""
import typing

import calls
import compose
import hue
import lookup
import powerview
import refusals
import register
import seam


def member_reading(driver_name: str, members_value: dict[str, typing.Any] | None, key: str) -> tuple[dict[str, float] | None, bool]:
    """A member's reading served from its gateway's members answer, where the driver's module
    serves one (the Enphase CTs); None where it does not."""
    mod = seam._driver_module(driver_name)
    fn = getattr(mod, "reading_of", None)
    return (fn(members_value, key), True) if fn is not None else (None, False)


def gateway_of_members(driver_name: str, members_value: dict[str, typing.Any]) -> dict[str, int] | None:
    """What the gateway's own row reads from its members answer, where its driver's module counts
    it (the Hue bridge's lamps); None where it does not."""
    mod = seam._driver_module(driver_name)
    fn = getattr(mod, "lamps_of", None)
    return fn(members_value) if fn is not None else None


def gateway_reread(driver_name: str) -> int | None:
    """The seconds after a gateway read's last attempt before the cycle sends it again (Enphase's
    `tz`), or None where the cycle sends it every time."""
    mod = seam._driver_module(driver_name)
    return getattr(mod, "TZ_REREAD_SECONDS", None)


def _read(driver: dict[str, typing.Any], address: str | None, device: dict[str, typing.Any], route: dict[str, typing.Any]) -> typing.Any:
    """The passthrough every driver shares: call `read`, return the payload on 200 else None.
    The register's types already speak each driver's field names, so nothing is reshaped
    here — a driver that needs to is a RESHAPER in the table below, not a branch in a wall
    of near-identical copies."""
    status, payload = calls._call(
        driver, "read", address, calls._wire_values(driver, device, route),
        reach=(route or {}).get("reach"))
    return payload if status == 200 else None


def _read_none(driver: dict[str, typing.Any], address: str, device: dict[str, typing.Any], route: dict[str, typing.Any]) -> None:
    """Somfy RTS is one-way — it reports no state, ever."""
    return


def _read_hue(driver: dict[str, typing.Any], address: str, device: dict[str, typing.Any],
              route: dict[str, typing.Any]) -> dict[str, typing.Any] | None:
    if device.get("type") == "hue-bridge":
        _status, value = calls._call(driver, "members", address, calls._wire_values(driver, device, route),
                               reach=(route or {}).get("reach"))
        return hue.lamps_of(value)
    status, payload = calls._call(
        driver, "read", address, calls._wire_values(driver, device, route),
        reach=(route or {}).get("reach"))
    return hue.state_of(status, payload)


def _read_powerview(driver: dict[str, typing.Any], address: str, device: dict[str, typing.Any],
                    route: dict[str, typing.Any]) -> dict[str, typing.Any] | None:
    status, payload = calls._call(
        driver, "read", address, {"gateway_id": device["ids"]["gateway_id"]},
        reach=(route or {}).get("reach"))
    return powerview.state_of(status, payload)


# ONE ROW PER DRIVER, and the wall of 14 near-identical branches is gone. A
# driver absent here uses the shared `_read`; only the three that genuinely differ name a
# reshaper — each the driver module's own parse. tests-actuator-tree.py checks every register
# driver has a reader here, so a new driver with no row fails CI rather than returning None.
_READERS = {
    "somfy-tahoma": _read_none,
    "hue": _read_hue,
    "powerview": _read_powerview,
}


def _state(driver: dict[str, typing.Any], address: typing.Any, device: dict[str, typing.Any],
           route: typing.Any = None) -> dict[str, typing.Any] | None:
    """Read the device's live state through its own driver's read call."""
    reader = _READERS.get(driver["driver"], _read)
    return reader(driver, address, device, route)


def state(device_name: str) -> typing.Any:
    """GET the live state of one device, through its preferred route — or through the broker."""
    return state_of(lookup.find_device(device_name))


def state_by_key(key: str) -> dict[str, typing.Any]:
    """The same read, addressed by the register's own KEY rather than by a name.

    A NAME IS NOT AN ADDRESS. A Lutron processor can name three outputs `Zone 01` in its own
    program, so `find_device` refuses them `ambiguous` — the duplicate names are the
    processor's truth and not a register defect. A browser filling one cell at a time has
    nothing but what the grid gave it, and what the grid gives it is the key.

    The key is the register's own composition key — `mac:<address>`, `powerview:7` —
    which is unique by construction, because it is what the composition is keyed BY.
    """
    if compose.FRONT_SOURCE["on"]:
        # A no-reach instance serves the front's held reading by key; a key the
        # front does not know is `(null, null, "no-owner-reading")`, never an error.
        import front
        return front.held_state_of(key)
    return state_of(lookup.find_key(key))


def state_of(device: dict[str, typing.Any]) -> dict[str, typing.Any]:
    """The same read, for a caller that already HOLDS the device row.

    Split out for the category grid, which composes the whole register and then
    wanted a reading per row. Going back through find_device() by name made it re-resolve
    something it already had, and several Lutron outputs can all be called 'Zone 01' in the
    processor's own program — so the grid could not read them at all, refused `ambiguous`
    by a lookup it never needed to make. The duplicate names are the processor's truth and
    not a register defect; addressing a row you are holding by its NAME is the defect.
    """
    # IN THE OWNER, A READ IS HELD: the reach's loop holds a reading per
    # route and this serves it from memory, per field. A process that owns no reach reads the
    # front's hold; only one that holds neither reads the wire here — the logic reads
    # its instance's door, and no entry takes this arm.
    import held_readings
    import owner
    if owner.runtime() is not None:
        lookup.refuse_elsewhere(device)
        return held_readings.held_state(device)
    if compose.FRONT_SOURCE["on"]:
        import front
        return front.held_state_of(device["key"])
    route = lookup.pick_route(device)
    if route["kind"] != "direct":
        raise refusals.Refused("not-implemented-route",
                               f"reading through the {route['kind']} route is not built yet")
    drivers = {d["driver"]: d for d in register.drivers()}
    driver = drivers[route["driver"]]
    address = calls._address(driver, device, route)
    fields = [f for t in register.device_types() if t["type"] == device["type"]
              for f in (t.get("state") or [])]
    out = {
        "device": device["name"],
        "type": device["type"],
        "route": {"kind": route["kind"], "driver": route.get("driver")},
        "state": _state(driver, address, device, route=route),
        "staleness": {s["field"]: s.get("staleness") for s in fields},
    }
    return out
