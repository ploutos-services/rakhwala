"""The action door: one call, one device, one verb.

    POST /v1/act   {"device": "bath shade", "verb": "open"}

THE RESOLUTION WALK, which is the whole design:

    name -> device row        the register is the naming authority
         -> device_type       says whether the verb exists and what it takes
         -> routes[]          says who to go to
         -> driver.calls      turns the verb into the wire call
         -> wait `duration`   the type says how long the thing takes
         -> read `verify`     the type says which state field proves it landed

Every step can refuse, and every refusal names its reason FROM THE REGISTER:
no-such-device, no-such-verb, out-of-range, not-controllable, inventory-only. The
caller never gets "it did not work".

WHY THE DRIVER IS DATA AND THE DISPATCH IS CODE

The driver table holds verb -> method/path/query/body for every protocol. This module
renders those templates and makes the call. Adding a vendor is a row in a data file
plus, at most, a response reader — not a new endpoint and not a new service.

The one thing that cannot be data is reading a vendor's reply: PowerView answers a
successful move with {"err": 0} and a failed one with HTTP 200 and {"err": 209}, so
"did it work" is vendor knowledge, and it is written here, once, per driver.

WHAT `verify` MEANS AND WHY IT MATTERS HERE

A shade takes about 20 seconds to travel, and reads its position back only when it
stops. Returning success the moment the gateway accepts the PUT would assert a value
independently of the events that determine it. So
the door waits the type's `duration_seconds` and reads the `verify` field back, and
says `verified: true|false|null` rather than implying it.

ADMISSION IS THE PROCESS'S

The door admits an identity, never a shared secret: the identity socket verifies its peer's
uid, the entry's forwarded certificate is honoured only there, and the logic peer is admitted
as `rakhwala@<own world>`. An act is admitted to that name alone; an absent identity is refused
`not-admitted`. This door moves objects in the house.
"""

import importlib
import json
import os
import sys
import threading
import time
import typing

import adc
import bluos
import compose
import device_keys
import eero
import gateway_keys
import gree
import hue
import integra
import ledger
import lookup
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
import smarthq
import smartthings
import somfy
import sony
import tesla
import thinq
import tuya
import wattbox
import web_address
import wire

import fault_log
import request_trace

logger = fault_log.logger

# ------------------------------------------------------------------ wire rendering


def _fill(template, values):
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


# ── THE SEAM ───────────────────────────────────────────────────────
#
# Every driver call reaches its kind's wire here, handed by the owner: the reach's held session
# where the kind holds one (the wire object itself on an HTTP kind), else a wire of the kind made
# for the exchange. The owner sets the reach's recorder on the thread that runs the exchange, so
# every raw answer is kept per recording key. No caller hands a wire a timeout: each wire module
# names its own per verb class.

def _wire_module(kind):
    return importlib.import_module(WIRES[kind][1])


def _driver_module(name):
    """A driver's module, by the table alone: a name the table does not hold imports nothing."""
    if name not in DRIVER_MODULES:
        raise refusals.Refused("no-such-driver", f"no driver of this program is named {name!r}")
    return importlib.import_module(DRIVER_MODULES[name])


def wire_for(kind):
    """A wire of `kind` for one exchange, carrying the reach's recorder where the owner set one."""
    return _wire_module(kind).new(getattr(_SESSION, "recorder", None))


def wire_kind(kind):
    """A wire kind's module: its timeouts, exchange counts and declarations."""
    return _wire_module(kind)


def _members_values(driver, route, overlay):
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


def lists(driver):
    """Whether the driver row declares an account listing as its `list` verb."""
    return any(c.get("verb") == "list" for c in (driver or {}).get("calls") or [])


def lists_rows(driver):
    """A listing kind whose write needs the listing's row — the item that offers its own action
    URL by its state (nexia)."""
    return lists(driver) and (driver or {}).get("wire") == "https-nexia"


def member_reading(driver_name, members_value, key):
    """A member's reading served from its gateway's members answer, where the driver's module
    serves one (the Enphase CTs); None where it does not."""
    mod = _driver_module(driver_name)
    fn = getattr(mod, "reading_of", None)
    return (fn(members_value, key), True) if fn is not None else (None, False)


def gateway_of_members(driver_name, members_value):
    """What the gateway's own row reads from its members answer, where its driver's module counts
    it (the Hue bridge's lamps); None where it does not."""
    mod = _driver_module(driver_name)
    fn = getattr(mod, "lamps_of", None)
    return fn(members_value) if fn is not None else None


def gateway_reread(driver_name):
    """The seconds after a gateway read's last attempt before the cycle sends it again (Enphase's
    `tz`), or None where the cycle sends it every time."""
    mod = _driver_module(driver_name)
    return getattr(mod, "TZ_REREAD_SECONDS", None)


def members(route, overlay=None):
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


def _held_or_new(kind, values):
    """The reach's held wire where one is handed, else a wire made for this exchange."""
    held = values.get("session")
    return held if held is not None else wire_for(kind)


def _refuse(e):
    """A wire's verdict as the door names it — the wire's own cost carried on the refusal, so the
    owner can tell a lost session from an unanswered read."""
    cost = getattr(e, "cost", None)
    reason = cost if cost in ("session-lost", "locked-out", "token-refused", "token-wait",
                              "sign-in-floor") else "unreachable"
    r = refusals.Refused(reason, str(e))
    r.cost = cost
    r.until = getattr(e, "until", None)
    return r


def _http(verb, address, values, spec=None, driver=None):
    """The generic HTTP kind: the driver row's templated call rendered and sent on the wire."""
    try:
        url = web_address.url(driver["transport"], address, web_address.path(spec["path"], **values))
    except web_address.BadAddress as e:
        raise refusals.Refused("unreachable", str(e)) from e
    w = _held_or_new("http", values)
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
    except ValueError:
        payload = {"body": w.secrets(a.text())[:400]}
    return a.status, payload


def _gree(verb, address, values, **_):
    """The GREE kind. Its wire (`wire_udp_gree.py`) holds the cipher; the verb table stays data.

    Returns the same (status, payload) pair the HTTP kind does. The unit's own `r` becomes the
    status because it IS the verdict: a delivered UDP packet is not an accepted command."""
    key, mac = values["key"], values["mac"]
    w = _held_or_new("udp-gree", values)
    w.secrets.add(key, "{key}")
    try:
        if verb == "read":
            return 200, gree.status(w, address, key, mac)
        if verb == "set_on":
            opts = gree.power(values["on"])
        elif verb == "set_temperature":
            opts = gree.setpoint(values["fahrenheit"])
        elif verb == "set_mode":
            opts = gree.mode(values["mode"])
        elif verb == "set_fan":
            opts = gree.fan(values["speed"])
        elif verb == "set_swing":
            opts = gree.swing(values["vertical"])
        elif verb == "set_light":
            opts = gree.light(values["on"])
        elif verb == "set_turbo":
            opts = gree.turbo(values["on"])
        elif verb == "set_quiet":
            opts = gree.quiet(values["on"])
        else:
            raise refusals.Refused(
                "driver-cannot", f"the gree driver has no wire call for {verb!r}")
        r, payload = gree.command(w, address, key, mac, opts)
        return (r or 0), payload
    except gree.CannotExpress as e:
        # A value the units cannot hold is the CALLER's fault, and saying "unreachable"
        # would send them to the network to look for it.
        raise refusals.Refused("out-of-range", str(e)) from e
    except gree.WireError as e:
        raise refusals.Refused("unreachable", str(e)) from e
    except wire.WireFailure as e:
        raise _refuse(e) from e


def _lutron(verb, address, values, driver=None, **_):
    """The Lutron kind. Its wire (`wire_telnet_lutron.py`) holds the socket and the login.

    A WRITE IS ACCEPTED WHEN SENT: the processor reports nothing for a write that
    changes nothing, and the door's verify decides — a write to an id the processor does not
    hold is seen by the verify, which reads nothing for it."""
    if verb == "members":
        # ITS MEMBERS READ RIDES ANOTHER KIND: the integration report is HTTP from the
        # repeater, the row's `members_transport`.
        try:
            return 200, lutron.members(wire_for(driver.get("members_transport") or "http"),
                                       address)
        except wire.WireFailure as e:
            raise refusals.Refused("unreachable",
                                   f"Lutron processor at {address} did not answer: {e}") from e
    user, password = values["user"], values["password"]
    held = values.get("session")
    w = wire_for("telnet-lutron")
    try:
        if verb == "gateway":
            # THE PROCESSOR ROW'S THREE `?SYSTEM` READS, on the held connection.
            if held is not None:
                return 200, lutron.gateway(held)
            sysinfo = lutron.system(w, address, user, password)
            return 200, {"clock": sysinfo.get("time"), "sunset": sysinfo.get("sunset"),
                         "sunrise": sysinfo.get("sunrise")}
        oid = int(values["gateway_id"])
        if verb == "read":
            # A READ RIDES THE HELD CONNECTION: a fresh read and an act's verify open none.
            if held is not None:
                return 200, {"level": lutron.read_held(held, oid)}
            return 200, {"level": lutron.read_level(w, address, user, password, oid)}
        if verb == "set_level":
            fade = values.get("fade")
            if held is None:
                return 200, lutron.set_level(w, address, user, password, oid, values["level"],
                                             fade)
            # AN ACT OPENS ITS OWN CONNECTION; when the processor refuses that open, the write
            # rides the held one under the reach's lock. The outcome's `via` names the arm.
            try:
                return 200, dict(lutron.set_level(w, address, user, password, oid,
                                                  values["level"], fade), via="own connection")
            except wire_kind("telnet-lutron").OpenRefused:
                return 200, dict(lutron.set_level_held(held, oid, values["level"], fade),
                                 via="held connection")
        if verb in lutron.RAMPS:
            # RAISE, LOWER, STOP: the same two arms as set_level.
            if held is None:
                return 200, lutron.ramp(w, address, user, password, oid, verb)
            try:
                return 200, dict(lutron.ramp(w, address, user, password, oid, verb),
                                 via="own connection")
            except wire_kind("telnet-lutron").OpenRefused:
                return 200, dict(lutron.ramp_held(held, oid, verb), via="held connection")
        raise refusals.Refused(
            "driver-cannot", f"the lutron-ra2 driver has no wire call for {verb!r}")
    except lutron.CannotExpress as e:
        raise refusals.Refused("out-of-range", str(e)) from e
    except lutron.WireError as e:
        raise refusals.Refused("unreachable", str(e)) from e
    except wire.WireFailure as e:
        raise _refuse(e) from e


def _tuya(verb, address, values, **_):
    """The Tuya kind. Its wire (`wire_tcp_tuya.py`) holds the frame and the cipher. An act is
    one exchange: the ack carries no state and the door's verify is the read-back."""
    key, gw, version = values["key"], values["gw_id"], values.get("version") or "3.3"
    w = _held_or_new("tcp-tuya", values)
    w.secrets.add(key, "{key}")
    try:
        if verb == "read":
            return 200, tuya.status(w, address, key, gw, version=version)
        if verb == "set_on":
            return 200, tuya.set_dp(w, address, key, gw, 1, bool(values["on"]), version=version)
        if verb == "set_temperature":
            return 200, tuya.set_temperature_f(w, address, key, gw, values["fahrenheit"],
                                               version=version)
        if verb == "set_heater":
            return 200, tuya.set_heater(w, address, key, gw, bool(values["on"]), version=version)
        raise refusals.Refused("driver-cannot", f"the tuya driver has no wire call for {verb!r}")
    except tuya.CannotExpress as e:
        raise refusals.Refused("out-of-range", str(e)) from e
    except tuya.WireError as e:
        raise refusals.Refused("unreachable", str(e)) from e
    except wire_kind("tcp-tuya").ConnectFailed as e:
        # NOTHING WAS SENT: the connect failed, so a caller may send again without
        # sending twice — named apart from `unreachable`, which the wire raises after the send.
        raise refusals.Refused("connect-failed", str(e)) from e
    except wire.WireFailure as e:
        raise _refuse(e) from e


def _ups_daemon(values):
    """(host, port) of the daemon a UPS route's `auth_env` need names — `host[:port]`."""
    host, _sep, port = (values.get("daemon") or "").partition(":")
    return host, (int(port) if port.isdigit() else None)


def _nut(verb, address, values, **_):
    """The NUT kind (`wire_tcp_nut.py`): the upsd for each home's UPS, a connection per exchange.
    The route's address is null — the daemon is the `auth_env` need — and its `gateway_id` is the
    upsd name. A command is an instant command under the login the route's label names,
    read here for a command alone."""
    host, port = _ups_daemon(values)
    w = _held_or_new("tcp-nut", values)
    try:
        if verb == "read":
            return 200, nut.read(w, host, port, values["gateway_id"])
        if verb in nut.COMMANDS:
            user, password = gateway_keys.nut_command_credentials(values.get("command_login"))
            return 200, nut.instcmd(w, host, port, values["gateway_id"], user, password, verb)
        raise refusals.Refused("driver-cannot", f"the tcp-nut driver has no wire call for {verb!r}")
    except nut.CommandRefused as e:
        raise refusals.Refused("device-declined", str(e)) from e
    except wire.WireFailure as e:
        raise _refuse(e) from e


def _wattbox(verb, address, values, driver=None, **_):
    """The WattBox kind (`wire_telnet_wattbox.py`): the box's own telnet, one session at a time; its
    address is the route's own host, its login the route's `auth_env`. Two driver rows ride
    it: `telnet-wattbox` reads the UPS behind the box, `telnet-wattbox-outlets` reads and commands
    the box's own outlets."""
    w = _held_or_new("telnet-wattbox", values)
    outlets = (driver or {}).get("driver") == "telnet-wattbox-outlets"
    try:
        if verb == "read":
            if outlets:
                return 200, wattbox.read_outlets(w, address, values["user"], values["password"])
            return 200, wattbox.read(w, address, values["user"], values["password"])
        if outlets and verb in wattbox.OUTLET_ACTIONS:
            return 200, wattbox.outlet_set(w, address, values["user"], values["password"], verb,
                                           values.get("outlet"))
        raise refusals.Refused("driver-cannot",
                               f"the {(driver or {}).get('driver') or 'telnet-wattbox'} driver has "
                               f"no wire call for {verb!r}")
    except wattbox.CannotExpress as e:
        raise refusals.Refused("out-of-range", str(e)) from e
    except wattbox.BoxRefused as e:
        raise refusals.Refused("device-declined", str(e)) from e
    except wire.WireFailure as e:
        raise _refuse(e) from e


def _adc(verb, address, values, **_):
    """The alarm.com kind: a library-held session (`wire_adc.py`); the panel is the only way in.

    THE ONLY PHYSICAL-ACCESS VERB IN THIS DOOR. The policy that decides WHEN a garage may open
    lives in the caller (for example, on what the panel reports), not here —
    a driver's job is to reach the device, not to hold a rule somebody could bypass by calling
    the driver directly."""
    w = wire_kind("adc")
    door = values["gateway_id"]
    kind = values.get("type")
    held = values.get("session")
    try:
        if held is not None:
            # IN THE OWNER NO READ SIGNS IN: the held controller serves the
            # partition, the sensors and the doors, refreshed by the reach's confirmation read; a
            # command is one exchange on the reach's loop.
            c = held.owner.controller
            if verb == "read" and kind == "alarm-partition":
                return 200, held.call(adc.partition_of, c)
            if verb == "read" and kind == "sensor":
                return 200, held.call(adc.sensor_of, c, door)
            if verb == "read":
                return 200, held.call(adc.door_of, c, door)
            if verb in ("open", "close"):
                return 200, adc.command(held, door, verb)
            if verb in adc.PARTITION_VERBS:
                # The house's one partition; the options
                # are the arm verbs' booleans, as the type declares them.
                return 200, adc.arm(held, verb, {n: values[n] for n in adc.ARM_OPTIONS
                                                 if n in values})
            raise refusals.Refused("driver-cannot",
                                   f"the adc driver has no wire call for {verb!r}")
        # NO PROCESS BUT THE OWNER SIGNS IN: the per-call arm left with `arrive`
        # and the walk, so a read or a command with no held session is the reach not yet held.
        raise refusals.Refused("unreachable", "the cloud:alarm.com reach holds no session yet — "
                                              "the owner's loop has not signed in")
    except adc.OutOfRange as e:
        raise refusals.Refused("out-of-range", str(e)) from e
    except adc.Armed as e:
        raise refusals.Refused("precondition-unmet", str(e)) from e
    except adc.CannotExpress as e:
        if "partition" in str(e):
            raise refusals.Refused("unknown-precondition", str(e)) from e
        raise refusals.Refused("out-of-range", str(e)) from e
    except w.WireError as e:
        raise refusals.Refused("unreachable", str(e)) from e


def _nexia(verb, address, values, **_):
    """The only CLOUD transport for one home's heating and cooling. HELD: the reach's
    session is the wire carrying the sign-in's identity headers; a process that holds no reach
    signs in per call."""
    try:
        w = values.get("session") or nexia.session(wire_for("https-nexia"), values["user"],
                                                   values["password"])
        if verb == "list":
            # THE ACCOUNT LISTING: the session request and one per house, serving every
            # thermostat on the reach. The cycle's one exchange; an act's, at the write class.
            items = nexia.thermostats(w, values.get("class") or "read")
            return 200, {"readings": {str(t.get("id")): nexia.state_of(t) for t in items},
                         "rows": {str(t.get("id")): t for t in items},
                         "houses": nexia.houses_of(items)}
        wanted = int(values["gateway_id"])
        item = (values.get("row") if values.get("row") is not None
                else next((t for t in nexia.thermostats(w) if t.get("id") == wanted), None))
        if item is None:
            raise refusals.Refused(
                "no-such-device",
                f"the Nexia account has no thermostat with id {wanted}. The id is the "
                f"vendor's own and changes if the device is removed and re-enrolled.")
        if verb == "read":
            return 200, nexia.state_of(item)
        if verb == "set_mode":
            # THE DRIVER IS HANDED THE LISTING'S ROW: it lists nothing of its own.
            return 200, nexia.set_mode(w, item, nexia.to_wire_mode(values["mode"]))
        if verb == "set_and_hold":
            return 200, nexia.set_and_hold(w, item, values["temperature"])
        if verb == "release":
            return 200, nexia.release(w, item)
        if verb == "set_fan":
            return 200, nexia.set_fan(w, item, values["mode"])
        raise refusals.Refused("driver-cannot",
                               f"the nexia driver has no wire call for {verb!r}")
    except nexia.Refusal as e:
        raise refusals.Refused(e.reason, str(e)) from e
    except nexia.CannotExpress as e:
        raise refusals.Refused("out-of-range", str(e)) from e
    except nexia.WireError as e:
        raise refusals.Refused("unreachable", str(e)) from e
    except wire.WireFailure as e:
        raise _refuse(e) from e


def _miele_token(w, values, cause=None):
    client_id, client_secret, seed, cache = values["miele"]
    return miele.access_token(w, client_id, client_secret, seed, cache, cause)


def _miele(verb, address, values, **_):
    """Miele's third-party cloud — see api/miele.py. HELD: the session is the wire with its
    bearer. A write answers its status and body, 4xx and 5xx included: the miele
    acceptance arm reads them, and the door's verify decides."""
    device_id = str(values.get("gateway_id"))
    try:
        held = values.get("session")
        w = held if held is not None else wire_for("https-miele")
        token = held.bearer if held is not None else _miele_token(w, values)
        if verb == "list":
            # THE ACCOUNT LISTING: one request, serving every appliance on the reach.
            return 200, {"readings": {k: miele.state_of(v)
                                      for k, v in (miele.devices(w, token) or {}).items()}}
        if verb == "read":
            devices = miele.devices(w, token)
            found = devices.get(device_id)
            if found is None:
                raise refusals.Refused(
                    "no-such-device",
                    f"the Miele account has no appliance with id {device_id!r}. It knows "
                    + (", ".join(sorted(devices)) or "none") + ". The id is the fabrication "
                    "number and it does not change, so this means the appliance was removed "
                    "from the account rather than renumbered.")
            return 200, miele.state_of(found)
        if verb == "set_on":
            status, body = miele.set_power(w, token, device_id, bool(values["on"]))
            return status, {"body": body}
        if verb == "set_light":
            status, body = miele.set_light(w, token, device_id, bool(values["light"]))
            return status, {"body": body}
        if verb == "start_program":
            status, body = miele.start_program(w, token, device_id, values["program"])
            return status, {"body": body}
        raise refusals.Refused("driver-cannot",
                               f"the miele driver has no wire call for {verb!r}")
    except miele.TokenLost as e:
        # Its own refusal reason on purpose. Every other failure here is something a retry
        # or a human can fix; this one has destroyed the only machine-usable credential,
        # and reporting it as `unreachable` would send somebody to look at the network.
        raise refusals.Refused("credential-lost", str(e)) from e
    except miele.CannotExpress as e:
        raise refusals.Refused("out-of-range", str(e)) from e
    except miele.WireError as e:
        raise refusals.Refused("unreachable", str(e)) from e
    except wire.WireFailure as e:
        raise _refuse(e) from e


def _ring(verb, address, values, **_):
    """Ring's cloud: the listing, and the chime and doorbell writes of
    design/rakhwala-every-command.md section 3 (api/ring.py)."""
    seed, cache = values["ring"]
    try:
        held = values.get("session")
        w = held if held is not None else wire_for("https-ring")
        if verb == "list":
            # THE ACCOUNT LISTING: one request, serving every device on the reach.
            token = held.bearer if held is not None else ring.access_token(w, seed, cache)
            return 200, {"readings": {str(d["id"]): ring.reading_of(d)
                                      for d in ring.devices(w, token)}}
        if verb == "read":
            token = held.bearer if held is not None else ring.access_token(w, seed, cache)
            return 200, ring.read(w, token, values["gateway_id"])
        writes = {"set_volume": (ring.set_volume, "volume"),
                  "test_sound": (ring.test_sound, "kind"),
                  "set_motion_detection": (ring.set_motion_detection, "enabled")}
        if verb in writes:
            fn, param = writes[verb]
            token = held.bearer if held is not None else ring.access_token(w, seed, cache)
            return 200, fn(w, token, values["gateway_id"], values[param])
        raise refusals.Refused(
            "driver-cannot",
            f"the ring driver has no wire call for {verb!r}. It reads, sets a chime's volume, "
            f"plays its test sound and turns a doorbell's motion detection on or off. Ring's "
            f"location modes are not built: no endpoint for them could be confirmed.")
    except ring.OutOfRange as e:
        raise refusals.Refused("out-of-range", str(e)) from e
    except ring.DeviceCannot as e:
        raise refusals.Refused("driver-cannot", str(e)) from e
    except ring.TokenLost as e:
        raise refusals.Refused("credential-lost", str(e)) from e
    except ring.CannotExpress as e:
        raise refusals.Refused("no-such-device", str(e)) from e
    except ring.WireError as e:
        raise refusals.Refused("unreachable", str(e)) from e
    except wire.WireFailure as e:
        raise _refuse(e) from e


def _bluos(verb, address, values, **_):
    """BluOS players. No credential exists — the vendor serves port 11000 to the LAN."""
    w = _held_or_new("http-bluos", values)
    try:
        if verb == "read":
            return 200, bluos.read(w, address)
        if verb == "identity":
            return 200, bluos.identity(w, address)
        if verb == "set_volume":
            return 200, bluos.set_volume(w, address, values["volume"])
        if verb == "play":
            return 200, bluos.play(w, address)
        if verb == "pause":
            return 200, bluos.pause(w, address)
        if verb == "stop":
            return 200, bluos.stop(w, address)
        if verb == "skip":
            return 200, bluos.skip(w, address)
        if verb == "back":
            return 200, bluos.back(w, address)
        if verb == "set_mute":
            return 200, bluos.set_mute(w, address, values["muted"])
        if verb == "preset":
            return 200, bluos.preset(w, address, values["id"])
        raise refusals.Refused(
            "driver-cannot",
            f"the bluos driver has no wire call for {verb!r}. It reads, sets volume and mute, "
            f"plays, pauses, stops, skips, goes back and loads a preset; input selection exists "
            f"on the wire and is NOT built.")
    except bluos.CannotExpress as e:
        raise refusals.Refused("out-of-range", str(e)) from e
    except bluos.Declined as e:
        raise refusals.Refused("device-declined", str(e)) from e
    except bluos.WireError as e:
        raise refusals.Refused("unreachable", str(e)) from e
    except wire.WireFailure as e:
        raise _refuse(e) from e


def _smartthings(verb, address, values, **_):
    """Samsung's cloud — the door the phone app actually uses.

    READ ONLY FOR NOW, and the reason is a measurement rather than caution: the only command
    tried against this estate's sets, `setVolume`, was REFUSED by the television with
    ConflictError because its audio is routed out over HDMI. A verb this register claims is a
    verb somebody proved.
    """
    # THE CREDENTIAL IS PASSED THROUGH AS A TUPLE AND NEVER LANDS IN A LOCAL NAME HERE. The
    # push hook reads any `<name> = <value>` line whose name looks like a
    # credential and refuses the push, and it is right to fail closed on that shape.
    # register.smartthings_token() returns (seed, cache path, client id, client secret) and
    # smartthings.access_token() takes them positionally.
    try:
        if verb == "read":
            held = values.get("session")
            w = held if held is not None else wire_for("https-smartthings")
            return 200, smartthings.read(
                w, values["gateway_id"],
                held.bearer if held is not None
                else smartthings.access_token(w, *values["smartthings"]))
        raise refusals.Refused(
            "driver-cannot",
            f"the smartthings driver has no wire call for {verb!r}. It reads. The cloud does "
            f"carry commands — power, input, volume, playback — and none is declared here "
            f"because none has been proven on these devices: setVolume came back "
            f"ConflictError on the television.")
    except smartthings.TokenLost as e:
        raise refusals.Refused("credential-lost", str(e)) from e
    except smartthings.NotAuthorised as e:
        # NOT `unreachable`. The device is fine and the credential is dead, and reporting the
        # first as the second sends somebody to look at a television.
        raise refusals.Refused("credential-lost", str(e)) from e
    except smartthings.Refused as e:
        raise refusals.Refused("device-declined", str(e)) from e
    except smartthings.WireError as e:
        raise refusals.Refused("unreachable", str(e)) from e
    except wire.WireFailure as e:
        raise _refuse(e) from e


def _samsung(verb, address, values, **_):
    """Samsung Tizen sets. No credential exists for
    the READ — the vendor serves 8001 to the LAN. Power off needs the pairing token the set issued
    on its on-screen prompt; the wire substitutes it in every refusal. An act is the write and the
    door's read-back: the ack carries no state."""
    token = values.get("token")
    w = _held_or_new("http-samsung", values)
    if token:
        w.secrets.add(token, "{samsung_token}")
    try:
        if verb == "read":
            return 200, samsung.read(w, address)
        if verb == "set_on":
            return 200, samsung.set_on(w, address, token, values.get("mac"), bool(values["on"]))
        if verb == "play":
            return 200, samsung.play(w, address, values.get("video"))
        if verb in samsung.VERB_KEYS:
            return 200, samsung.remote(w, address, token, verb)
        if verb == "key":
            return 200, samsung.key(w, address, token, values.get("button"))
        raise refusals.Refused("driver-cannot", f"the samsung driver has no wire call for {verb!r}")
    except samsung.CannotExpress as e:
        raise refusals.Refused("out-of-range", str(e)) from e
    except samsung.Declined as e:
        raise refusals.Refused("device-declined", str(e)) from e
    except samsung.WireError as e:
        raise refusals.Refused("unreachable", str(e)) from e
    except wire.WireFailure as e:
        raise _refuse(e) from e


def _sony(verb, address, values, **_):
    """Sony BRAVIA sets over Sony IP control. The set's
    pre-shared key travels in a header; the wire substitutes it in every refusal and recording. An
    act is the write and the door's read-back: the ack carries no state."""
    psk = values["psk"]
    w = _held_or_new("http-sony", values)
    w.secrets.add(psk, "{psk}")
    try:
        if verb == "read":
            return 200, sony.read(w, address, psk)
        if verb == "set_on":
            return 200, sony.set_on(w, address, psk, bool(values["on"]))
        if verb == "set_volume":
            return 200, sony.set_volume(w, address, psk, values.get("volume"))
        if verb == "set_mute":
            return 200, sony.set_mute(w, address, psk, values.get("muted"))
        if verb == "set_input":
            return 200, sony.set_input(w, address, psk, values.get("input"))
        if verb in sony.VERB_KEYS:
            return 200, sony.remote(w, address, psk, verb)
        if verb == "key":
            return 200, sony.key(w, address, psk, values.get("button"))
        if verb == "select_device":
            return 200, sony.select_device(w, address, psk, values.get("name"))
        if verb == "open_app":
            return 200, sony.open_app(w, address, psk, values.get("app"))
        if verb == "close_apps":
            return 200, sony.close_apps(w, address, psk)
        if verb == "enter_text":
            return 200, sony.enter_text(w, address, psk, values.get("text"))
        if verb == "set_picture":
            return 200, sony.set_picture(w, address, psk, values.get("setting"), values.get("value"))
        if verb == "set_sound":
            return 200, sony.set_sound(w, address, psk, values.get("setting"), values.get("value"))
        if verb == "set_power_saving":
            return 200, sony.set_power_saving(w, address, psk, values.get("mode"))
        if verb == "set_led":
            return 200, sony.set_led(w, address, psk, values.get("on"))
        if verb == "restart":
            return 200, sony.restart(w, address, psk)
        raise refusals.Refused("driver-cannot", f"the sony driver has no wire call for {verb!r}")
    except sony.CannotExpress as e:
        raise refusals.Refused("out-of-range", str(e)) from e
    except sony.Declined as e:
        raise refusals.Refused("device-declined", str(e)) from e
    except sony.WireError as e:
        raise refusals.Refused("unreachable", str(e)) from e
    except wire.WireFailure as e:
        raise _refuse(e) from e


def _integra(verb, address, values, **_):
    """Integra and Onkyo receivers over eISCP. No credential exists: the receiver commands for the LAN."""
    w = _held_or_new("tcp-eiscp", values)
    try:
        if verb == "read":
            return 200, integra.read(w, address)
        if verb == "set_on":
            return 200, integra.set_on(w, address, bool(values["on"]))
        if verb == "set_volume":
            return 200, integra.set_volume(w, address, values.get("volume"))
        if verb in ("volume_up", "volume_down"):
            return 200, integra.step_volume(w, address, verb == "volume_up")
        if verb == "set_mute":
            return 200, integra.set_mute(w, address, values.get("muted"))
        if verb == "set_input":
            return 200, integra.set_input(w, address, values.get("input"))
        if verb == "set_sound_mode":
            return 200, integra.set_sound_mode(w, address, values.get("mode"))
        if verb == "set_subwoofer":
            return 200, integra.set_subwoofer(w, address, values.get("level"))
        if verb == "set_display_light":
            return 200, integra.set_display_light(w, address, values.get("light"))
        if verb == "set_sleep":
            return 200, integra.set_sleep(w, address, values.get("minutes"))
        if verb == "key":
            return 200, integra.key(w, address, values.get("button"))
        raise refusals.Refused("driver-cannot", f"the integra driver has no wire call for {verb!r}")
    except integra.CannotExpress as e:
        raise refusals.Refused("out-of-range", str(e)) from e
    except integra.Declined as e:
        raise refusals.Refused("device-declined", str(e)) from e
    except integra.WireError as e:
        raise refusals.Refused("unreachable", str(e)) from e
    except wire.WireFailure as e:
        raise _refuse(e) from e


def _eero(verb, address, values, **_):
    """eero mesh units through the eero cloud. The session
    token travels in a cookie; the wire substitutes it in every refusal and recording. A restart's
    201 carries no state, so the door reads back; a pause reads its own client back."""
    token = values["token"]  # pragma: allowlist secret
    w = _held_or_new("https-eero", values)
    w.secrets.add(token, "{eero_token}")
    try:
        if verb == "read":
            return 200, eero.read(w, address, token)
        if verb == "restart":
            return 200, eero.restart(w, address, token)
        if verb in ("pause", "resume"):
            return 200, eero.set_paused(w, address, token, values.get("client"), verb == "pause")
        if verb == "set_led":
            return 200, eero.set_led(w, address, token, bool(values["on"]))
        if verb == "set_guest_network":
            return 200, eero.set_guest_network(w, address, token, bool(values["on"]))
        raise refusals.Refused("driver-cannot", f"the eero driver has no wire call for {verb!r}")
    except eero.SessionLost as e:
        raise refusals.Refused("session-lost", str(e)) from e
    except eero.WireError as e:
        raise refusals.Refused("unreachable", str(e)) from e
    except wire.WireFailure as e:
        raise _refuse(e) from e


def _rinnai(verb, address, values, **_):
    """The Rinnai water heater through Control-R (api/rinnai.py, after aiorinnai). HELD
: the reach's session is the wire carrying the Cognito id token; a process that
    holds no reach signs in per call."""
    try:
        w = values.get("session") or rinnai.session(wire_for("https-rinnai"), values["user"],
                                                    values["password"])
        if verb == "read":
            return 200, rinnai.read(w, address)
        if verb == "set_temperature":
            return 200, rinnai.set_temperature(w, address, values["fahrenheit"])
        if verb == "start_recirculation":
            return 200, rinnai.start_recirculation(w, address, values["minutes"])
        if verb == "stop_recirculation":
            return 200, rinnai.stop_recirculation(w, address)
        if verb == "set_vacation":
            return 200, rinnai.set_vacation(w, address, values["on"])
        if verb == "set_heater":
            return 200, rinnai.set_heater(w, address, values["on"])
        raise refusals.Refused("driver-cannot", f"the rinnai driver has no wire call for {verb!r}")
    except rinnai.CannotExpress as e:
        raise refusals.Refused("out-of-range", str(e)) from e
    except rinnai.WireError as e:
        raise refusals.Refused("unreachable", str(e)) from e
    except wire.WireFailure as e:
        raise _refuse(e) from e


def _thinq(verb, address, values, **_):
    """The LG washer and dryer through ThinQ Connect (api/thinq.py, after pythinqconnect). The
    personal access token is the bearer and does not rotate; a write reads the machine's profile
    and sends only an operation it offers."""
    token = values["token"]  # pragma: allowlist secret
    w = _held_or_new("https-thinq", values)
    w.secrets.add(token, "{thinq_token}")
    try:
        if verb == "read":
            return 200, thinq.read(w, address, token)
        if verb in thinq.OPERATIONS:
            return 200, thinq.operate(w, address, token, verb)
        raise refusals.Refused("driver-cannot", f"the thinq driver has no wire call for {verb!r}")
    except thinq.CannotExpress as e:
        raise refusals.Refused("out-of-range", str(e)) from e
    except thinq.SessionLost as e:
        raise refusals.Refused("session-lost", str(e)) from e
    except thinq.WireError as e:
        raise refusals.Refused("unreachable", str(e)) from e
    except wire.WireFailure as e:
        raise _refuse(e) from e


def _tesla(verb, address, values, **_):
    """The Wall Connector's local API. READ ONLY because the hardware has no write.

    No credentials are fetched here and none exist: the unit serves JSON on port 80 to
    anything on its LAN. That is Tesla's design, and a driver that pretended to hold a
    secret for it would be inventing one.
    """
    w = _held_or_new("http-tesla", values)
    try:
        if verb == "read":
            return 200, tesla.read(w, address)
        if verb == "identity":
            return 200, tesla.identity(w, address)
        raise refusals.Refused(
            "driver-cannot",
            f"the tesla driver has no wire call for {verb!r}, and it is the HARDWARE that "
            f"has none: the Wall Connector's local API exposes vitals, lifetime and version "
            f"and nothing that writes. Charging is commanded through the CAR — the charger "
            f"is a meter and a relay the vehicle negotiates with.")
    except tesla.CannotExpress as e:
        raise refusals.Refused("out-of-range", str(e)) from e
    except tesla.WireError as e:
        raise refusals.Refused("unreachable", str(e)) from e
    except wire.WireFailure as e:
        raise _refuse(e) from e


def _pentair(verb, address, values, **_):
    """The pool controller's ScreenLogic protocol — the first BINARY transport in this door.

    No credential is fetched and none exists: the sixteen-byte password field is not checked
    on a local connection; see api/pentair.py. A write with a field to read
    back returns what the status read after it says, as `reads`.
    """
    if verb not in ("read", "identity", "set_circuit", "set_heat_temp", "set_heat_mode",
                    "set_color_lights"):
        raise refusals.Refused("driver-cannot",
                               f"the pentair driver has no wire call for {verb!r}")
    held = values.get("session")
    s = held if held is not None else _wire_module("tcp-screenlogic").connect(
        address, getattr(_SESSION, "recorder", None))
    try:
        if verb == "read":
            return 200, pentair.read_on(s)
        if verb == "identity":
            # THE ADAPTER'S VERSION RIDES THE HELD CONNECTION: the reach stays
            # the single connection.
            v = pentair.version_on(s)
            return 200, {
                # The adapter's model IS its firmware text — the only identity its wire gives.
                "model": v.get("firmware"), "serial": None, "firmware": v.get("firmware"),
                "source": f"ScreenLogic version at {address}",
                "serial_note": "the ScreenLogic adapter answers with firmware and its own MAC; "
                               "it carries no serial on the wire."}
        if verb == "set_circuit":
            return 200, pentair.set_circuit(s, values["circuit"], bool(values["on"]))
        if verb == "set_heat_temp":
            return 200, pentair.set_heat_temp(s, values["body"], values["temperature_f"])
        if verb == "set_heat_mode":
            return 200, pentair.set_heat_mode(s, values["body"], values["mode"])
        return 200, pentair.set_color_lights(s, values["mode"])
    except pentair.CannotExpress as e:
        raise refusals.Refused("out-of-range", str(e)) from e
    except s.Refused as e:
        if verb in READ_VERBS:
            raise
        # The controller's bad-parameter answer to a write: it declined what was sent.
        raise refusals.Refused("device-declined", str(e)) from e
    except pentair.WireError as e:
        raise refusals.Refused("unreachable", str(e)) from e
    except wire.WireFailure as e:
        raise _refuse(e) from e
    finally:
        if held is None:
            s.close()


def _smarthq(verb, address, values, **_):
    """GE SmartHQ — the Monogram oven; see api/smarthq.py. Each write is one ERD POST whose
    answer carries no state; the door reads back.

    HELD: the session is the wire signed in through GE's form flow; a process that
    holds no reach signs in per call, behind the gate the sign-in carries.
    """
    user, password = values["smarthq"]
    gid = values["gateway_id"]
    if verb not in ("read", "set_cook", "oven_off", "set_light"):
        raise refusals.Refused("driver-cannot",
                               f"the smarthq driver has no wire call for {verb!r}")
    try:
        w = values.get("session") or smarthq.session(wire_for("https-smarthq"), user, password)
        if verb == "read":
            return 200, smarthq.read(w, gid)
        if verb == "set_cook":
            return smarthq.set_cook(w, gid, values["mode"], values.get("temperature_f"))
        if verb == "oven_off":
            return smarthq.oven_off(w, gid)
        return smarthq.set_light(w, gid, bool(values["on"]))
    except smarthq.RemoteDisabled as e:
        raise refusals.Refused("precondition-unmet", str(e)) from e
    except smarthq.OutOfRange as e:
        raise refusals.Refused("out-of-range", str(e)) from e
    except smarthq.CannotExpress as e:
        raise refusals.Refused("no-such-device", str(e)) from e
    except smarthq.WireError as e:
        raise refusals.Refused("unreachable", str(e)) from e
    except wire.WireFailure as e:
        raise _refuse(e) from e


def _somfy(verb, address, values, **_):
    """The TaHoma transport. One-way radio underneath — see api/somfy.py.

    `read` returns None rather than an empty dict on purpose: the type declares no state
    fields, and answering {} would look like "asked and found nothing" where the truth is
    "this device cannot be asked".
    """
    held = values.get("session")
    w = held if held is not None else wire_for("https-tahoma")
    token = held.bearer if held is not None else values["token"]
    w.secrets.add(token, "{token}")
    try:
        if verb == "members":
            return 200, {"devices": somfy.devices(w, address, token)}
        url = values["gateway_id"]
        if verb == "read":
            return 200, None
        if verb == "exec":
            somfy.execute(w, address, token, url, values["command"])
            return 200, {"queued": values["command"]}
        raise refusals.Refused(
            "driver-cannot", f"the somfy-tahoma driver has no wire call for {verb!r}")
    except somfy.CannotExpress as e:
        raise refusals.Refused("out-of-range", str(e)) from e
    except somfy.WireError as e:
        raise refusals.Refused("unreachable", str(e)) from e
    except wire.WireFailure as e:
        raise _refuse(e) from e


def _tcc(verb, address, values, **_):
    """Total Connect Comfort — the thermostats' portal, on its kind's wire.

    HELD: the reach's session is a client on the kind's wire — its cookie jar, its re-login arm,
    its sign-in floor. A thermostat is read by the route's `gateway_id`, the portal's device id:
    one `raw`, and no account listing on the owner's cycle or act. THE ACT ARM: the three
    writes go through the driver, the mode and the bound taken from the door's `requires` read
    of the device (`reading`), and the driver opens no read of its own."""
    import tcc
    held = values.get("session")
    c = held if held is not None else tcc.TCC(values["user"], values["password"],
                                              wire_for("https-tcc"))
    try:
        if verb == "read":
            return 200, tcc.fields(c, values["gateway_id"])
        if verb in ("set_and_hold", "release", "set_mode", "set_fan"):
            return 200, tcc.act(c, verb, values["gateway_id"], values.get(_DOOR_READING), values)
        raise refusals.Refused(
            "driver-cannot", f"the https-tcc driver has no wire call for {verb!r}")
    except tcc.Refusal as e:
        raise refusals.Refused(e.reason, str(e)) from e
    except tcc.CannotExpress as e:
        raise refusals.Refused("out-of-range", str(e)) from e
    except tcc.WireError as e:
        raise refusals.Refused("unreachable", str(e)) from e
    except wire.WireFailure as e:
        raise _refuse(e) from e


def _enphase(verb, address, values, **_):
    """The Enphase IQ Gateway, on its kind's wire: the members read (the CTs),
    the gateway row's own read (`tz` from /home.json), its identity, and a CT's read — which IS one
    members read, served from its answer."""
    import enphase
    held = values.get("session")
    try:
        w = held if held is not None else _sign_in_enphase(values)
        if verb == "members":
            return 200, {"cts": enphase.members(w, address)}
        if verb == "gateway":
            return 200, enphase.gateway(w, address)
        if verb == "identity":
            seen = enphase.info_serial(w, address)
            return 200, {"serial": seen, "model": None, "firmware": None,
                         "source": f"GET {address}/info.xml"}
        if verb == "read":
            got = enphase.reading_of({"cts": enphase.members(w, address)},
                                     f"enphase:{values['gateway_id']}")
            if got is None:
                return 0, {"why": f"the gateway reports no live CT {values['gateway_id']}"}
            return 200, got
        raise refusals.Refused("driver-cannot",
                               f"the http-enphase driver has no wire call for {verb!r}: it reads")
    except enphase.NotConfigured as e:
        raise refusals.NotConfigured(str(e)) from e
    except wire.WireFailure as e:
        raise _refuse(e) from e


# ── THE HELD SESSION ──────────────────────────────────────────────────
#
# A reach whose driver row declares `session: held` holds the object its driver's sign-in arm
# returns, in the reach's loop, handed to every call of the reach until a re-login replaces it.
# On an HTTP kind that object is the kind's wire itself, carrying its cookies, its headers and
# its bearer. The sign-in arms are below, one per wire; a counting stub and the suite count
# them at SIGN_IN. A process that holds no reach is handed no session, and each wire signs in
# per call.


def _bearer_session(w, token, cache_path, cache_read, cache_write):
    """An HTTP kind's wire as a held token session: its bearer, its clock from the cache, and —
    where a bypass minted the token — the mark cleared at the first read answered with it."""
    w.bearer = token
    try:
        state = cache_read(cache_path) or {}
    except Exception:
        logger.exception("act: bearer_session")
        state = {}
    w.expires_at = state.get("expires_at") or None
    if state.get("bypass"):
        def clear():
            cur = cache_read(cache_path) or {}
            if cur.get("bypass") and cur.get("access_token") == token:
                cache_write(cache_path, dict(cur, bypass=False))
        w.on_answered = clear
    return w


def _sign_in_nexia(values):
    return nexia.session(wire_for("https-nexia"), values["user"], values["password"])


def _sign_in_rinnai(values):
    return rinnai.session(wire_for("https-rinnai"), values["user"], values["password"])


def _sign_in_tcc(values):
    """The portal's client on its wire. Nothing is sent here: the first read that lands on the
    sign-in page signs in through the wire's arm, under the floor."""
    import tcc
    return tcc.TCC(values["user"], values["password"], wire_for("https-tcc"))


# THE TOKEN KINDS' SIGN-IN AFTER A LOST SESSION REFRESHES PAST THE CACHE: the owner's drop
# carries its cause to the reach, which hands it here as `cause`; a first sign-in serves the cache.
def _sign_in_miele(values):
    w = wire_for("https-miele")
    return _bearer_session(w, _miele_token(w, values, values.get("cause")), values["miele"][3],
                           miele._cache_read, miele._cache_write)


def _sign_in_ring(values):
    seed, cache = values["ring"]
    w = wire_for("https-ring")
    return _bearer_session(w, ring.access_token(w, seed, cache, values.get("cause")), cache,
                           ring._cache_read, ring._cache_write)


def _sign_in_smartthings(values):
    w = wire_for("https-smartthings")
    seed, cache, *client = values["smartthings"]
    bearer = smartthings.access_token(w, seed, cache, client[0], client[1], cause=values.get("cause"))
    return _bearer_session(w, bearer, cache, smartthings._cache_read, smartthings._cache_write)


def _sign_in_smarthq(values):
    return smarthq.session(wire_for("https-smarthq"), *values["smarthq"])


def _sign_in_somfy(values):
    w = wire_for("https-tahoma")
    w.bearer = values["token"]
    w.secrets.add(values["token"], "{token}")
    return w


def _sign_in_pentair(values):
    return _wire_module("tcp-screenlogic").connect(values["address"],
                                                   getattr(_SESSION, "recorder", None))


def _sign_in_enphase(values):
    """The reach's one Enphase client: the mint under the bound, and the wire's re-login arm — a
    gateway 401 re-mints with the cache bypassed, once per refused token."""
    import enphase
    w = wire_for("http-enphase")
    mint = (values["address"], values["user"], values["password"], values["serial"],
            values.get("cache"))
    enphase.mint(w, *mint, cause=values.get("cause"))
    w.relogin = lambda: enphase.mint(w, *mint, cause="session-lost")
    return w


def _sign_in_lutron(values):
    """THE REACH'S HELD CONNECTION: logged in, monitoring enabled and graded, its reader
    thread started."""
    return wire_for("telnet-lutron").hold(values["address"], values["user"], values["password"])


def _sign_in_adc(values):
    # THE OWNER'S ONE HOLDER OF `cloud:alarm.com`: one session, one
    # controller, its keep-alive and its stream, on the reach's own loop. The mint's mailbox read
    # and the device name it enrols under are the owner's, handed in as `mint`.
    read_code, device_name = values.get("mint") or (None, None)
    return wire_kind("adc").Handle(values["user"], values["password"], values.get("cookie_path"),
                                   read_code=read_code, device_name=device_name,
                                   recorder=getattr(_SESSION, "recorder", None))


SIGN_IN = {
    "adc": _sign_in_adc,
    "telnet-lutron": _sign_in_lutron,
    "https-nexia": _sign_in_nexia,
    "https-rinnai": _sign_in_rinnai,
    "https-tcc": _sign_in_tcc,
    "https-miele": _sign_in_miele,
    "https-ring": _sign_in_ring,
    "https-smartthings": _sign_in_smartthings,
    "https-smarthq": _sign_in_smarthq,
    "https-tahoma": _sign_in_somfy,
    "tcp-screenlogic": _sign_in_pentair,
    "http-enphase": _sign_in_enphase,
}

# The reach's exchange sets these on the thread that runs the wire call: `provider`, a function
# (sign_in, values) -> the held session object, and `recorder`, the reach's recording.
# Unset, no session is handed and nothing is recorded.
_SESSION = threading.local()


def _session_for(kind, values):
    provider = getattr(_SESSION, "provider", None)
    sign_in = SIGN_IN.get(kind)
    if provider is None or sign_in is None:
        return values
    try:
        return dict(values, session=provider(sign_in, values))
    except wire.WireFailure as e:
        # A SIGN-IN'S VERDICT IS NAMED LIKE ANY EXCHANGE'S: the token's wait, its refusal,
        # a lockout, an unanswered refresh.
        raise _refuse(e) from e


# THE DISPATCH TABLE: wire kind -> (its stub, its wire module). The table's keys
# are graded against the schema's `wire` enum (tests-wire-dispatch.py) and the walk reads the
# modules off it. No second copy of the kinds exists.
WIRES: dict[str, tuple[typing.Callable, str]] = {
    "http": (_http, "wire_http"),
    "udp-gree": (_gree, "wire_udp_gree"),
    "telnet-lutron": (_lutron, "wire_telnet_lutron"),
    "tcp-tuya": (_tuya, "wire_tcp_tuya"),
    "https-tahoma": (_somfy, "wire_https_tahoma"),
    "https-nexia": (_nexia, "wire_https_nexia"),
    "https-miele": (_miele, "wire_https_miele"),
    "https-smarthq": (_smarthq, "wire_https_smarthq"),
    "http-tesla": (_tesla, "wire_http_tesla"),
    "http-bluos": (_bluos, "wire_http_bluos"),
    "http-samsung": (_samsung, "wire_http_samsung"),
    "http-sony": (_sony, "wire_http_sony"),
    "tcp-eiscp": (_integra, "wire_tcp_eiscp"),
    "https-eero": (_eero, "wire_https_eero"),
    "https-rinnai": (_rinnai, "wire_https_rinnai"),
    "https-thinq": (_thinq, "wire_https_thinq"),
    "https-smartthings": (_smartthings, "wire_https_smartthings"),
    "tcp-screenlogic": (_pentair, "wire_tcp_screenlogic"),
    "https-ring": (_ring, "wire_https_ring"),
    "adc": (_adc, "wire_adc"),
    "https-tcc": (_tcc, "wire_https_tcc"),
    "http-enphase": (_enphase, "wire_http_enphase"),
    "tcp-nut": (_nut, "wire_tcp_nut"),
    "telnet-wattbox": (_wattbox, "wire_telnet_wattbox"),
}

# EACH DRIVER ROW'S DRIVER MODULE, keyed by driver — the module that parses what its
# kind's wire answers and imports no network client. Graded against the driver rows both ways.
DRIVER_MODULES = {
    "hue": "hue",
    "powerview": "powerview",
    "gree": "gree",
    "lutron-ra2": "lutron",
    "tuya": "tuya",
    "adc": "adc",
    "nexia": "nexia",
    "miele": "miele",
    "ring": "ring",
    "bluos": "bluos",
    "smartthings": "smartthings",
    "samsung": "samsung",
    "sony": "sony",
    "integra": "integra",
    "eero": "eero",
    "rinnai": "rinnai",
    "thinq": "thinq",
    "tesla": "tesla",
    "pentair": "pentair",
    "smarthq": "smarthq",
    "somfy-tahoma": "somfy",
    "https-tcc": "tcc",
    "http-enphase": "enphase",
    "tcp-nut": "nut",
    "tcp-nut-runtime": "nut",
    "telnet-wattbox": "wattbox",
    "telnet-wattbox-outlets": "wattbox",
}


# THE VERBS THAT READ: the state read, the identity read the owner serves as
# `meta`, an account listing, a gateway's members read and a gateway row's own read. Every other
# verb a driver declares writes, and the gate stands in front of it.
READ_VERBS = wire.READ_VERBS


def _call(driver, verb, address, values, reach=None):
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
    if verb not in READ_VERBS:
        _select(reach, f"{driver['driver']}: {verb} at {address}")
    with ownership.reach_of_call(reach):
        return _dispatch(driver, spec, verb, address, values)


def _select(reach, action):
    """The selector, its refusal named for the door: `not-owner`."""
    try:
        return ownership.select(reach, action)
    except ownership.NotOwner as e:
        raise refusals.Refused("not-owner", str(e)) from e


def _dispatch(driver, spec, verb, address, values):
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
    return fn(verb, address, _session_for(kind, dict(values, address=address)), spec=spec,
              driver=driver)


# ---------------------------------------------------------------- reading the reply


def _accepted(driver_name, status, payload):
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


BRI_MAX = hue.BRI_MAX  # the Hue wire's brightness ceiling; the register speaks 0..1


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

# The door's own `requires` read of `self`, handed to the driver as `reading`
#  so a verb that needs the device's state to pick its wire key opens no read of its
# own. It is NOT a derived value: no param may carry it and no template may name it.
_DOOR_READING = "reading"


def wire_inputs(driver_name):
    """The names the door fills for this driver: its `_wire_values` keys and the derived ones."""
    return set(WIRE_VALUE_KEYS.get(driver_name, WIRE_VALUE_KEYS[None])) | set(_DERIVED_VALUES)


def refused_param_names():
    """A type param may not be named `reading` or for a key `_wire_values` fills — the door
    writes those over a param. The derived values may be params."""
    return {"reading"} | {k for keys in WIRE_VALUE_KEYS.values() for k in keys}


def _wire_values(driver, device, route):
    """The values every call to this driver needs before the verb's own are added."""
    if driver["driver"] == "hue":
        return {"key": gateway_keys.hue_key(route["auth_env"]),
                "light_id": device["ids"]["gateway_id"]}
    if driver["driver"] == "gree":
        mac = device["ids"]["mac"]
        return {"key": device_keys.gree_key(route["auth_env"], mac), "mac": mac}
    if driver["driver"] == "adc":
        user, password, cookie = gateway_keys.adc_credentials(route["auth_env"])
        return {"user": user, "password": password, "cookie": cookie,
                "cookie_path": gateway_keys.adc_cookie_path(route["auth_env"]),
                "gateway_id": route.get("gateway_id"), "type": device.get("type")}
    if driver["driver"] == "https-tcc":
        user, password = device_keys.tcc_credentials(route["auth_env"])
        return {"user": user, "password": password, "gateway_id": route.get("gateway_id")}
    if driver["driver"] == "http-enphase":
        user, password, cache = gateway_keys.enphase_credentials(route["auth_env"])
        return {"user": user, "password": password, "cache": cache,
                "serial": gateway_keys.enphase_serial(register._overlay()),
                "gateway_id": device["ids"].get("gateway_id")}
    if driver["driver"] == "nexia":
        user, password = device_keys.nexia_credentials(route["auth_env"])
        return {"user": user, "password": password,
                "gateway_id": route.get("gateway_id")}
    if driver["driver"] == "somfy-tahoma":
        return {"token": gateway_keys.somfy_token(route["auth_env"]),
                "gateway_id": device["ids"]["gateway_id"]}
    if driver["driver"] in ("tesla", "bluos", "pentair", "integra"):
        return {}          # nothing to hand in: no credential exists for these devices
    if driver["driver"] == "ring":
        return {"ring": device_keys.ring_credentials(route["auth_env"]),
                "gateway_id": route.get("gateway_id")}
    if driver["driver"] == "smartthings":
        # SmartThings addresses by its own deviceId uuid — never by MAC or IP — so the route
        # carries it as gateway_id, the same shape Ring's numeric id already uses.
        return {"smartthings": device_keys.smartthings_token(route["auth_env"]),
                "gateway_id": route.get("gateway_id")}
    if driver["driver"] == "smarthq":
        return {"smarthq": device_keys.smarthq_credentials(route["auth_env"]),
                "gateway_id": route.get("gateway_id") or device["ids"].get("mac", "").replace(":", "")}
    if driver["driver"] == "miele":
        # The route carries gateway_id and NOT device["ids"]["gateway_id"], which is null
        # here: Miele addresses by the fabrication number, which this register already
        # holds as `serial`. Naming it on the route keeps one fact with one owner — the
        # serial stays what the appliance is, the route says what the driver addresses.
        return {"miele": device_keys.miele_credentials(route["auth_env"]),
                "gateway_id": route.get("gateway_id")}
    if driver["driver"] == "tuya":
        key, gw, version = device_keys.tuya_key(route["auth_env"])
        return {"key": key, "gw_id": gw, "version": version}
    if driver["driver"] == "sony":
        return {"psk": device_keys.sony_psk(route["auth_env"])}
    if driver["driver"] == "samsung":
        # The read needs nothing; power off needs the set's pairing token, named by the route's
        # `auth_env`, and the wake needs the set's MAC.
        return {"token": device_keys.samsung_token(route["auth_env"]) if route.get("auth_env") else None,
                "mac": device["ids"].get("mac")}
    if driver["driver"] == "eero":
        return {"token": device_keys.eero_token(route["auth_env"])}
    if driver["driver"] == "rinnai":
        user, password = device_keys.rinnai_credentials(route["auth_env"])
        return {"user": user, "password": password}
    if driver["driver"] == "thinq":
        return {"token": device_keys.thinq_token(route["auth_env"])}
    if driver["driver"] == "lutron-ra2":
        user, password = gateway_keys.lutron_credentials(route["auth_env"])
        return {"user": user, "password": password,
                "gateway_id": device["ids"]["gateway_id"]}
    if driver["driver"] == "tcp-nut":
        # THE DAEMON IS THE NEED: `host[:port]` from the route's `auth_env`; the upsd name
        # is the route's `gateway_id`. THE COMMAND LOGIN'S LABEL, never its value: `_nut` reads
        # the login for a command alone, so an unset login refuses a command by name and never
        # darkens the read.
        return {"daemon": gateway_keys.ups_daemon(route["auth_env"]),
                "gateway_id": route.get("gateway_id"), "command_login": route["auth_env"]}
    if driver["driver"] == "tcp-nut-runtime":
        return {"daemon": gateway_keys.ups_daemon(route["auth_env"]),
                "gateway_id": route.get("gateway_id")}
    if driver["driver"] in ("telnet-wattbox", "telnet-wattbox-outlets"):
        user, password = gateway_keys.wattbox_credentials(route["auth_env"])
        return {"user": user, "password": password}
    return {"gateway_id": device["ids"]["gateway_id"]}


def _address(driver, device, route):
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


def _read(driver, address, device, route):
    """The passthrough every driver shares: call `read`, return the payload on 200 else None.
    The register's types already speak each driver's field names, so nothing is reshaped
    here — a driver that needs to is a RESHAPER in the table below, not a branch in a wall
    of near-identical copies."""
    status, payload = _call(
        driver, "read", address, _wire_values(driver, device, route),
        reach=(route or {}).get("reach"))
    return payload if status == 200 else None


def _read_none(driver, address, device, route):
    """Somfy RTS is one-way — it reports no state, ever."""
    return


def _read_hue(driver, address, device, route):
    if device.get("type") == "hue-bridge":
        _status, value = _call(driver, "members", address, _wire_values(driver, device, route),
                               reach=(route or {}).get("reach"))
        return hue.lamps_of(value)
    status, payload = _call(
        driver, "read", address, _wire_values(driver, device, route),
        reach=(route or {}).get("reach"))
    return hue.state_of(status, payload)


def _read_powerview(driver, address, device, route):
    status, payload = _call(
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


def _state(driver, address, device, route=None):
    """Read the device's live state through its own driver's read call."""
    reader = _READERS.get(driver["driver"], _read)
    return reader(driver, address, device, route)


# ------------------------------------------------------------------------- the door


def state(device_name):
    """GET the live state of one device, through its preferred route — or through the broker."""
    return state_of(lookup.find_device(device_name))


def state_by_key(key):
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


def state_of(device):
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
    address = _address(driver, device, route)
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


def verify_entries(action):
    """An action's verify block as a list — one object is the one-entry list."""
    v = action.get("verify")
    if not v:
        return []
    return list(v) if isinstance(v, list) else [v]


def _own_world():
    return (os.environ.get("RAKHWALA_ENVIRONMENT") or "").strip()


def act(device_name, verb, params=None, route_kind=None, confirm=False, wait=True, by="act-door",
        identity=None, device=None):
    """Resolve, refuse or fire, then verify — and record the act where the selector says.

    `by` is the caller's own word for what it is (`arrive`, `presence`, `command-check`): a body
    field of the verb, recorded beside the admitted identity and never read for admission
. `identity` is the caller's certificate name where one was presented; an act
    from another world is refused `wrong-world` before anything is resolved. Called
    in-process with none, the caller is this process itself, `rakhwala@<own world>`; the door's
    callers are admitted by the listener (who_may.require_identity) and an absent identity there is
    refused before this is reached.

    Refusals raise before anything fires and are deliberately NOT recorded — the ledger answers
    "when did this device last provably take a command", not "when did somebody last try".
    """
    identity = identity or f"{ownership.SELF}@{_own_world()}"
    why = ownership.admit("act", identity)
    if why:
        _journal_refusal("wrong-world", device_name, verb, why)
        raise refusals.Refused("wrong-world", why)
    try:
        result = _act_core(device_name, verb, params, route_kind, confirm, wait, device=device)
    except refusals.Refused as e:
        if e.reason == "not-owner":
            _journal_refusal("not-owner", device_name, verb, e.detail)
        raise
    dest = result.pop("_dest", None)
    if result.get("accepted"):
        ledger.record(dest, result, identity, by)
    return result


def _journal_refusal(reason, device_name, verb, why):
    print(request_trace.prefixed(
        f"{ledger.now()} act refused {reason}: {verb} on {device_name!r} — {why}"),
          file=sys.stderr, flush=True)


def _resolve_required_device(spec, device, route):
    """The device a `requires` entry names: `self`, or the one device of that type on the reach
    of the route the act uses. None or two is `unknown-precondition`."""
    target = spec.get("device")
    if target == "self":
        return device
    reach = route.get("reach")
    found = [d for d in compose.devices_partial()[0]
             if d.get("type") == target
             and any(r.get("reach") == reach for r in (d.get("routes") or []))]
    if len(found) != 1:
        raise refusals.Refused(
            "unknown-precondition",
            f"{device['name']}: the action requires {target}.{spec.get('field')} and "
            f"{len(found)} device(s) of type {target!r} are on {reach!r} — exactly one must be")
    return found[0]


def _carries(device):
    """The fields the preferred route's driver composes for this device's type, or None
    when the driver row declares no `carries` for it."""
    route = lookup.pick_route(device)
    drv = {d["driver"]: d for d in register.drivers()}.get(route.get("driver")) or {}
    carries = drv.get("carries")
    if isinstance(carries, str):
        try:
            carries = json.loads(carries)
        except ValueError:
            carries = None
    if not isinstance(carries, dict):
        return None
    got = carries.get(device.get("type"))
    return set(got) if isinstance(got, list) else None


def _requires(device, action, route):
    """The `requires` read: each entry read LIVE before the write, whatever `wait` is.

    Returns (graded entries, the reading of `self` when one was read). Refuses, by name:
      stale-precondition   the read cannot be taken, or serves null on a declared field
      precondition-unmet   a reading disagrees — the device, the field and the reading named
      unknown-precondition the entry cannot be evaluated
    A field the route's driver does not carry is `not-carried`: it admits an unmarked act and
    refuses one marked `physical_access`.
    """
    graded, self_reading = [], None
    marked = bool(action.get("physical_access"))
    for spec in action.get("requires") or []:
        if not isinstance(spec, dict) or not {"device", "field", "equals"} <= set(spec):
            raise refusals.Refused(
                "unknown-precondition",
                f"{device['name']}: a requires entry this door cannot evaluate: {spec!r}")
        target = _resolve_required_device(spec, device, route)
        field = spec["field"]
        carried = _carries(target)
        if carried is not None and field not in carried:
            entry = {"device": target["name"], "field": field, "equals": spec["equals"],
                     "verdict": "not-carried"}
            if marked:
                raise refusals.Refused(
                    "not-carried",
                    f"{device['name']}: {action['verb']!r} is a physical-access verb and requires "
                    f"{target['name']}.{field}, which its route's driver does not carry — a "
                    f"physical-access verb never fires on a precondition it cannot read")
            graded.append(entry)
            continue
        try:
            got = state_of(target)
        except refusals.Refused as e:
            raise refusals.Refused(
                "stale-precondition",
                f"{device['name']}: the requires read of {target['name']}.{field} could not be "
                f"taken ({e.reason}: {e.detail})") from e
        reading = got.get("state") if isinstance(got, dict) else None
        value = reading.get(field) if isinstance(reading, dict) else None
        if value is None:
            raise refusals.Refused(
                "stale-precondition",
                f"{device['name']}: {target['name']}.{field} read null — a precondition that "
                f"cannot be read is never taken as met")
        if value != spec["equals"]:
            raise refusals.Refused(
                "precondition-unmet",
                f"{device['name']}: {action['verb']!r} requires {target['name']}.{field} "
                f"= {spec['equals']!r}; it reads {value!r}")
        if spec.get("device") == "self":
            self_reading = reading
        graded.append({"device": target["name"], "field": field, "equals": spec["equals"],
                       "read": value, "verdict": "met"})
    return graded, self_reading


def _act_core(device_name, verb, params=None, route_kind=None, confirm=False, wait=True,
              device=None):
    """Resolve, refuse or fire, then verify — the in-process path, which the suite drives; no
    entry acts in its own process. The owner's door runs the same stages on its queue entry
    (owner.act_entry), with the settle awaited outside the reach's lock."""
    plan = prepare(device_name, verb, params, route_kind, confirm, device=device)
    graded, self_reading = _requires(plan["device"], plan["action"], plan["route"])
    result = write(plan, graded, self_reading)
    if not result["accepted"] or not plan["verify_list"]:
        return result
    if not wait:
        result["verify_error"] = "not-waited"
        return result
    # The type says how long the thing takes. Answering before it finishes would be a
    # claim about an event that has not happened yet.
    time.sleep(plan["action"].get("duration_seconds") or 0)
    return verify(plan, result, _verify_read(plan))


def prepare(device_name, verb, params=None, route_kind=None, confirm=False, device=None):
    """Every refusal before the wire, and what the stages after it need. No exchange."""
    params = params or {}
    if device is None:
        device = lookup.find_device(device_name)
    lookup.refuse_elsewhere(device)
    _, action = lookup.find_action(device, verb)
    values = lookup.check_params(action, params)
    lookup.check_preconditions(device, action)

    if not action["reversible"] and not confirm:
        raise refusals.Refused(
            "confirmation-required",
            f"{verb!r} on {device['name']} is not reversible — {action['effect']} "
            f"Send confirm: true to fire it.")

    route = lookup.pick_route(device, kind=route_kind)
    if route["kind"] != "direct":
        raise refusals.Refused(
            "not-implemented-route",
            f"the {route['kind']} route is listed for {device['name']} but this door "
            f"only drives direct routes today")

    drivers = {d["driver"]: d for d in register.drivers()}
    driver = drivers.get(route["driver"])
    if driver is None:
        raise refusals.Refused("no-such-driver", f"no driver row named {route['driver']!r}")

    # OWNERSHIP BEFORE ANYTHING IS READ OR WRITTEN. A no-reach instance refuses
    # here, so a precondition read never pays a vendor for an act this process will not make.
    reach = route.get("reach")
    dest = _select(reach, f"{driver['driver']}: {verb} on {device['name']}")
    return {"device": device, "verb": verb, "action": action, "values": values,
            "route": route, "driver": driver, "reach": reach, "dest": dest,
            # THE VERIFY BLOCK, READ INTO A LIST AT ONE PLACE: both readers — the
            # wire-verb derivation and the grade after the settle — take the list.
            "verify_list": verify_entries(action)}


def _wire_call(plan, self_reading):
    """(wire verb, wire values) for the write — derived once, from the plan."""
    device, driver, action, verb = plan["device"], plan["driver"], plan["action"], plan["verb"]
    route, values, verify_list = plan["route"], plan["values"], plan["verify_list"]
    # A type-level verb may map onto a driver call of another name with fixed params:
    # `open` is set_position(primary=1), `on` is set_on(on=true). The mapping is derived
    # from the type's own verify block wherever it can be — declared data rather than a
    # special case — and the one thing that cannot be derived is the vendor's units.
    wire_verb, wire_values = verb, dict(values)
    wire_values.update(_wire_values(driver, device, route))
    if self_reading is not None:
        # The door's read is handed to the driver where it needs one (`set_and_hold`),
        # so `self` costs no second exchange.
        wire_values[_DOOR_READING] = self_reading
    if driver["driver"] == "hue" and "brightness" in wire_values:
        # 0..1 is the register's language and 1..254 is the wire's; bri=0 is refused by the
        # bridge as out of range rather than read as off.
        wire_values["bri"] = hue.to_wire_brightness(wire_values.pop("brightness"))
    if driver["driver"] == "hue" and "saturation" in wire_values:
        # The same for saturation: 0..1 here, 0..254 on the wire.
        wire_values["sat"] = hue.to_wire_saturation(wire_values.pop("saturation"))
    if driver["driver"] == "somfy-tahoma":
        # A one-way device has no verify block to derive a verb from, so the type states it
        # (`wire_command`, a key the schema declares).
        cmd = action.get("wire_command")
        if not cmd:
            raise refusals.Refused(
                "driver-cannot",
                f"the type declares no wire command for {verb!r} — a one-way device cannot "
                f"have one derived from a verify block, so it must be stated")
        wire_verb, wire_values["command"] = "exec", cmd
    elif not any(c["verb"] == verb for c in driver["calls"]):
        by_field = {v.get("field"): v for v in verify_list}
        if "expect" in by_field.get("position", {}):
            wire_verb = "set_position"
            wire_values["primary"] = by_field["position"]["expect"]
        elif "expect" in by_field.get("on", {}):
            wire_verb = "set_on"
            wire_values["on"] = bool(by_field["on"]["expect"])
        else:
            raise refusals.Refused(
                "driver-cannot",
                f"driver {driver['driver']!r} has no wire call for {verb!r} and the "
                f"type declares no equivalent")
    return wire_verb, wire_values


def write(plan, graded, self_reading):
    """The write — one exchange — and the outcome as it stands before any verify."""
    device, driver, route, action = plan["device"], plan["driver"], plan["route"], plan["action"]
    wire_verb, wire_values = _wire_call(plan, self_reading)
    address = _address(driver, device, route)
    if lists_rows(driver):
        # A LISTING KIND'S WRITE GOES THROUGH THE ITEM'S OWN ACTION URL, offered by its state
        #: the act lists once before the write, as the write's own exchange — the session
        # request and one per house at the write class — and hands the driver that listing's row.
        _status, listing = _call(driver, "list", address, dict(wire_values, **{"class": "write"}),
                                 reach=plan["reach"])
        wire_values["row"] = (listing.get("rows") or {}).get(str(wire_values.get("gateway_id")))
    status, payload = _call(driver, wire_verb, address, wire_values, reach=plan["reach"])
    ok, why = _accepted(driver["driver"], status, payload)

    # THE OUTCOME: {accepted, reason, verified, verify_error, ledger_ref, state},
    # every key present on every answer; `ledger_ref` is filled when the act is recorded.
    result = {
        "device": device["name"],
        "verb": plan["verb"],
        "params": plan["values"],
        "route": {"kind": route["kind"], "driver": route.get("driver"), "address": address,
                  "reach": plan["reach"]},
        "accepted": ok,
        "reason": why,
        "effect": action["effect"],
        "wire": {"verb": wire_verb, "http_status": status, "response": payload},
        "verified": None,
        "verify_error": None,
        "ledger_ref": None,
        "state": None,
        "requires": graded,
        "_dest": plan["dest"],
    }
    if isinstance(payload, dict) and payload.get("via"):
        # WHICH ARM AN ACT RODE: an outcome field, not a ledger column.
        result["via"] = payload["via"]
    if not ok:
        errors = next((c.get("errors") or {} for c in driver["calls"] if c["verb"] == wire_verb), {})
        code = str(payload.get("err")) if isinstance(payload, dict) else None
        result["reason_means"] = errors.get(code)
    return result


def _verify_read(plan):
    """The verify read — one exchange through the act's own route. A failure is returned as
    the read's refusal, never raised: the write has landed."""
    device, driver, route = plan["device"], plan["driver"], plan["route"]
    try:
        return _state(driver, _address(driver, device, route), device, route=route), None
    except refusals.Refused as e:
        return None, e


def verify(plan, result, read):
    """Grade the verify read against the list. `read` is (live state, refusal)."""
    live, refused = read
    device, values = plan["device"], plan["values"]
    # A VERIFY-READ FAILURE IS NOT A REFUSAL. The write has ALREADY LANDED —
    # the honest answer is accepted:true, verified:null, with the failed read NAMED.
    if refused is not None:
        result["verify_error"] = (f"the write was ACCEPTED and the verify read failed "
                                  f"({refused.reason}) — the device may well be in the asked "
                                  f"state; nothing here says otherwise")
        return result
    result["verified_at"] = ledger.now()
    result["state"] = live
    if live is None:
        return result

    def matches(got, expected):
        """NUMBERS within 0.02 (a device rounds, a wire quantises); STRINGS AND BOOLEANS by
        equality — float() on a mode string crashed the first successful set_mode."""
        if got is None or expected is None:
            return False
        if isinstance(got, bool) or isinstance(expected, bool):
            return bool(got) == bool(expected)
        try:
            return abs(float(got) - float(expected)) < 0.02
        except (TypeError, ValueError):
            return str(got) == str(expected)

    flat = _values_of(live)
    # verified: true only when EVERY entry of the list matches.
    graded_verify = []
    for v in plan["verify_list"]:
        expected = values.get(v["expect_from_param"]) if v.get("expect_from_param") else v.get("expect")
        got = flat.get(v["field"])
        graded_verify.append({"field": v["field"], "expected": expected, "read": got,
                              "matched": matches(got, expected)})
    result["verified"] = all(g["matched"] for g in graded_verify)
    result["verify"] = ({k: graded_verify[0][k] for k in ("field", "expected", "read")}
                        if len(graded_verify) == 1 else {"entries": graded_verify})

    # `reachable: false` means the two facts beside it are the gateway's MEMORY of the thing
    # (a Hue lamp cut at the wall reads back exactly what was asked) — never a verdict.
    if flat.get("reachable") is False:
        result["verified"] = False
        result["verify"]["reachable"] = False
        result["reason"] = (
            f"{device['name']} did not answer its gateway. The command was accepted and "
            f"the state read back is the gateway's last known value, not the thing — "
            f"most often a lamp switched off at the wall or unplugged.")
    return result


def _values_of(live):
    """A reading's values: a composed reading's `(value, as_of, source)` triples, or a driver's
    plain dict."""
    if not isinstance(live, dict):
        return {}
    out = {}
    for k, v in live.items():
        out[k] = v.get("value") if isinstance(v, dict) and set(v) >= {"value", "as_of"} else v
    return out
