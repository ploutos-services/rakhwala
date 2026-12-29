"""From a device's route to its driver's one call: the values it needs, the address it goes to, the gate a write passes, and whether the vendor accepted it."""
import json
import typing

import adc
import bluos
import device_keys
import eero
import enphase
import gateway_keys
import gree
import hue
import integra
import lutron
import miele
import nexia
import nut
import ownership
import pentair
import powerview
import refusals
import register
import ring
import rinnai
import samsung
import seam
import sessions
import smarthq
import smartthings
import somfy
import sony_arm
import tcc
import tesla
import thinq
import tuya
import wattbox
import web_address
import wire

# THE VALUES THE DOOR FILLS, PER DRIVER. A template a wire renders
# (`wire: http`) may name a type param of the driver's types, a key `_wire_values` fills for
# that driver, or a value `act()` derives; the validator refuses any other placeholder. One
# list per driver, kept here beside the code that fills it, and the suite grades this constant
# against `_wire_values` (every arm, called) and `_DERIVED_VALUES` against `_act_core` (every
# `wire_values[...] =` it writes) — so the list cannot drift from the filler. `None` is the
# default arm, which every driver without one of its own takes.
WIRE_VALUE_KEYS = {
    "hue": ("key", "light_id"),
    "gree": ("key", "mac"),
    "adc": ("user", "password", "cookie", "cookie_path", "gateway_id", "type"),
    "https-tcc": ("user", "password", "gateway_id"),
    "http-enphase": ("user", "password", "cache", "serial", "gateway_id"),
    "nexia": ("user", "password", "gateway_id"),
    "somfy-tahoma": ("token", "gateway_id"),
    "tesla": (),
    "bluos": (),
    "integra": (),
    "pentair": (),
    "ring": ("ring", "gateway_id"),
    "smartthings": ("smartthings", "gateway_id"),
    "smarthq": ("smarthq", "gateway_id"),
    "miele": ("miele", "gateway_id"),
    "tuya": ("key", "gw_id", "version"),
    "sony": ("psk",),
    "samsung": ("token", "mac"),
    "eero": ("token",),
    "rinnai": ("user", "password"),
    "thinq": ("token",),
    "lutron-ra2": ("user", "password", "gateway_id"),
    "tcp-nut": ("daemon", "gateway_id", "command_login"),
    "tcp-nut-runtime": ("daemon", "gateway_id"),
    "telnet-wattbox": ("user", "password"),
    "telnet-wattbox-outlets": ("user", "password"),
    None: ("gateway_id",),
}

# What `act()` derives onto the wire after `_wire_values`: the verb a `verify` block implies
# (`primary`, `on`), Hue's wire brightness and saturation (`bri`, `sat`) and a one-way device's
# `command`. A param may carry one of these; the door never writes over a param named for one.
_DERIVED_VALUES = ("on", "primary", "bri", "sat", "command")


def _fill(template: typing.Any, values: dict[str, typing.Any]) -> typing.Any:
    """Render a driver's templated query or body against this call's values. A path is web_address.path's.

    Substitution is whole-value, not string interpolation: {"primary": "{primary}"}
    with primary=0.2 yields the number 0.2, not the string "0.2". A gateway that
    silently accepts a string and does nothing is a failure mode worth designing out.
    """
    if isinstance(template, dict):
        return {k: _fill(v, values) for k, v in template.items()}
    if isinstance(template, list):
        return [_fill(v, values) for v in template]
    if isinstance(template, str) and template.startswith("{") and template.endswith("}"):
        key = template[1:-1]
        if key in values:
            return values[key]
    return template


def _members_values(driver: dict[str, typing.Any], route: dict[str, typing.Any],
                    overlay: dict[str, dict[str, dict[str, typing.Any]]] | None) -> dict[str, str]:
    """What a gateway's members read is handed: the credential its kind needs, nothing else."""
    if driver["driver"] == "hue":
        return {"key": gateway_keys.hue_key(route["auth_env"])}
    if driver["driver"] == "somfy-tahoma":
        return {"token": gateway_keys.somfy_token(route["auth_env"])}
    if driver["driver"] == "lutron-ra2":
        # The members read rides HTTP, but the reach's held session is the telnet connection,
        # whose sign-in the first exchange on the reach opens.
        user, password = gateway_keys.lutron_credentials(route["auth_env"])
        return {"user": user, "password": password}
    if driver["driver"] == "http-enphase":
        user, password, cache = gateway_keys.enphase_credentials(route["auth_env"])
        return {"user": user, "password": password, "cache": cache,
                "serial": gateway_keys.enphase_serial(overlay if overlay is not None
                                                  else register._overlay())}
    return {}


def lists(driver: dict[str, typing.Any] | None) -> bool:
    """Whether the driver row declares an account listing as its `list` verb."""
    return any(c.get("verb") == "list" for c in (driver or {}).get("calls") or [])


def lists_rows(driver: dict[str, typing.Any]) -> bool:
    """A listing kind whose write needs the listing's row — the item that offers its own action
    URL by its state (nexia)."""
    return lists(driver) and (driver or {}).get("wire") == "https-nexia"


def members(route: dict[str, typing.Any], overlay: dict[str, dict[str, dict[str, typing.Any]]] | None = None) -> dict[str, typing.Any]:
    """A routed gateway's MEMBERS READ: its driver row's `members`
    verb through `_call` onto its kind's wire, like every other read. The reading the reach's
    loop holds is the one copy; no module keeps a cache of it beside the loop."""
    driver = {d["driver"]: d for d in register.drivers()}.get(route.get("driver"))
    if driver is None:
        raise refusals.Refused("no-such-driver", f"no driver row named {route.get('driver')!r}")
    status, got = _call(driver, "members", route["address"],
                        _members_values(driver, route, overlay), reach=route.get("reach"))
    if status != 200:
        raise refusals.Refused("unreachable", (got or {}).get("why")
                               or f"the {driver['driver']} members read answered {status}")
    return got


def _http(verb: str, address: str, values: dict[str, typing.Any], spec: typing.Any = None,
          driver: typing.Any = None) -> tuple[int, typing.Any]:
    """The generic HTTP kind: the driver row's templated call rendered and sent on the wire."""
    try:
        url = web_address.url(driver["transport"], address, web_address.path(spec["path"], **values))
    except web_address.BadAddress as e:
        raise refusals.Refused("unreachable", str(e)) from e
    w = seam._held_or_new("http", values)
    if driver["driver"] == "hue":
        w.secrets.add(values.get("key"), "{key}")
    if verb == "members":
        # A GATEWAY'S MEMBERS READ is its driver module's own (two requests), not a template.
        try:
            if driver["driver"] == "hue":
                return 200, hue.members(w, address, values["key"])
            if driver["driver"] == "powerview":
                return 200, powerview.members(w, address)
        except (hue.Unreachable, powerview.Unreachable) as e:
            raise refusals.Refused("unreachable", str(e)) from e
        except wire.WireFailure as e:
            raise refusals.Refused(
                "unreachable", f"the {driver['driver']} gateway at {address} did not answer its "
                               f"members read: {e.cost}") from e
    if driver["driver"] == "hue" and verb in ("set_color_temperature", "set_color", "alert", "lights_off"):
        # A COLOUR WRITE IS THE DRIVER MODULE'S OWN: it reads the lamp's capabilities first and
        # refuses by name what the lamp cannot do, so its row's template documents the PUT.
        k, lid = values["key"], values["light_id"]
        try:
            if verb == "lights_off":
                return hue.lights_off(w, address, k)
            if verb == "set_color_temperature":
                return hue.set_color_temperature(w, address, k, lid, values["mired"])
            if verb == "set_color":
                return hue.set_color(w, address, k, lid, values["hue"], values["sat"])
            return hue.alert(w, address, k, lid)
        except hue.Cannot as e:
            raise refusals.Refused(e.reason, str(e)) from e
        except hue.Unreachable as e:
            raise refusals.Refused("unreachable", str(e)) from e
        except wire.WireFailure as e:
            raise refusals.Refused(
                "unreachable", f"the hue bridge at {address} did not answer {verb}: {e.cost}") from e
    if driver["driver"] == "powerview" and verb == "set_tilt":
        # THE SHADE'S OWN READ ADMITS THE TILT (powerview.admit_tilt): its capability says whether
        # it has vanes, and capability 1 turns them only while closed. One read, then the write.
        try:
            powerview.check_tilt(w, address, values["gateway_id"])
        except powerview.CannotTilt as e:
            raise refusals.Refused(e.reason, str(e)) from e
        except (powerview.Unreachable, wire.WireFailure) as e:
            raise refusals.Refused(
                "unreachable", f"the powerview gateway at {address} did not answer the tilt's "
                               f"read: {getattr(e, 'cost', None) or e}") from e
    query = _fill(spec.get("query") or {}, values)
    # The display form a refusal may carry: scheme, address, and the TEMPLATE path with its
    # placeholders unfilled — {key} stays the literal string "{key}".
    safe = f"{driver['transport']}://{address}{spec['path']}"
    try:
        a = w.send(wire.verb_class(verb), spec["method"], url, json=_fill(spec.get("body"), values),
                   query=query or None)
    except wire.WireFailure as e:
        # THE REFUSAL NEVER CARRIES THE FILLED URL. For a key-in-path
        # driver — hue — the rendered path IS the credential, and this detail is served on the
        # OPEN /v1/state and /v1/grid doors.
        raise refusals.Refused("unreachable", f"{safe} did not answer: {e.cost}") from e
    try:
        payload = json.loads(a.body) if a.body else None
    except ValueError:   # no JSON: the text is carried instead
        payload = {"body": w.secrets(a.text())[:400]}
    return a.status, payload


# THE DISPATCH TABLE: wire kind -> its arm, and with its wire module.
_ARMS: dict[str, typing.Callable] = {
    "http": _http,
    "udp-gree": gree.arm,
    "telnet-lutron": lutron.arm,
    "tcp-tuya": tuya.arm,
    "https-tahoma": somfy.arm,
    "https-nexia": nexia.arm,
    "https-miele": miele.arm,
    "https-smarthq": smarthq.arm,
    "http-tesla": tesla.arm,
    "http-bluos": bluos.arm,
    "http-samsung": samsung.arm,
    "http-sony": sony_arm.arm,
    "tcp-eiscp": integra.arm,
    "https-eero": eero.arm,
    "https-rinnai": rinnai.arm,
    "https-thinq": thinq.arm,
    "https-smartthings": smartthings.arm,
    "tcp-screenlogic": pentair.arm,
    "https-ring": ring.arm,
    "adc": adc.arm,
    "https-tcc": tcc.arm,
    "http-enphase": enphase.arm,
    "tcp-nut": nut.arm,
    "telnet-wattbox": wattbox.arm,
}

WIRES: dict[str, tuple[typing.Callable, str]] = {
    kind: (arm, seam.WIRE_MODULES[kind]) for kind, arm in _ARMS.items()}


def _call(driver: dict[str, typing.Any], verb: str, address: str | None, values: dict[str, typing.Any],
          reach: str | None = None) -> tuple[int, typing.Any]:
    """Every driver call, reads included, passes here — 7.3's counting stub replaces it.

    `reach` is the reach of the route the register named for this call. It is set around the
    dispatch so a gate inside a driver module asks ownership of THAT reach (ownership.py)."""
    calls = {c["verb"]: c for c in driver["calls"]}
    spec = calls.get(verb)
    if spec is None:
        raise refusals.Refused(
            "driver-cannot",
            f"driver {driver['driver']!r} has no wire call for {verb!r} — "
            f"it knows " + ", ".join(sorted(calls)))
    # THE WRITE GATE IS OWNERSHIP. Every write this door can make
    # dispatches below, so this one call covers every transport, /v1/act, and arrive's lights
    # and garage — checked at the POINT OF ACTION, on every call. The selector decides by what
    # this process IS: the owner (`api`) writes only a reach it owns; any other entry writes
    # nothing — the logic acts at its instance's door. Reads are free.
    # Raised as a register.Refused so the door answers a named refusal, not a 500.
    if verb not in seam.READ_VERBS:
        _select(reach, f"{driver['driver']}: {verb} at {address}")
    with ownership.reach_of_call(reach):
        return _dispatch(driver, spec, verb, address, values)


def _select(reach: str | None, action: str) -> str:
    """The selector, its refusal named for the door: `not-owner`."""
    try:
        return ownership.select(reach, action)
    except ownership.NotOwner as e:
        raise refusals.Refused("not-owner", str(e)) from e


def _dispatch(driver: typing.Any, spec: dict[str, typing.Any], verb: str, address: str | None,
              values: dict[str, typing.Any]) -> tuple[int, typing.Any]:
    # DISPATCHED ON THE ROW'S `wire` — the kind, one value per kind, graded in the
    # suite against the schema's enum. Every kind is a branch, the generic `http` one included.
    kind = driver.get("wire")
    branch = WIRES.get(kind)
    if branch is None:
        raise refusals.Refused(
            "driver-cannot",
            f"driver {driver['driver']!r} names wire {kind!r}, which has no branch at this "
            f"door")
    fn = branch[0]
    return fn(verb, address, sessions._session_for(kind, dict(values, address=address)), spec=spec,
              driver=driver)


def _accepted(driver_name: str, status: int, payload: typing.Any) -> tuple[bool, str | None]:
    """Did the vendor accept the command? Vendor knowledge, written once, per driver."""
    if driver_name == "hue":
        return hue.accepted(status, payload)
    if driver_name == "powerview":
        return powerview.accepted(status, payload)
    if driver_name == "adc":
        if status == 200:
            return True, None
        return False, (payload or {}).get("why") or "the panel did not answer with a state"
    if driver_name in ("nexia", "https-tcc"):
        return status == 200, None
    if driver_name in ("ring", "bluos", "tesla", "smarthq"):
        return 200 <= status < 300, None
    if driver_name == "pentair":
        # There is no status on this wire. The driver raises on a message code that is not
        # the answer to what was asked, and a parse that does not consume the whole message
        # raises too — so anything arriving here decoded cleanly.
        return 200 <= status < 300, None
    if driver_name == "miele":
        # A WRITE THE WIRE CANNOT JUDGE. The appliance answers a write with an
        # EMPTY BODY, and Miele answers 5xx for a command it has in fact forwarded —
        # so a 5xx is ACCEPTED and the door's verify decides. A 4xx is the
        # vendor's refusal, named from the body the wire handed over. 401 and 403 never reach
        # here: the wire raised them as the session lost.
        if 200 <= status < 300 or status >= 500:
            return True, None
        body = (payload or {}).get("body") if isinstance(payload, dict) else None
        return False, f"Miele refused the action with {status}: {body or 'no body'}"
    if driver_name == "somfy-tahoma":
        # The gateway acknowledges that it QUEUED the transmission. On one-way RTS that is
        # the only acknowledgement that exists, so accepted means "sent" and never "moved" —
        # which is why the type carries no verify block and the door answers verified:null.
        return status == 200, None
    if driver_name == "tuya":
        # A return code is raised by the wire, so anything arriving here is the ack.
        return status == 200, None
    if driver_name == "lutron-ra2":
        # ACCEPTED WHEN SENT: the processor reports nothing for a write that
        # changes nothing, so silence is never a refusal — the door's verify decides.
        return status == 200, None
    if driver_name == "gree":
        # The unit's own `r` arrives as the status (see _gree), so anything but 200 is a
        # refusal it made rather than a transport failure. Naming the columns it was
        # answering about makes "it said no" into "it said no about SetTem".
        if status == 200:
            return True, None
        opt = (payload or {}).get("opt") if isinstance(payload, dict) else None
        return False, (f"the unit answered r={status}"
                       + (f" for {', '.join(opt)}" if opt else ""))
    return 200 <= status < 300, None


def wire_inputs(driver_name: str | None) -> set[str]:
    """The names the door fills for this driver: its `_wire_values` keys and the derived ones."""
    return set(WIRE_VALUE_KEYS.get(driver_name, WIRE_VALUE_KEYS[None])) | set(_DERIVED_VALUES)


def refused_param_names() -> set[str]:
    """A type param may not be named `reading` or for a key `_wire_values` fills — the door
    writes those over a param. The derived values may be params."""
    return {"reading"} | {k for keys in WIRE_VALUE_KEYS.values() for k in keys}


def _named(names: tuple[str, ...], got: tuple) -> dict:
    return dict(zip(names, got, strict=True))


_LOGIN = ("user", "password")

# WHAT EACH DRIVER'S CALLS NEED BEFORE THE VERB'S OWN VALUES, from the device and its route.
_FILLS: dict[str | None, typing.Callable[[dict, dict], dict]] = {
    "hue": lambda d, r: {"key": gateway_keys.hue_key(r["auth_env"]),
                         "light_id": d["ids"]["gateway_id"]},
    "gree": lambda d, r: {"key": device_keys.gree_key(r["auth_env"], d["ids"]["mac"]),
                          "mac": d["ids"]["mac"]},
    "adc": lambda d, r: {
        **_named((*_LOGIN, "cookie"), gateway_keys.adc_credentials(r["auth_env"])),
        "cookie_path": gateway_keys.adc_cookie_path(r["auth_env"]),
        "gateway_id": r.get("gateway_id"), "type": d.get("type")},
    "https-tcc": lambda d, r: {**_named(_LOGIN, device_keys.tcc_credentials(r["auth_env"])),
                               "gateway_id": r.get("gateway_id")},
    "http-enphase": lambda d, r: {
        **_named((*_LOGIN, "cache"), gateway_keys.enphase_credentials(r["auth_env"])),
        "serial": gateway_keys.enphase_serial(register._overlay()),
        "gateway_id": d["ids"].get("gateway_id")},
    "nexia": lambda d, r: {**_named(_LOGIN, device_keys.nexia_credentials(r["auth_env"])),
                           "gateway_id": r.get("gateway_id")},
    "somfy-tahoma": lambda d, r: {"token": gateway_keys.somfy_token(r["auth_env"]),
                                  "gateway_id": d["ids"]["gateway_id"]},
    # Nothing to hand in: no credential exists for these devices.
    "tesla": lambda d, r: {},
    "bluos": lambda d, r: {},
    "pentair": lambda d, r: {},
    "integra": lambda d, r: {},
    "ring": lambda d, r: {"ring": device_keys.ring_credentials(r["auth_env"]),
                          "gateway_id": r.get("gateway_id")},
    # SmartThings addresses by its own deviceId uuid — never by MAC or IP — so the route
    # carries it as gateway_id, the same shape Ring's numeric id already uses.
    "smartthings": lambda d, r: {"smartthings": device_keys.smartthings_token(r["auth_env"]),
                                 "gateway_id": r.get("gateway_id")},
    "smarthq": lambda d, r: {
        "smarthq": device_keys.smarthq_credentials(r["auth_env"]),
        "gateway_id": r.get("gateway_id") or d["ids"].get("mac", "").replace(":", "")},
    # The route carries gateway_id and NOT device["ids"]["gateway_id"], which is null
    # here: Miele addresses by the fabrication number, which this register already
    # holds as `serial`. Naming it on the route keeps one fact with one owner — the
    # serial stays what the appliance is, the route says what the driver addresses.
    "miele": lambda d, r: {"miele": device_keys.miele_credentials(r["auth_env"]),
                           "gateway_id": r.get("gateway_id")},
    "tuya": lambda d, r: _named(("key", "gw_id", "version"), device_keys.tuya_key(r["auth_env"])),
    "sony": lambda d, r: {"psk": device_keys.sony_psk(r["auth_env"])},
    # The read needs nothing; power off needs the set's pairing token, named by the route's
    # `auth_env`, and the wake needs the set's MAC.
    "samsung": lambda d, r: {
        "token": device_keys.samsung_token(r["auth_env"]) if r.get("auth_env") else None,
        "mac": d["ids"].get("mac")},
    "eero": lambda d, r: {"token": device_keys.eero_token(r["auth_env"])},
    "rinnai": lambda d, r: _named(_LOGIN, device_keys.rinnai_credentials(r["auth_env"])),
    "thinq": lambda d, r: {"token": device_keys.thinq_token(r["auth_env"])},
    "lutron-ra2": lambda d, r: {**_named(_LOGIN, gateway_keys.lutron_credentials(r["auth_env"])),
                                "gateway_id": d["ids"]["gateway_id"]},
    # THE DAEMON IS THE NEED: `host[:port]` from the route's `auth_env`; the upsd name
    # is the route's `gateway_id`. THE COMMAND LOGIN'S LABEL, never its value: the arm reads
    # the login for a command alone, so an unset login refuses a command by name and never
    # darkens the read.
    "tcp-nut": lambda d, r: {"daemon": gateway_keys.ups_daemon(r["auth_env"]),
                             "gateway_id": r.get("gateway_id"), "command_login": r["auth_env"]},
    "tcp-nut-runtime": lambda d, r: {"daemon": gateway_keys.ups_daemon(r["auth_env"]),
                                     "gateway_id": r.get("gateway_id")},
    "telnet-wattbox": lambda d, r: _named(
        _LOGIN, gateway_keys.wattbox_credentials(r["auth_env"])),
    "telnet-wattbox-outlets": lambda d, r: _named(
        _LOGIN, gateway_keys.wattbox_credentials(r["auth_env"])),
    None: lambda d, r: {"gateway_id": d["ids"]["gateway_id"]},
}


def _wire_values(driver: dict, device: dict, route: dict) -> dict:
    """The values every call to this driver needs before the verb's own are added."""
    return _FILLS.get(driver["driver"], _FILLS[None])(device, route)


def _address(driver: dict[str, typing.Any], device: dict[str, typing.Any], route: dict[str, typing.Any]) -> str | None:
    """Where to send it. For every driver but one that is the route's own address.

    A GREE unit IS the endpoint, and its address is a DHCP lease — so the route holds
    null and the register's resolved address answers. Null there is not a blank: it
    means this device has never been seen with an address, and sending a command to
    nowhere would report a timeout as if the unit were off.
    """
    if route.get("address"):
        return route["address"]
    if driver["driver"] in gateway_keys.DAEMON_ROUTED_DRIVERS:
        # THE DAEMON IS THE ROUTE'S `auth_env` NEED: the driver reads it there,
        # and the null address is never resolved — a unit with no lease is read all the same.
        return None
    # A ROUTE WITH A NULL ADDRESS RESOLVES FROM THE REGISTER — for ANY driver, not for a
    # named few: a list of drivers is a list somebody has to remember to append to. The
    # CONDITION is the null address, which is the thing that actually means "this device IS
    # the endpoint"; the driver name never is.
    net = device.get("network") or {}
    # A NAME FIRST, the lease second. The lease still works and is kept as the
    # fallback deliberately: this estate has one resolver, and a driver that could only
    # reach a device while DNS was healthy would be a worse trade than the lease change
    # this replaces. The name is preferred because a lease MOVES silently.
    # THE NAME IS THE PREFERRED ROUTE'S ADDRESS (register._preferred_address), so on a device
    # whose preferred route goes through another reach it names THAT reach's host, such as a
    # TV's LAN route reading api.smartthings.com:8001. A name another reach's route
    # carries is not this route's endpoint; the lease answers instead.
    name = net.get("name")
    if name and not any(r.get("address") == name and r.get("reach") != route.get("reach")
                        for r in device.get("routes") or []):
        return name
    ip = net.get("ip")
    if not ip:
        raise refusals.Refused(
            "no-address",
            f"{device['name']} answers on its own address and the register has none "
            f"for it — the MikroTik lease tables are where that comes from, so this "
            f"is a device the last sweep did not see.")
    return ip
