"""The PowerView driver: what the gateway answers, read into the register's words.

The gateway speaks the generic HTTP wire (`wire_http.py`); its calls are rows of the driver table.
This module is the parsing — the members read, a shade's
state and the write's acceptance — and imports no network client: it is handed the wire.
"""

import typing

import web_address

if typing.TYPE_CHECKING:
    import wire_http



class Unreachable(Exception):
    """The gateway did not answer with its shades."""


class CannotTilt(Exception):
    """A shade that cannot take a tilt now, by what its own read says. `reason` is the door's
    refusal name: `driver-cannot` for a shade with no vanes, `precondition-unmet` for one whose
    vanes tilt only while it is closed and that is not closed."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


# A SHADE'S `capabilities` IS THE GATEWAY'S OWN NUMBER, read on every shade read. The names are
# aio-powerview-api's (aiopvapi/resources/shade.py), the Gen 3 reference. Capability 1, "Bottom Up
# TiltOnClosed", is the one tilting shade this estate has; its vanes turn only with the shade
# closed, so a tilt is admitted on it only while `positions.primary` reads 0. Every other
# capability is refused by name: the ones the reference gives other tilt rules (2, 4, 5, 9, 10)
# wait until a shade that reports one is in a house to be read.
CAPABILITY_NAMES: dict[int | None, str] = {0: "Bottom Up", 1: "Bottom Up TiltOnClosed", 2: "Bottom Up TiltAnywhere",
                    3: "Vertical", 4: "Vertical TiltAnywhere", 5: "Tilt Only", 6: "Top Down",
                    7: "Top Down Bottom Up", 8: "Dual Shade Overlapped",
                    9: "Dual Shade Overlapped Tilt 90", 10: "Dual Shade Overlapped Tilt 180"}
TILT_ON_CLOSED = {1}


def tilt_of(payload: dict[str, typing.Any]) -> float | None:
    """The vanes' tilt 0..1, or None for a shade whose capability has no tilt — the gateway
    reports `tilt: 0` for a shade with no vanes, and that 0 is not a reading."""
    if payload.get("capabilities") not in TILT_ON_CLOSED:
        return None
    return (payload.get("positions") or {}).get("tilt")


def admit_tilt(payload: dict[str, typing.Any]) -> None:
    """Raise CannotTilt unless this shade's own read admits a tilt now."""
    name = payload.get("ptName") or f"shade {payload.get('id')}"
    cap = payload.get("capabilities")
    if cap not in TILT_ON_CLOSED:
        raise CannotTilt(
            "driver-cannot",
            f"{name} reports capabilities {cap} ({CAPABILITY_NAMES.get(cap, 'unknown')}), which "
            f"is not a tilt this driver drives — only capability 1, Bottom Up TiltOnClosed")
    primary = (payload.get("positions") or {}).get("primary")
    if primary != 0:
        raise CannotTilt(
            "precondition-unmet",
            f"{name} tilts only while closed (capability 1, TiltOnClosed); its position reads "
            f"{primary!r} — close it first")


def check_tilt(w: 'wire_http.HttpWire', address: str, shade_id: int) -> dict[str, typing.Any]:
    """The tilt's first exchange: one read of the shade, at the read class, and admit_tilt on it.
    Read rather than taken from the register, because the closed-ness it grades moves."""
    payload = w.send("read", "GET", web_address.url("http", address, "/home/shades/{id}", id=shade_id)).json(
        f"the PowerView gateway at {address}")
    if not isinstance(payload, dict):
        raise Unreachable(f"the PowerView gateway at {address} did not answer with shade "
                          f"{shade_id}")
    admit_tilt(payload)
    return payload


def members(w: 'wire_http.HttpWire', address: str) -> dict[str, typing.Any]:
    """THE GATEWAY'S MEMBERS READ — its shades and rooms, two requests on the wire. It owns every
    fact about a shade, including the ones about shades it can no longer reach — a no-contact
    shade still returns its identity."""
    shades = w.send("members", "GET", web_address.url("http", address, "/home/shades")).json(
        f"the PowerView gateway at {address}")
    rooms = w.send("members", "GET", web_address.url("http", address, "/home/rooms")).json(
        f"the PowerView gateway at {address}")
    if not isinstance(shades, list) or not isinstance(rooms, list):
        raise Unreachable(f"the PowerView gateway at {address} did not answer with its shades "
                          f"and rooms")
    return {"shades": shades, "rooms": {str(x["id"]): x.get("ptName") for x in rooms}}


def state_of(status: int, payload: dict[str, typing.Any]) -> dict[str, typing.Any] | None:
    """One shade's state from the gateway's answer to `read`, or None when it did not answer."""
    if status != 200 or not isinstance(payload, dict):
        return None
    pos = payload.get("positions") or {}
    return {
        "position": pos.get("primary"),
        "tilt": tilt_of(payload),
        "battery": payload.get("batteryStatus"),
        "signal": payload.get("signalStrength"),
    }


def accepted(status: int, payload: dict[str, typing.Any]) -> tuple[bool, str | None]:
    """200 with a non-zero err is a FAILURE wearing a success code. Reading only the HTTP status
    here is how "shade unknown" would be reported as done."""
    if isinstance(payload, dict) and payload.get("err"):
        # The top-level errMsg is often empty and the real text sits in the per-shade
        # response. Reporting the empty one would produce "err 8: " — a reason that names
        # nothing, which is the same as no reason at all.
        inner = (payload.get("responses") or [{}])[0]
        why = payload.get("errMsg") or inner.get("errMsg") or inner.get("dbgMsg")
        return False, f"err {payload['err']}: {why}"
    return status == 200, None
