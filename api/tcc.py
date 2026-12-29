"""TOTAL CONNECT COMFORT — the thermostats' only path, a library.

The account is single-tenant: one copy authenticates and the rest read through the broker, which
lives in the API half, so the client lives where the API can reach it.

A failure raises `WireError("tcc:...")`: a library that exits takes the web process with it, and
the door that imports this serves other callers.

ON ITS KIND'S WIRE. The client rides `wire_https_tcc.py`, handed in:
the wire holds the cookie jar, the re-login arm (the sign-in page's path), the sign-in floor and
the kept landing. Every exchange is sent once; the one re-send is the wire's own arm, on a read.
A thermostat is read by its device id, the route's `gateway_id`: one `raw`, no listing.

THE WRITE GATE IS IN EVERY WRITE VERB'S OWN BODY, not only in the funnel they share. `_submit`,
`set_and_hold`, `release` and `set_mode` carry it, because this file is under the enumerating scan
that grades every write-named verb in every driver (tests-gate-every-write-primitive.py) and its
rule is the right one: a gate a caller must remember is a gate with as many holes as there are
callers.
"""


import typing

import ownership
import refusals
import seam
import web_address
import wire

if typing.TYPE_CHECKING:
    import wire_https_tcc


# THE REGISTER'S MODE WORDS -> THE CLIENT'S (the type's `mode` is the register's enum).
_SETPOINT_KEY = {"cool": "CoolSetpoint", "heat": "HeatSetpoint"}


class WireError(Exception):
    """The portal did not do what was asked. The message carries its own `tcc:<what>` tag."""


class CannotExpress(Exception):
    """A value this client will not guess at — an unmapped mode."""


class Refusal(Exception):
    """The act arm's refusal before the wire, carrying the door's reason."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


class TCC:
    BASE = "https://mytotalconnectcomfort.com"
    HOLD = ("schedule", "temporary", "permanent")
    MODES = ("emheat", "heat", "off", "cool", "auto", "auto")
    # FanMode on the wire is an index into these; fanData's four `fanMode…Allowed` flags, in the
    # same order, say which the thermostat offers.
    FAN = ("auto", "on", "circulate", "follow_schedule")
    FAN_ALLOWED = ("fanModeAutoAllowed", "fanModeOnAllowed", "fanModeCirculateAllowed",
                   "fanModeFollowScheduleAllowed")

    def __init__(self, user: str, password: str, w: 'wire_https_tcc.TccWire') -> None:
        """`w` is the kind's wire (`wire_https_tcc.py`), handed in — the session and its arm."""
        # TWO STATEMENTS, NOT A TUPLE: a credential scan reads a tuple assignment
        # as a key called `_password` and refuses it.
        self._user = user
        self._password = password   # an argument, not a value — pragma: allowlist secret
        self.w = w
        w.credentials(user, password)
        self._counter = 1700000000000

    def raw(self, did: str) -> dict[str, typing.Any]:
        """One thermostat's data — one `raw`, by its device id."""
        self._counter += 1
        d = self.w.exchange("read", "GET",
                            self.BASE + web_address.path("/portal/Device/CheckDataSession/{id}?_={n}", id=did, n=self._counter))
        if not d or "latestData" not in d:
            raise wire.Unanswered(f"tcc:read:{did}  the portal answered without device data")
        return d

    def _submit(self, did: str, **settings: typing.Any) -> dict[str, typing.Any]:
        # THE WRITE GATE. Every TCC write — set_and_hold, release,
        # set_mode — funnels through this one function, so this is the point of action for
        # the thermostats. The selector decides by what this process is: the owner writes only a
        # reach it owns, and no other process writes. The refusal line is printed by the gate.
        ownership.assert_may_write(f"tcc: submit {settings} to thermostat {did}")
        body = {"DeviceID": int(did), "SystemSwitch": None, "HeatSetpoint": None,
                "CoolSetpoint": None, "HeatNextPeriod": None, "CoolNextPeriod": None,
                "StatusHeat": None, "StatusCool": None, "FanMode": None}
        body.update(settings)
        # THE WRITE IS SENT ONCE, WHATEVER IT MET — the client's own rule, so every caller
        # of the client gets it, `presence`'s included.
        r = self.w.exchange("write", "POST",
                            self.BASE + "/portal/Device/SubmitControlScreenChanges",
                            json_body=body)
        if not r or r.get("success") != 1:
            raise WireError(f"tcc:write:{did}  the portal refused the settings: {r}")
        return r

    # The verbs the thermostat type declares, and nothing else. A client that can do more than
    # the job needs is a client with untested paths in it.
    #
    # EACH CARRIES THE GATE IN ITS OWN BODY as well as in `_submit`. Belt and braces on
    # purpose: this file is under the enumerating scan now, and its rule is that a verb
    # named like a write proves the gate itself rather than trusting the funnel it happens
    # to call today.
    def set_and_hold(self, did: str, mode: str, temp: int) -> dict[str, int]:
        """The number and the permanent hold, in ONE request that cannot half-land."""
        ownership.assert_may_write(f"tcc: set_and_hold {mode} {temp} on thermostat {did}")
        key = "CoolSetpoint" if mode == "cool" else "HeatSetpoint"
        return self._submit(did, **{key: float(temp), "StatusCool": 2, "StatusHeat": 2})

    def release(self, did: str) -> dict[str, int]:
        """Give the schedule back its own thermostat."""
        ownership.assert_may_write(f"tcc: release the hold on thermostat {did}")
        return self._submit(did, StatusCool=0, StatusHeat=0)

    def set_mode(self, did: str, mode: str) -> typing.Any:
        ownership.assert_may_write(f"tcc: set_mode {mode} on thermostat {did}")
        if mode not in self.MODES:
            raise CannotExpress(f"tcc:mode  {mode!r} is not one of {self.MODES}")
        return self._submit(did, SystemSwitch=self.MODES.index(mode))

    def set_fan(self, did: str, mode: str) -> dict[str, int]:
        ownership.assert_may_write(f"tcc: set_fan {mode} on thermostat {did}")
        if mode not in self.FAN:
            raise CannotExpress(f"tcc:fan  {mode!r} is not one of {self.FAN}")
        return self._submit(did, FanMode=self.FAN.index(mode))


def act(c: 'TCC', verb: str, did: str, reading: dict[str, typing.Any] | None, values: dict[str, typing.Any]) -> dict[str, int]:
    """THE TCC ACT ARM: `set_and_hold`, `release`, `set_mode` and `set_fan`
    through the client, each write sent once whatever it met. The mode, the bound and the fan modes
    offered are the door's `requires` read of the device, handed in as `reading` — the driver
    opens no read of its own. Refused before the wire: an active mode with no setpoint (`off`,
    `auto`) `driver-cannot`; a `reading` whose `limits` (or `fan_modes`) is null
    `stale-precondition`; a temperature outside the device's own bound for the active mode, or a
    fan mode the device does not offer, `out-of-range`."""
    if verb == "release":
        return c.release(did)
    if verb == "set_mode":
        return c.set_mode(did, values["mode"])
    if verb == "set_fan":
        offered = reading.get("fan_modes") if isinstance(reading, dict) else None
        if offered is None:
            raise Refusal("stale-precondition", f"tcc:{did}  set_fan was handed no reading of the "
                                                f"fan modes the device offers — a mode is never "
                                                f"written against an unread offer")
        if values["mode"] not in offered:
            raise Refusal("out-of-range", f"tcc:{did}  {values['mode']!r} is not a fan mode this "
                                          f"thermostat offers: " + ", ".join(offered))
        return c.set_fan(did, values["mode"])
    if not isinstance(reading, dict):
        raise Refusal("stale-precondition", f"tcc:{did}  set_and_hold was handed no reading of "
                                            f"the device — the mode it writes is the reading's")
    mode = reading.get("mode")
    if mode not in _SETPOINT_KEY:
        raise Refusal("driver-cannot", f"tcc:{did}  the active mode is {mode!r}, which has no "
                                       f"setpoint — set_and_hold writes the active mode's number")
    limits = reading.get("limits")
    if limits is None:
        raise Refusal("stale-precondition", f"tcc:{did}  the reading's `limits` is null — the "
                                            f"portal omitted the bound, and a number is never "
                                            f"written against an unread bound")
    lo, hi = (limits.get(mode) or [None, None])[:2]
    temp = values["temperature"]
    if lo is None or hi is None or not lo <= temp <= hi:
        raise Refusal("out-of-range", f"tcc:{did}  {temp} is outside the device's own {mode} "
                                      f"bound {lo}..{hi}")
    return c.set_and_hold(did, mode, temp)


def fields(c: 'TCC', did: int | str) -> dict[str, typing.Any]:
    """ONE thermostat in the register's words — the `thermostat` type's fields.

    `mode` is the register's lower-case enum; `run_mode` is the ACTIVE mode's hold and null in
    `auto` and `off`, as `setpoint` is; `permanent_hold` is true when either mode is held — the
    fact `release` clears. `reachable` is null when the portal's answer carries no `deviceLive`
    and false only when the portal says so. What the portal's raw answer does not carry
    (`status`, `operating_state`) is served null; `limits` is the setpoint bounds where the
    answer names them.
    """
    d = c.raw(str(did))
    ui = d["latestData"]["uiData"]
    fan = d["latestData"].get("fanData") or {}
    mode = c.MODES[ui["SystemSwitchPosition"]]
    hold_cool, hold_heat = c.HOLD[ui["StatusCool"]], c.HOLD[ui["StatusHeat"]]
    run_mode = hold_cool if mode == "cool" else (hold_heat if mode == "heat" else None)
    bounds = {k: ui.get(k) for k in ("HeatLowerSetptLimit", "HeatUpperSetptLimit",
                                     "CoolLowerSetptLimit", "CoolUpperSetptLimit")}
    limits = None
    if all(v is not None for v in bounds.values()):
        limits = {"heat": [bounds["HeatLowerSetptLimit"], bounds["HeatUpperSetptLimit"]],
                  "cool": [bounds["CoolLowerSetptLimit"], bounds["CoolUpperSetptLimit"]]}
    return {
        "temperature": ui.get("DispTemperature"),
        "status": None,
        "operating_state": None,
        "mode": mode,
        "run_mode": run_mode,
        "setpoint_heat": ui.get("HeatSetpoint"),
        "setpoint_cool": ui.get("CoolSetpoint"),
        "setpoint": ui["CoolSetpoint"] if mode == "cool" else (
            ui["HeatSetpoint"] if mode == "heat" else None),
        "permanent_hold": hold_cool == "permanent" or hold_heat == "permanent",
        "reachable": (None if "deviceLive" not in d
                      else bool(d.get("deviceLive")) and not d.get("communicationLost")),
        "limits": limits,
        # The fan: null where the portal's answer carries no fanData.
        "fan_mode": (c.FAN[fan["fanMode"]] if isinstance(fan.get("fanMode"), int)
                     and 0 <= fan["fanMode"] < len(c.FAN) else None),
        "fan_modes": ([m for m, k in zip(c.FAN, c.FAN_ALLOWED) if fan.get(k)]
                      if fan else None),
    }


def arm(verb: str, address: str | None, values: dict[str, typing.Any], **_: object) -> tuple[int, dict[str, typing.Any]]:
    """Total Connect Comfort — the thermostats' portal, on its kind's wire.

    HELD: the reach's session is a client on the kind's wire — its cookie jar, its re-login arm,
    its sign-in floor. A thermostat is read by the route's `gateway_id`, the portal's device id:
    one `raw`, and no account listing on the owner's cycle or act. THE ACT ARM: the three
    writes go through the driver, the mode and the bound taken from the door's `requires` read
    of the device (`reading`), and the driver opens no read of its own."""
    held = values.get("session")
    c = held if held is not None else TCC(values["user"], values["password"],
                                              seam.wire_for("https-tcc"))
    with seam.named({Refusal: None, CannotExpress: "out-of-range", WireError: "unreachable"}):
        if verb == "read":
            return 200, fields(c, values["gateway_id"])
        if verb in ("set_and_hold", "release", "set_mode", "set_fan"):
            return 200, act(c, verb, values["gateway_id"], values.get(seam._DOOR_READING), values)
        raise refusals.Refused(
            "driver-cannot", f"the https-tcc driver has no wire call for {verb!r}")


def sign_in(values: dict[str, typing.Any]) -> 'TCC':
    """The portal's client on its wire. Nothing is sent here: the first read that lands on the
    sign-in page signs in through the wire's arm, under the floor."""
    return TCC(values["user"], values["password"], seam.wire_for("https-tcc"))
