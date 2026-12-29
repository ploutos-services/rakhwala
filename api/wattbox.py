"""The WattBox driver: the box's `?UPSStatus` line in the register's words — the UPS's runtime,
battery health and whether mains is lost.

WHERE THE SAME UPS ALSO HAS A USB READER, this is the one that reports a runtime, and it is fed
from the wall while the USB reader sits behind the UPS, so each witnesses the other (the `ups`
rule's disagreement arm).

FIELD ORDER, VENDOR-CONFIRMED against SnapAV's Integration Protocol v2.2:
battery charge %, battery load %, battery health, power lost, runtime minutes, alarm enabled,
alarm muted. An example: `?UPSStatus=100,20,Good,False,45,False,False`.

THE OUTLETS ARE THE BOX's OWN DEVICE: the WattBox row is a
`power-controller`, read by the `telnet-wattbox-outlets` driver over the same wire — `?OutletName`
and `?OutletStatus` in one session — and commanded with `!OutletSet=<n>,ON|OFF|RESET`, which the box
answers `OK` or `#Error` (SnapAV WattBox Integration Protocol v1.7 rev20190520).
An outlet command reads `?OutletStatus` first in the same session and refuses an outlet the box does
not list; outlet 0, the protocol's every-outlet reset, is never sent.

A GARBLED REPLY MUST NOT BECOME A ZERO: a short reply — a banner read as the answer, a session the
box was not ready for — is refused by name, never zipped into a reading missing its runtime, which
would be judged as minutes of battery left. The driver imports no network client: it is handed its
kind's wire (`wire_telnet_wattbox.py`).
"""
import collections.abc
import re
import typing

import refusals
import seam
import wire

if typing.TYPE_CHECKING:
    import wire_telnet_wattbox


UPS_FIELDS = ("battery_charge_pct", "battery_load_pct", "battery_health", "power_lost",
              "runtime_minutes", "alarm_enabled", "alarm_muted")

# THE REGISTER'S VERB -> THE PROTOCOL's ACTION WORD (v1.7: ON, OFF, TOGGLE, RESET; TOGGLE unbuilt,
# since its result depends on a state the caller has not read).
OUTLET_ACTIONS = {"outlet_on": "ON", "outlet_off": "OFF", "outlet_reset": "RESET"}


class ShortReply(wire.Unanswered):
    """The reply was not a whole `?UPSStatus` answer."""


class CannotExpress(Exception):
    """An outlet the box does not list, or an action the protocol does not take."""


class BoxRefused(Exception):
    """The box answered a command `#Error` (or anything but `OK`): it did not take it."""


def parse(line: str, fields: tuple[typing.Any, ...] = UPS_FIELDS, verb: str = "UPSStatus") -> dict[str, str]:
    """One WattBox reply -> {field: value}, or a refusal. Never a partial reading."""
    if not line.startswith(f"?{verb}=") and f"{verb}=" not in line:
        raise ShortReply(f"{verb}: the reply was not a {verb} answer — {line[:120]!r}")
    raw = line.split("=", 1)[1]
    vals = [v.strip() for v in raw.split(",")]
    if len(vals) != len(fields):
        raise ShortReply(f"{verb}: expected {len(fields)} fields, got {len(vals)} — {raw[:120]!r}. "
                         f"A short reply is NOT a reading")
    return dict(zip(fields, vals))


def _bool(v: str | None) -> bool | None:
    s = str(v).strip().lower()
    return True if s == "true" else False if s == "false" else None


def fields(got: dict[str, typing.Any]) -> dict[str, typing.Any]:
    try:
        runtime = float(got.get("runtime_minutes") or "")
    except (TypeError, ValueError):   # no number there, so none is given
        runtime = None
    return {"runtime_minutes": runtime, "battery_health": got.get("battery_health"),
            "mains_lost": _bool(got.get("power_lost"))}


def read(w: 'wire_telnet_wattbox.WattBoxWire', host: str, user: str, password: str) -> dict[str, typing.Any]:
    return fields(parse(w.query("read", host, user, password, "?UPSStatus")))


def outlet_states(line: str) -> list[bool]:
    """`?OutletStatus=1,1,0,…` -> [True, True, False, …], index 0 being outlet 1. Refused unless
    every value is 0 or 1."""
    if not line.startswith("?OutletStatus="):
        raise ShortReply(f"OutletStatus: the reply was not an OutletStatus answer — {line[:120]!r}")
    vals = [v.strip() for v in line.split("=", 1)[1].split(",")]
    if not vals or any(v not in ("0", "1") for v in vals):
        raise ShortReply(f"OutletStatus: a value is not 0 or 1 — {line[:120]!r}")
    return [v == "1" for v in vals]


def outlet_names(line: str) -> list[str]:
    """`?OutletName={a},{b},…` -> ["a", "b", …]; a name may hold a comma, never a brace."""
    if not line.startswith("?OutletName="):
        raise ShortReply(f"OutletName: the reply was not an OutletName answer — {line[:120]!r}")
    return re.findall(r"\{([^}]*)\}", line.split("=", 1)[1])


def outlets(names_line: str, status_line: str) -> list[dict[str, typing.Any]]:
    """The `outlets` field: one entry per outlet the box lists, numbered from 1. The two replies
    must agree on the count, or neither is served."""
    states, names = outlet_states(status_line), outlet_names(names_line)
    if len(names) != len(states):
        raise ShortReply(f"the box named {len(names)} outlets and reported {len(states)} states; "
                         f"a list that does not line up is not a reading")
    return [{"outlet": i + 1, "name": n, "on": on}
            for i, (n, on) in enumerate(zip(names, states))]


def read_outlets(w: 'wire_telnet_wattbox.WattBoxWire', host: str, user: str, password: str) -> dict[str, list[dict[str, typing.Any]]]:
    """One session: `?OutletName`, `?OutletStatus` -> {"outlets": [...]}."""
    def talk() -> collections.abc.Generator[str, str, typing.Any]:
        names = yield "?OutletName"
        status = yield "?OutletStatus"
        return outlets(names, status)
    return {"outlets": w.converse("read", host, user, password, talk())}


def outlet_set(w: 'wire_telnet_wattbox.WattBoxWire', host: str, user: str, password: str, verb: str,
               outlet: bool | int | str | None) -> dict[str, typing.Any]:
    """`!OutletSet=<n>,<ON|OFF|RESET>` on one session, after a `?OutletStatus` in the same session
    that lists the outlet. Returns the outlet and the action; the door's read-back is the state."""
    import ownership
    ownership.assert_may_write(f"telnet-wattbox: {verb} outlet {outlet} at {host}")
    action = OUTLET_ACTIONS.get(verb)
    if action is None:
        raise CannotExpress(f"{verb!r} is not an outlet command; the box takes "
                            + ", ".join(sorted(OUTLET_ACTIONS)))
    if isinstance(outlet, bool) or not isinstance(outlet, int) or outlet < 1:
        raise CannotExpress(f"outlet is a number from 1; got {outlet!r}. Outlet 0, every "
                            f"outlet at once, is never sent")

    def talk() -> collections.abc.Generator[str, str, typing.Any]:
        states = outlet_states((yield "?OutletStatus"))
        if outlet > len(states):
            raise CannotExpress(f"outlet {outlet}: the box lists {len(states)} outlets")
        reply = yield f"!OutletSet={outlet},{action}"
        if reply.strip() != "OK":
            raise BoxRefused(f"the box answered {reply.strip()[:120]!r} to outlet {outlet} "
                             f"{action}, not OK")
        return {"outlet": outlet, "action": action}
    return w.converse("write", host, user, password, talk())


def arm(verb: str, address: str, values: dict[str, typing.Any], driver: dict[str, str] | None = None,
        **_: object) -> tuple[int, dict[str, typing.Any]]:
    """The WattBox kind (`wire_telnet_wattbox.py`): the box's own telnet, one session at a time; its
    address is the route's own host, its login the route's `auth_env`. Two driver rows ride
    it: `telnet-wattbox` reads the UPS behind the box, `telnet-wattbox-outlets` reads and commands
    the box's own outlets."""
    w = seam._held_or_new("telnet-wattbox", values)
    by_outlet = (driver or {}).get("driver") == "telnet-wattbox-outlets"
    with seam.named({CannotExpress: "out-of-range", BoxRefused: "device-declined"}):
        if verb == "read":
            if by_outlet:
                return 200, read_outlets(w, address, values["user"], values["password"])
            return 200, read(w, address, values["user"], values["password"])
        if by_outlet and verb in OUTLET_ACTIONS:
            return 200, outlet_set(w, address, values["user"], values["password"], verb,
                                           values.get("outlet"))
        raise refusals.Refused("driver-cannot",
                               f"the {(driver or {}).get('driver') or 'telnet-wattbox'} driver has "
                               f"no wire call for {verb!r}")
