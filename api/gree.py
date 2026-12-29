"""The GREE wire: JSON over UDP 7000, AES-GCM, one key per unit.

WHY THIS FILE EXISTS AT ALL, when every other driver is a row in the driver table

`calls.py` renders a driver's `calls` into an HTTP request. That works for PowerView
and Hue because their protocols ARE method+path+body. GREE is not: every message is
a JSON envelope carrying an ENCRYPTED payload, and the reply is another one. There
is no path to render and no body to fill. So the wire lives in code and the driver row
still holds the verb table — the same split `calls.py` makes for "did it work",
which is vendor knowledge rather than data.

THE THREE FACTS THAT COST A SESSION TO MEASURE, all recorded on the register as
`driver:gree` knowledge and repeated here only as the reason the code looks like this:

1. **Fahrenheit is a LOOKUP, not a conversion.** The wire carries `SetTem` in whole
   Celsius plus a half-degree flag `TemRec`, and the panel shows `F = 2C + 27 + rec`.
   Odd Fahrenheit values come from the integer, even ones from the flag. Converting
   F to C arithmetically lands a degree out about half the time — measured against
   four pairs on the units themselves.

2. **V2 is AES-GCM.** The older ECB form still answers a SCAN, which is why an ECB
   bind attempt times out and reads as a dead unit rather than as a wrong protocol.

3. **The unit's name field is EMPTY.** The names in the vendor's app live in GREE's
   cloud. Identity on the wire is the MAC; the IP is a lease. So the key map is
   keyed by MAC and never by address.

NO DISCOVERY, DELIBERATELY. A scan would find units and could not name them, and a
device this file found but the register does not hold is a device nobody can address
by name. The register is the naming authority; this file only speaks to an
address it is handed.
"""
import typing

import refusals
import seam
import wire

if typing.TYPE_CHECKING:
    import wire_udp_gree


# What a status read asks for. Kept short on purpose: every column is a field this
# file knows how to present, so an unread column cannot appear in an answer.
COLUMNS = ["Pow", "Mod", "SetTem", "TemRec", "TemSen", "WdSpd", "SwUpDn", "Lig", "Tur", "Quiet"]

# The vendor's own numbering, in the order the wire uses it.
MODES = ["auto", "cool", "dry", "fan", "heat"]

# TemSen carries room temperature in Celsius with a vendor offset of 40. A unit that
# has not measured yet reports the offset itself, which decodes to -40C — the estate's
# fourth zero-that-is-not-a-zero, so it is read as unknown rather than as a reading.
TEMSEN_OFFSET = 40

# The vendor's own bounds for the columns below, read on four units. A value
# outside them is refused, never clamped: a clamp is a unit set to something nobody asked for.
FAN_SPEEDS = range(6)        # WdSpd: 0 = auto, 1..5 low to high

SWING_POSITIONS = range(12)  # SwUpDn: 0 = default, 1 = full swing, 2..11 fixed and partial


class WireError(Exception):
    """The unit answered something this driver cannot read."""


class CannotExpress(Exception):
    """A value these units have no way to hold. NOT a transport fault.

    Kept apart from WireError because `arm` turns one into `unreachable` and the
    other into `out-of-range`, and a caller told "unreachable" goes looking at the
    network for a fault that is in their own request.
    """


# ------------------------------------------------------------------ Fahrenheit

def to_wire(f: typing.Any) -> tuple[typing.Any, typing.Any]:
    """Fahrenheit -> (SetTem, TemRec). The lookup, in the one direction that writes.

    F = 2C + 27 + rec, so C = (F - 27 - rec) // 2 and rec is the parity that makes it
    land exactly. Refuses rather than rounds: a silent round here is a house set to a
    temperature nobody asked for.
    """
    for rec in (0, 1):
        c, remainder = divmod(f - 27 - rec, 2)
        if remainder == 0 and 16 <= c <= 30:
            return c, rec
    raise CannotExpress(
        f"{f}F is not a value these units can hold. The wire carries whole Celsius "
        f"plus a half-degree flag, which reaches {to_f(16, 0)}-{to_f(30, 1)}F.")


def to_f(set_tem: int, tem_rec: int | None) -> int:
    """(SetTem, TemRec) -> Fahrenheit. The same lookup, reading."""
    return 2 * set_tem + 27 + (tem_rec or 0)


# ---------------------------------------------------------------------- the verbs


def status(w: 'wire_udp_gree.GreeWire', address: str, key: bytes, mac: str) -> dict[str, typing.Any]:
    """Read one unit on its kind's wire (`wire_udp_gree.py`, which holds the cipher). Returns
    the fields the register's type declares, named."""
    got = w.talk("read", address, key, {"cols": COLUMNS, "mac": mac, "t": "status"})
    cols, dat = got.get("cols", []), got.get("dat", [])
    if len(cols) != len(dat):
        # A SHORT OR GARBLED REPLY MUST NOT BECOME "OFF". zip() truncates
        # silently, so a unit answering 3 values for 10 columns read as on:False under
        # status 200 — the same class as the WattBox rule ("a garbled reply must not
        # become a zero"), which this driver had not applied to itself.
        raise WireError(
            f"the unit answered {len(dat)} value(s) for {len(cols)} column(s) — a "
            f"truncated status must be refused by name, not read as a unit that is off")
    values = dict(zip(cols, dat))
    room_c = values.get("TemSen")
    room_c = (room_c - TEMSEN_OFFSET) if isinstance(room_c, int) else None
    mode = values.get("Mod")
    return {
        "on": bool(values.get("Pow")),
        "mode": MODES[mode] if isinstance(mode, int) and mode < len(MODES) else None,
        "setpoint_f": (to_f(values["SetTem"], values.get("TemRec"))
                       if "SetTem" in values else None),
        # Celsius, one decimal place is meaningless on a sensor that reports integers.
        "room_c": room_c if (room_c is None or -39 < room_c < 60) else None,
        "fan": values.get("WdSpd"),
        "swing": values.get("SwUpDn"),
        "light": values.get("Lig"),
        "turbo": values.get("Tur"),
        "quiet": values.get("Quiet"),
    }


def command(w: 'wire_udp_gree.GreeWire', address: str, key: bytes, mac: str, opts: dict[str, int]) -> tuple[int,
            dict[str, typing.Any]] | tuple[list[typing.Any] | None, dict[str, list[typing.Any]]]:
    """Write named columns. Returns the unit's own verdict, never an assumption.

    `r` is the unit's result code and 200 is the only success. A UDP packet that was
    delivered is not a command that was accepted, and this is the one place that
    distinction can be made.
    """
    # THE WRITE GATE, AT THE WIRE: every GREE write reaches the unit here.
    import ownership
    ownership.assert_may_write(f"gree: {dict(opts)} to {mac}")
    got = w.talk("write", address, key, {
        "opt": list(opts), "p": [opts[k] for k in opts], "t": "cmd", "mac": mac,
    })
    return got.get("r"), got


def power(on: typing.Any) -> dict[str, typing.Any]:
    return {"Pow": 1 if on else 0}


def setpoint(f: typing.Any) -> dict[str, typing.Any]:
    c, rec = to_wire(f)
    # SetTem and TemRec travel together or the half-degree flag is left holding the
    # previous value, which is how a 72 becomes a 73 without anyone writing one.
    return {"SetTem": c, "TemRec": rec}


def mode(name: str) -> dict[str, typing.Any]:
    if name not in MODES:
        raise CannotExpress(f"{name!r} is not a mode these units have: " + ", ".join(MODES))
    return {"Mod": MODES.index(name)}


def _step(name: str, value: bool | int | str, allowed: range, column: str) -> dict[str, int]:
    if isinstance(value, bool) or not isinstance(value, int) or value not in allowed:
        raise CannotExpress(f"{name} {value!r} is not a value these units hold: "
                            f"{allowed.start}..{allowed.stop - 1}")
    return {column: value}


def _flag(name: str, value: bool | int | str | None, column: str) -> dict[str, int]:
    if not isinstance(value, bool):
        raise CannotExpress(f"{name} {value!r} is not true or false")
    return {column: 1 if value else 0}


def fan(speed: bool | int | str) -> dict[str, int]:
    return _step("fan speed", speed, FAN_SPEEDS, "WdSpd")


def swing(vertical: int) -> dict[str, int]:
    return _step("vertical swing", vertical, SWING_POSITIONS, "SwUpDn")


def light(on: bool | int) -> dict[str, int]:
    return _flag("light", on, "Lig")


def turbo(on: bool | str) -> dict[str, int]:
    return _flag("turbo", on, "Tur")


def quiet(on: bool | None) -> dict[str, int]:
    return _flag("quiet", on, "Quiet")


def arm(verb: str, address: str, values: dict[str, typing.Any], **_: object) -> tuple[int,
        dict[str, typing.Any]] | tuple[int | list[typing.Any], dict[str, typing.Any] | dict[str, list[typing.Any]]]:
    """The GREE kind. Its wire (`wire_udp_gree.py`) holds the cipher; the verb table stays data.

    Returns the same (status, payload) pair the HTTP kind does. The unit's own `r` becomes the
    status because it IS the verdict: a delivered UDP packet is not an accepted command."""
    key, mac = values["key"], values["mac"]
    w = seam._held_or_new("udp-gree", values)
    w.secrets.add(key, "{key}")
    try:
        if verb == "read":
            return 200, status(w, address, key, mac)
        if verb == "set_on":
            opts = power(values["on"])
        elif verb == "set_temperature":
            opts = setpoint(values["fahrenheit"])
        elif verb == "set_mode":
            opts = mode(values["mode"])
        elif verb == "set_fan":
            opts = fan(values["speed"])
        elif verb == "set_swing":
            opts = swing(values["vertical"])
        elif verb == "set_light":
            opts = light(values["on"])
        elif verb == "set_turbo":
            opts = turbo(values["on"])
        elif verb == "set_quiet":
            opts = quiet(values["on"])
        else:
            raise refusals.Refused(
                "driver-cannot", f"the gree driver has no wire call for {verb!r}")
        r, payload = command(w, address, key, mac, opts)
        return (r or 0), payload
    except CannotExpress as e:
        # A value the units cannot hold is the CALLER's fault, and saying "unreachable"
        # would send them to the network to look for it.
        raise refusals.Refused("out-of-range", str(e)) from e
    except WireError as e:
        raise refusals.Refused("unreachable", str(e)) from e
    except wire.WireFailure as e:
        raise seam._refuse(e) from e
