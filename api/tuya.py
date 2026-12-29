"""The Tuya driver: the fireplace's data points in the register's words.

THIRD NON-HTTP KIND, after udp-gree and telnet-lutron. Its wire (`wire_tcp_tuya.py`) holds the
frame and the AES-ECB cipher; this module builds the plaintext a verb sends and reads the
plaintext answer, and imports no network client. The verb table stays in the driver row.

CLOUD-FREE, WHICH IS THE WHOLE POINT. Tuya devices normally answer to Tuya's cloud and to nobody
else. The local key turns that around — it is issued by the Tuya IoT platform once and then the
device answers on the house LAN with no internet at all. The key is a secret, and this protocol
requires the gwId beside it in every message.

AN ACT IS ONE EXCHANGE. Tuya answers a CONTROL with an ack that carries no state, and the door's
verify is the read-back; the driver keeps no read of its own after a write.
"""
import time
import typing

import refusals
import seam
import wire

if typing.TYPE_CHECKING:
    import wire_tcp_tuya


DP_QUERY = 0x0A
CONTROL = 0x07

# THE FIREPLACE'S NAMED DATA POINTS (the register's `fireplace` type owns the map). DP 14 is the
# Fahrenheit setpoint, 67..86 by the device's own Tuya specification (`temp_set_f`, in whole degrees); DP 107
# and DP 108 are the secondary heating elements.
DP_SETPOINT_F = "14"

SETPOINT_F_RANGE = (67, 86)

DP_SECONDARY = ("107", "108")


class WireError(Exception):
    """The device answered something this driver cannot read."""


class CannotExpress(Exception):
    """A value this device has no way to hold. NOT a transport fault — `arm` maps the two onto
    different refusals, and a caller told 'unreachable' looks at the network for a fault that is
    in their own request."""


def status(w: 'wire_tcp_tuya.TuyaWire', address: str, key: bytes | str, gw_id: str, version: str = "3.3") -> dict[str, typing.Any]:
    """Every data point the device reports, by number. DP 1 is power on this fireplace.
    `version` is the device's protocol, carried with its key; the wire maps it.

    A NAMED FIELD IS SERVED ONLY WHERE ITS DATA POINT IS: the plug reports no DP 14 and no DP 107,
    so its answer stays `on` and `dps`. `secondary_heat` is DP 107 and DP 108 together: true when
    both are on, false when both are off, null when they differ."""
    got = w.talk("read", address, key, DP_QUERY, {"gwId": gw_id, "devId": gw_id},
                 version=version)
    dps = got.get("dps") or {}
    out = {"dps": dps, "on": bool(dps.get("1"))}
    if DP_SETPOINT_F in dps:
        out["setpoint_f"] = dps[DP_SETPOINT_F]
    if all(dp in dps for dp in DP_SECONDARY):
        both = {bool(dps[dp]) for dp in DP_SECONDARY}
        out["secondary_heat"] = both.pop() if len(both) == 1 else None
    return out


def _control(w: 'wire_tcp_tuya.TuyaWire', address: str, key: bytes | str, gw_id: str, dps: dict[str, typing.Any],
             version: str) -> dict[str, typing.Any]:
    return w.talk("write", address, key, CONTROL, {
        "devId": gw_id, "uid": gw_id, "t": int(time.time()), "dps": dps,
    }, version=version)


def set_temperature_f(w: 'wire_tcp_tuya.TuyaWire', address: str, key: bytes, gw_id: str, fahrenheit: bool | float,
                      version: str = "3.3") -> dict[str, typing.Any]:
    """Write the Fahrenheit setpoint, DP 14. A value outside the device's 67..86 is refused, never
    clamped. Returns the device's ack; the door's verify reads `setpoint_f` back."""
    import ownership
    ownership.assert_may_write(f"tuya: set_temperature fahrenheit={fahrenheit} at {address}")
    if isinstance(fahrenheit, bool) or not isinstance(fahrenheit, int):
        raise CannotExpress(f"the setpoint is a whole number of degrees F, got {fahrenheit!r}")
    lo, hi = SETPOINT_F_RANGE
    if not lo <= fahrenheit <= hi:
        raise CannotExpress(f"the fireplace holds {lo}..{hi} F, got {fahrenheit}")
    return _control(w, address, key, gw_id, {DP_SETPOINT_F: fahrenheit}, version)


def set_heater(w: 'wire_tcp_tuya.TuyaWire', address: str, key: bytes, gw_id: str, on: bool, version: str = "3.3") -> dict[str, typing.Any]:
    """Switch the secondary heating elements, DP 107 and DP 108, together in one CONTROL. Returns
    the device's ack; the door's verify reads `secondary_heat` back."""
    import ownership
    ownership.assert_may_write(f"tuya: set_heater on={on} at {address}")
    return _control(w, address, key, gw_id, {dp: bool(on) for dp in DP_SECONDARY}, version)


def set_dp(w: 'wire_tcp_tuya.TuyaWire', address: str, key: bytes | str, gw_id: str, dp: int, value: bool,
           version: str = "3.3") -> dict[str, typing.Any]:
    """Write one data point. Returns the device's ack, which carries no state by design."""
    # THE WRITE GATE, AT THE WIRE. Ownership, asked of the reach the door
    # named for this call (ownership.py): the owner writes only a reach it owns, and any other
    # process writes nothing — the logic acts at its door.
    # It is HERE, in the function that moves the thing, and not only at the door that calls it:
    # a gate a caller must remember is a gate with as many holes as there are callers, and this
    # application has two — /v1/act and the worker's own subcommands. Reads are untouched.
    import ownership
    ownership.assert_may_write(f"tuya: set_dp dp={dp} value={value} at {address}")
    return _control(w, address, key, gw_id, {str(dp): value}, version)


def arm(verb: str, address: str, values: dict[str, typing.Any], **_: object) -> tuple[int, dict[str, typing.Any]]:
    """The Tuya kind. Its wire (`wire_tcp_tuya.py`) holds the frame and the cipher. An act is
    one exchange: the ack carries no state and the door's verify is the read-back."""
    key, gw, version = values["key"], values["gw_id"], values.get("version") or "3.3"
    w = seam._held_or_new("tcp-tuya", values)
    w.secrets.add(key, "{key}")
    try:
        if verb == "read":
            return 200, status(w, address, key, gw, version=version)
        if verb == "set_on":
            return 200, set_dp(w, address, key, gw, 1, bool(values["on"]), version=version)
        if verb == "set_temperature":
            return 200, set_temperature_f(w, address, key, gw, values["fahrenheit"],
                                               version=version)
        if verb == "set_heater":
            return 200, set_heater(w, address, key, gw, bool(values["on"]), version=version)
        raise refusals.Refused("driver-cannot", f"the tuya driver has no wire call for {verb!r}")
    except CannotExpress as e:
        raise refusals.Refused("out-of-range", str(e)) from e
    except WireError as e:
        raise refusals.Refused("unreachable", str(e)) from e
    except seam.wire_kind("tcp-tuya").ConnectFailed as e:
        # NOTHING WAS SENT: the connect failed, so a caller may send again without
        # sending twice — named apart from `unreachable`, which the wire raises after the send.
        raise refusals.Refused("connect-failed", str(e)) from e
    except wire.WireFailure as e:
        raise seam._refuse(e) from e
