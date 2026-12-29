"""The Nexia / Trane Home wire: mynexia.com, the mobile API the phone app uses.

CLOUD-ONLY AND THAT IS THE HARDWARE'S FAULT, NOT A CHOICE HERE. A Trane XL950 sits on a
communicating 4-wire bus; it has no local API and no local listener — a full TCP scan finds
none. So this is the one place where "no cloud" is not available at any price.

THE SHAPE OF THE API, measured rather than taken from a library:

    POST /mobile/accounts/sign_in     login+password  -> {mobile_id, api_key}
    GET  /mobile/session              -> the houses, as _links.child[]
    GET  /mobile/houses/<id>          -> items[], each with features[]
    POST <feature action href>        the feature carries its OWN action urls

The last line is the whole character of it: this API is HATEOAS. A thermostat does not have
a documented "set temperature" endpoint — it reports the URLs it will accept right now, and
they change with the device's own state. So this file follows links rather than building
paths, which is why it cannot construct a call the device is not currently offering.

"""

import typing

import refusals
import seam
import web_address
import wire

if typing.TYPE_CHECKING:
    import wire_http


BASE = "https://www.mynexia.com"

# THE REGISTER'S WORDS AND THE WIRE'S. The `thermostat` type's `mode` is
# `auto|cool|heat|off|emheat` and its `run_mode` `schedule|temporary|permanent`, one spelling for
# both vendors; this driver maps mynexia's words both ways — upper-case modes on the wire, and its
# own run-mode names — as Hue's driver maps brightness.
RUN_MODE = {"run_schedule": "schedule", "permanent_hold": "permanent",
            "temporary_hold": "temporary"}


class WireError(Exception):
    """The cloud did not answer, or refused."""


class CannotExpress(Exception):
    """A value or mode this thermostat does not offer. NOT a transport fault — `arm` maps
    the two onto different refusals, and a caller told 'unreachable' looks at the network
    for a fault that is in their own request."""


class Refusal(Exception):
    """The act arm's refusal before the wire, carrying the door's reason — as TCC's does."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


def _headers(w: 'wire_http.HttpWire', mobile_id: int | str, api_key: str) -> None:
    """The identity headers, set on the session — which is the wire the reach holds."""
    w.secrets.add(api_key, "{api_key}")
    w.headers.update({"User-Agent": "rakhwala", "X-MobileId": str(mobile_id),
                      "X-ApiKey": api_key, "Accept": "application/json",
                      "X-AppVersion": "5.9.1"})


def _get(w: 'wire_http.HttpWire', cls: str, url: str) -> dict[str, dict[str, typing.Any]]:
    try:
        a = w.send(cls, "GET", web_address.on_host(BASE, url))
    except wire.Unanswered as e:
        raise WireError(f"{w.safe(url)} did not answer: {e}") from e
    if a.status in (401, 403):
        raise wire.SessionLost(f"mynexia.com refused the held session's api key ({a.status})")
    if a.status >= 400:
        raise WireError(f"{w.safe(url)} refused with {a.status}: {w.secrets(a.text())[:200]!r}")
    return a.json(w.safe(url))


def session(w: 'wire_http.HttpWire', user: str, password: str) -> 'wire_http.HttpWire':
    """Sign in, on the wire the reach holds: the identity headers are set on it.

    The api_key comes back from the sign-in and is per MOBILE ID, not per account: the
    cloud treats this program as a phone. That is why the id is stable and handed in
    rather than random — a fresh id every run would enrol a new device on the account on
    every tick.
    """
    w.secrets.add(user, "{user}")
    w.secrets.add(password, "{password}")
    _headers(w, "rakhwala", "notnull")
    try:
        a = w.send("sign-in", "POST", BASE + "/mobile/accounts/sign_in",
                   form={"login": user, "password": password})
        d = a.json("mynexia.com sign-in")
    except wire.Unanswered as e:
        raise WireError(f"mynexia.com sign-in did not answer: {e}") from e
    if not (d or {}).get("success"):
        raise WireError(
            f"mynexia.com refused the credentials: {(d or {}).get('error')}. ")
    res = d["result"]
    _headers(w, res["mobile_id"], res["api_key"])
    return w


def thermostats(w: 'wire_http.HttpWire', cls: str = "read") -> list[dict[str, typing.Any]]:
    """Every thermostat on the account, with the feature blocks that carry its actions: the
    session request and one per house, each at `cls`'s timeout."""
    s = _get(w, cls, BASE + "/mobile/session")["result"]
    out = []
    for child in (s.get("_links") or {}).get("child", []):
        house = _get(w, cls, child["href"])["result"]
        items = ((house.get("_links") or {}).get("child") or [{}])[0].get("data", {}).get("items")
        for item in items or []:
            names = {f.get("name") for f in item.get("features", [])}
            if "thermostat" in names:
                item["_house"] = {"id": house.get("id"), "name": house.get("name"),
                                  "latitude": house.get("latitude"),
                                  "longitude": house.get("longitude"),
                                  "time_zone": house.get("time_zone")}
                out.append(item)
    return out


def houses_of(items: list[dict[str, typing.Any]]) -> int:
    """The houses a listing spanned — what each later listing costs, one request per house."""
    return len({(i.get("_house") or {}).get("id") for i in items}) or 1


def _feature(item: dict[str, typing.Any], name: str) -> typing.Any:
    for f in item.get("features", []):
        if f.get("name") == name:
            return f
    return None


def to_register_mode(wire: typing.Any) -> str | None:
    return wire.lower() if isinstance(wire, str) else wire


def to_wire_mode(mode: str) -> str:
    return mode.upper() if isinstance(mode, str) else mode


def state_of(item: dict[str, typing.Any]) -> dict[str, typing.Any]:
    """The fields the register's type declares, named, in the register's words."""
    t = _feature(item, "thermostat") or {}
    mode = _feature(item, "thermostat_mode") or {}
    run = _feature(item, "thermostat_run_mode") or {}
    # The setpoints are on the THERMOSTAT feature itself, flat, with their own limits
    # beside them. The first version of this file looked for a `zones[0].setpoints`
    # block — the shape a different Nexia model uses — and reported null for both, which
    # is a zero that is not a zero. Read the device.
    return {
        "temperature": t.get("temperature"),
        "scale": t.get("scale"),
        "status": t.get("system_status") or t.get("status"),
        "operating_state": t.get("operating_state"),
        "mode": to_register_mode(mode.get("value")),
        # A run-mode word the map does not hold is served as the wire said it, lower-cased,
        # rather than guessed into one of the three.
        "run_mode": RUN_MODE.get(run.get("value") or "", to_register_mode(run.get("value"))),
        "setpoint_heat": t.get("setpoint_heat"),
        "setpoint_cool": t.get("setpoint_cool"),
        # Carried because a caller that wants to WRITE a setpoint needs them and the
        # vendor will simply refuse an out-of-range value without saying what the range is.
        "limits": {"heat": [t.get("setpoint_heat_min"), t.get("setpoint_heat_max")],
                   "cool": [t.get("setpoint_cool_min"), t.get("setpoint_cool_max")],
                   "increment": t.get("setpoint_increment"),
                   "delta": t.get("setpoint_delta")},
        # The active mode's setpoint, null in auto and off — the number set_and_hold writes.
        "setpoint": {"cool": t.get("setpoint_cool"), "heat": t.get("setpoint_heat")}.get(
            to_register_mode(mode.get("value")) or ""),
        "permanent_hold": run.get("value") == "permanent_hold" if run else None,
        "fan_mode": (_feature(item, "thermostat_fan_mode") or {}).get("value"),
        "fan_modes": fan_modes_of(item),
    }


def _offered(feature: typing.Any) -> list[str]:
    """A feature's option values, without the header the vendor lists as its first option."""
    return [o.get("value") for o in ((feature or {}).get("options") or [])
            if o.get("value") and not o.get("header") and not o.get("info")]


def fan_modes_of(item: dict[str, typing.Any]) -> list[str] | None:
    """The fan modes this thermostat offers RIGHT NOW — read, never assumed. Null when the
    thermostat carries no fan feature."""
    feature = _feature(item, "thermostat_fan_mode")
    return _offered(feature) if feature is not None else None


def modes_of(item: dict[str, typing.Any]) -> list[str]:
    """What this thermostat says it will accept RIGHT NOW — read, never assumed."""
    mode = _feature(item, "thermostat_mode") or {}
    opts = [o.get("value") for o in (mode.get("options") or []) if o.get("value")]
    # The vendor includes the feature's own name as the first option; it is not a mode.
    return [o for o in opts if o != "thermostat_mode"]


def set_mode(w: 'wire_http.HttpWire', item: dict[str, typing.Any], mode: str) -> dict[str, dict[str, typing.Any]]:
    """Set AUTO / COOL / HEAT / OFF, by following the URL the device offers.

    The action url comes from the device's own feature block. If it is not there, this
    refuses rather than constructing one — a path this API is not currently offering is a
    path it will not honour, and guessing produces a 404 that reads like an outage.
    """
    # THE WRITE GATE, AT THE WIRE. Ownership, asked of the reach the door
    # named for this call (ownership.py): the owner writes only a reach it owns, and any other
    # process writes nothing — the logic acts at its door.
    # It is HERE, in the function that moves the thing, and not only at the door that calls it:
    # a gate a caller must remember is a gate with as many holes as there are callers, and this
    # application has two — /v1/act and the worker's own subcommands. Reads are untouched.
    import ownership
    ownership.assert_may_write(f"nexia: set_mode {mode}")
    feature = _feature(item, "thermostat_mode") or {}
    offered = modes_of(item)
    if mode not in offered:
        raise CannotExpress(
            f"{mode!r} is not a mode this thermostat offers: " + ", ".join(offered))
    action = (feature.get("actions") or {}).get("update_thermostat_mode") or {}
    href = action.get("href")
    if not href:
        raise WireError(
            "the thermostat is not offering update_thermostat_mode right now. This API "
            "reports the actions it will accept and they change with the device's state; "
            "a url built by hand here would 404 and read like an outage.")
    try:
        a = w.send("write", "POST", web_address.on_host(BASE, href), json={"value": mode})
    except wire.Unanswered as e:
        raise WireError(f"the mode change did not reach mynexia.com: {e}") from e
    if a.status in (401, 403):
        raise wire.SessionLost(f"mynexia.com refused the held session's api key ({a.status})")
    if a.status >= 400:
        raise WireError(f"the mode change was refused with {a.status}: "
                        f"{w.secrets(a.text())[:200]!r}")
    return a.json("the mode change") if a.body else {}


def _post(w: 'wire_http.HttpWire', feature: typing.Any, action_name: str, body: dict[str, typing.Any], what: str) -> dict[str, bool]:
    """POST `body` to the action url the feature offers. Refuses an absent action rather than
    building a url: a path this API is not offering is a path it will not honour."""
    import ownership
    ownership.assert_may_write(f"nexia: {what}")
    href = (((feature or {}).get("actions") or {}).get(action_name) or {}).get("href")
    if not href:
        raise WireError(
            f"the thermostat is not offering {action_name} right now. This API reports the "
            f"actions it will accept and they change with the device's state; a url built by "
            f"hand here would 404 and read like an outage.")
    try:
        a = w.send("write", "POST", web_address.on_host(BASE, href), json=body)
    except wire.Unanswered as e:
        raise WireError(f"{what} did not reach mynexia.com: {e}") from e
    if a.status in (401, 403):
        raise wire.SessionLost(f"mynexia.com refused the held session's api key ({a.status})")
    if a.status >= 400:
        raise WireError(f"{what} was refused with {a.status}: {w.secrets(a.text())[:200]!r}")
    return a.json(what) if a.body else {}


def _run_mode(w: 'wire_http.HttpWire', item: dict[str, typing.Any], value: str) -> dict[str, bool]:
    feature = _feature(item, "thermostat_run_mode")
    if value not in _offered(feature):
        raise CannotExpress(f"{value!r} is not a run mode this thermostat offers: "
                            + ", ".join(_offered(feature)))
    return _post(w, feature, "update_thermostat_run_mode", {"value": value},
                 f"the run mode {value}")


def set_and_hold(w: 'wire_http.HttpWire', item: dict[str, typing.Any], temperature: int) -> dict[str, bool]:
    """The ACTIVE mode's setpoint and a permanent hold. Two requests, the hold first: a setpoint
    that then fails leaves the old number held, which the verify reads as not matched, rather
    than a new number under the schedule's temporary hold.

    Refused before the wire: an active mode with no setpoint (auto, off) `driver-cannot`; a
    number outside the device's own bound for the mode, or closer to the other setpoint than
    the device's own minimum gap, `out-of-range` — the other setpoint is never moved."""
    import ownership
    ownership.assert_may_write(f"nexia: set_and_hold {temperature}")
    st = state_of(item)
    mode = st["mode"]
    if mode not in ("cool", "heat"):
        raise Refusal("driver-cannot", f"nexia: the active mode is {mode!r}, which has no "
                                       f"setpoint — set_and_hold writes the active mode's number")
    if isinstance(temperature, bool) or not isinstance(temperature, int):
        raise CannotExpress(f"the temperature {temperature!r} is not a whole number")
    lo, hi = st["limits"][mode][:2]
    if lo is None or hi is None:
        raise Refusal("stale-precondition", f"nexia: the thermostat names no {mode} bound — a "
                                            f"number is never written against an unread bound")
    if not lo <= temperature <= hi:
        raise CannotExpress(f"{temperature} is outside the thermostat's own {mode} bound {lo}..{hi}")
    heat, cool = st["setpoint_heat"], st["setpoint_cool"]
    heat, cool = (temperature, cool) if mode == "heat" else (heat, temperature)
    gap = st["limits"].get("delta") or 0
    if heat is None or cool is None or cool - heat < gap:
        raise CannotExpress(f"heat {heat} and cool {cool} leave less than the thermostat's own "
                            f"{gap}F gap; the other setpoint is never moved to make room")
    # Both action urls are asked for before either request goes, so an action the zone is not
    # offering refuses the act whole rather than after the hold has landed.
    run = _feature(item, "thermostat_run_mode") or {}
    wanted = [("thermostat", f"set_{mode}_setpoint")]
    if run.get("value") != "permanent_hold":
        wanted.append(("thermostat_run_mode", "update_thermostat_run_mode"))
    for name, action in wanted:
        if not (((_feature(item, name) or {}).get("actions") or {}).get(action) or {}).get("href"):
            raise WireError(f"the thermostat is not offering {action} right now; a url built "
                            f"by hand here would 404 and read like an outage.")
    if run.get("value") != "permanent_hold":
        _run_mode(w, item, "permanent_hold")
    return _post(w, _feature(item, "thermostat"), f"set_{mode}_setpoint",
                 {"heat": heat, "cool": cool}, f"the setpoints heat {heat} cool {cool}")


def release(w: 'wire_http.HttpWire', item: dict[str, typing.Any]) -> dict[str, bool]:
    """Give the schedule its thermostat back."""
    import ownership
    ownership.assert_may_write("nexia: release the hold")
    return _run_mode(w, item, "run_schedule")


def set_fan(w: 'wire_http.HttpWire', item: dict[str, typing.Any], mode: str) -> dict[str, bool]:
    """The fan mode, one of the values the thermostat offers now — never one it does not."""
    import ownership
    ownership.assert_may_write(f"nexia: set_fan {mode}")
    feature = _feature(item, "thermostat_fan_mode")
    offered = _offered(feature)
    if mode not in offered:
        raise CannotExpress(f"{mode!r} is not a fan mode this thermostat offers: "
                            + (", ".join(offered) or "none"))
    return _post(w, feature, "update_thermostat_fan_mode", {"value": mode},
                 f"the fan mode {mode}")


def arm(verb: str, address: str | None, values: dict[str, typing.Any], **_: object) -> tuple[int, dict[str, typing.Any] | None]:
    """The only CLOUD transport for one home's heating and cooling. HELD: the reach's
    session is the wire carrying the sign-in's identity headers; a process that holds no reach
    signs in per call."""
    with seam.named({Refusal: None, CannotExpress: "out-of-range", WireError: "unreachable"}):
        w = values.get("session") or session(seam.wire_for("https-nexia"), values["user"],
                                                   values["password"])
        if verb == "list":
            # THE ACCOUNT LISTING: the session request and one per house, serving every
            # thermostat on the reach. The cycle's one exchange; an act's, at the write class.
            items = thermostats(w, values.get("class") or "read")
            return 200, {"readings": {str(t.get("id")): state_of(t) for t in items},
                         "rows": {str(t.get("id")): t for t in items},
                         "houses": houses_of(items)}
        wanted = int(values["gateway_id"])
        item = (values.get("row") if values.get("row") is not None
                else next((t for t in thermostats(w) if t.get("id") == wanted), None))
        if item is None:
            raise refusals.Refused(
                "no-such-device",
                f"the Nexia account has no thermostat with id {wanted}. The id is the "
                f"vendor's own and changes if the device is removed and re-enrolled.")
        if verb == "read":
            return 200, state_of(item)
        if verb == "set_mode":
            # THE DRIVER IS HANDED THE LISTING'S ROW: it lists nothing of its own.
            return 200, set_mode(w, item, to_wire_mode(values["mode"]))
        if verb == "set_and_hold":
            return 200, set_and_hold(w, item, values["temperature"])
        if verb == "release":
            return 200, release(w, item)
        if verb == "set_fan":
            return 200, set_fan(w, item, values["mode"])
        raise refusals.Refused("driver-cannot",
                               f"the nexia driver has no wire call for {verb!r}")


def sign_in(values: dict[str, typing.Any]) -> 'wire_http.HttpWire':
    return session(seam.wire_for("https-nexia"), values["user"], values["password"])
