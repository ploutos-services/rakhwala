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

import json
import os
import sys
import time
import typing

import calls
import compose
import hue
import ledger
import lookup
import ownership
import readings
import refusals
import register
import seam

import request_trace

# ------------------------------------------------------------------ wire rendering


# ── THE SEAM ───────────────────────────────────────────────────────
#
# Every driver call reaches its kind's wire here, handed by the owner: the reach's held session
# where the kind holds one (the wire object itself on an HTTP kind), else a wire of the kind made
# for the exchange. The owner sets the reach's recorder on the thread that runs the exchange, so
# every raw answer is kept per recording key. No caller hands a wire a timeout: each wire module
# names its own per verb class.


# ── THE HELD SESSION ──────────────────────────────────────────────────
#
# A reach whose driver row declares `session: held` holds the object its driver's sign-in arm
# returns, in the reach's loop, handed to every call of the reach until a re-login replaces it.
# On an HTTP kind that object is the kind's wire itself, carrying its cookies, its headers and
# its bearer. The sign-in arms are below, one per wire; a counting stub and the suite count
# them at SIGN_IN. A process that holds no reach is handed no session, and each wire signs in
# per call.


# ---------------------------------------------------------------- reading the reply


# ------------------------------------------------------------------------- the door


def verify_entries(action: dict[str, typing.Any]) -> list[dict[str, typing.Any]]:
    """An action's verify block as a list — one object is the one-entry list."""
    v = action.get("verify")
    if not v:
        return []
    return list(v) if isinstance(v, list) else [v]


def _own_world() -> str:
    return (os.environ.get("RAKHWALA_ENVIRONMENT") or "").strip()


def act(device_name: str, verb: str, params: dict[str, typing.Any] | None = None, route_kind: str | None = None,
        confirm: bool = False, wait: bool = True, by: str = "act-door",
        identity: str | None = None, device: dict[str, typing.Any] | None = None) -> dict[str, typing.Any]:
    """Resolve, refuse or fire, then verify — and record the act where the selector says.

    `by` is the caller's own word for what it is (`arrive`, `presence`, `command-check`): a body
    field of the verb, recorded beside the admitted identity and never read for admission
. `identity` is the caller's certificate name where one was presented; an act
    from another world is refused `wrong-world` before anything is resolved. Called
    in-process with none, the caller is this process itself, `rakhwala@<own world>`; the door's
    callers are admitted by the listener (who_may.require_identity) and an absent identity there is
    refused before this is reached.

    What this program refuses is NOT recorded. A command that may have reached the device is, whatever
    came back (ledger.Command).
    """
    identity = identity or f"{ownership.SELF}@{_own_world()}"
    why = ownership.admit("act", identity)
    if why:
        _journal_refusal("wrong-world", device_name, verb, why)
        raise refusals.Refused("wrong-world", why)
    try:
        with ledger.Command(identity, by) as command:
            return _act_core(device_name, verb, params, route_kind, confirm, wait, device=device, command=command)
    except refusals.Refused as e:
        if e.reason == "not-owner":
            _journal_refusal("not-owner", device_name, verb, e.detail)
        raise


def _journal_refusal(reason: str, device_name: typing.Any, verb: str, why: str) -> None:
    print(request_trace.prefixed(
        f"{ledger.now()} act refused {reason}: {verb} on {device_name!r} — {why}"),
          file=sys.stderr, flush=True)


def _resolve_required_device(spec: dict[str, typing.Any], device: dict[str, typing.Any],
                             route: dict[str, typing.Any]) -> dict[str, typing.Any]:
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


def _carries(device: dict[str, typing.Any]) -> typing.Any:
    """The fields the preferred route's driver composes for this device's type, or None
    when the driver row declares no `carries` for it."""
    route = lookup.pick_route(device)
    drv = {d["driver"]: d for d in register.drivers()}.get(route.get("driver")) or {}
    carries = drv.get("carries")
    if isinstance(carries, str):
        try:
            carries = json.loads(carries)
        except ValueError:   # text that is no JSON carries nothing, and the next line refuses it
            carries = None
    if not isinstance(carries, dict):
        return None
    got = carries.get(device.get("type"))
    return set(got) if isinstance(got, list) else None


def _required(spec: dict, device: dict, action: dict, route: dict) -> tuple[dict, dict | None]:
    """(the device a `requires` entry names, None) where the field is to be read; with the entry
    already graded `not-carried` where the route's driver does not carry it, which admits an
    unmarked act and refuses one marked `physical_access`."""
    if not isinstance(spec, dict) or not {"device", "field", "equals"} <= set(spec):
        raise refusals.Refused(
            "unknown-precondition",
            f"{device['name']}: a requires entry this door cannot evaluate: {spec!r}")
    target = _resolve_required_device(spec, device, route)
    field, carried = spec["field"], _carries(target)
    if carried is None or field in carried:
        return target, None
    if action.get("physical_access"):
        raise refusals.Refused(
            "not-carried",
            f"{device['name']}: {action['verb']!r} is a physical-access verb and requires "
            f"{target['name']}.{field}, which its route's driver does not carry — a "
            f"physical-access verb never fires on a precondition it cannot read")
    return target, {"device": target["name"], "field": field, "equals": spec["equals"],
                    "verdict": "not-carried"}


def _not_taken(device: dict, target: dict, spec: dict, e: refusals.Refused) -> refusals.Refused:
    return refusals.Refused(
        "stale-precondition",
        f"{device['name']}: the requires read of {target['name']}.{spec['field']} could not be "
        f"taken ({e.reason}: {e.detail})")


def _met(spec: dict, device: dict, action: dict, target: dict, reading: typing.Any) -> dict:
    """The entry graded against the reading, or its refusal by name."""
    field = spec["field"]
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
    return {"device": target["name"], "field": field, "equals": spec["equals"],
            "read": value, "verdict": "met"}


def _requires(device: dict[str, typing.Any], action: dict[str, typing.Any],
              route: dict[str, typing.Any]) -> tuple[list[dict[str, typing.Any]], None]:
    """The `requires` read: each entry read LIVE before the write, whatever `wait` is.

    Returns (graded entries, the reading of `self` when one was read). Refuses, by name:
      stale-precondition   the read cannot be taken, or serves null on a declared field
      precondition-unmet   a reading disagrees — the device, the field and the reading named
      unknown-precondition the entry cannot be evaluated
      not-carried          a `physical_access` act on a field the route's driver does not carry
    """
    graded, self_reading = [], None
    for spec in action.get("requires") or []:
        target, already = _required(spec, device, action, route)
        if already:
            graded.append(already)
            continue
        try:
            got = readings.state_of(target)
        except refusals.Refused as e:
            raise _not_taken(device, target, spec, e) from e
        reading = got.get("state") if isinstance(got, dict) else None
        graded.append(_met(spec, device, action, target, reading))
        if spec.get("device") == "self":
            self_reading = reading
    return graded, self_reading


def _act_core(device_name: str, verb: str, params: dict[str, typing.Any] | None = None, route_kind: str | None = None,
              confirm: bool = False, wait: bool = True,
              device: dict[str, typing.Any] | None = None, command: 'ledger.Command | None' = None) -> dict[str, typing.Any]:
    """Resolve, refuse or fire, then verify — the in-process path, which the suite drives; no
    entry acts in its own process. The owner's door runs the same stages on its queue entry
    (acts.act_entry), with the settle awaited outside the reach's lock."""
    plan = prepare(device_name, verb, params, route_kind, confirm, device=device, command=command)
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


def prepare(device_name: str | None, verb: str, params: dict[str, typing.Any] | None = None, route_kind: str | None = None,
            confirm: bool = False, device: dict[str, typing.Any] | None = None,
            command: 'ledger.Command | None' = None) -> dict[str, typing.Any]:
    """Every refusal before the wire, and what the stages after it need. No exchange. `command` is the
    caller's, which makes the row; a plan made without one leaves none."""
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
    dest = calls._select(reach, f"{driver['driver']}: {verb} on {device['name']}")
    return {"device": device, "verb": verb, "action": action, "values": values,
            "route": route, "driver": driver, "reach": reach, "dest": dest,
            "command": command or ledger.Command(),
            # THE VERIFY BLOCK, READ INTO A LIST AT ONE PLACE: both readers — the
            # wire-verb derivation and the grade after the settle — take the list.
            "verify_list": verify_entries(action)}


def _wire_call(plan: dict[str, typing.Any], self_reading: dict[str, typing.Any] | None) -> tuple[str, dict[str, typing.Any]]:
    """(wire verb, wire values) for the write — derived once, from the plan."""
    device, driver, action, verb = plan["device"], plan["driver"], plan["action"], plan["verb"]
    route, values, verify_list = plan["route"], plan["values"], plan["verify_list"]
    # A type-level verb may map onto a driver call of another name with fixed params:
    # `open` is set_position(primary=1), `on` is set_on(on=true). The mapping is derived
    # from the type's own verify block wherever it can be — declared data rather than a
    # special case — and the one thing that cannot be derived is the vendor's units.
    wire_verb, wire_values = verb, dict(values)
    wire_values.update(calls._wire_values(driver, device, route))
    if self_reading is not None:
        # The door's read is handed to the driver where it needs one (`set_and_hold`),
        # so `self` costs no second exchange.
        wire_values[seam._DOOR_READING] = self_reading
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


def write(plan: dict[str, typing.Any], graded: list[dict[str, typing.Any]],
          self_reading: dict[str, typing.Any] | None) -> dict[str, typing.Any]:
    """The write — one exchange — and the outcome as it stands before any verify."""
    device, driver, route, action = plan["device"], plan["driver"], plan["route"], plan["action"]
    wire_verb, wire_values = _wire_call(plan, self_reading)
    address = calls._address(driver, device, route)
    if calls.lists_rows(driver):
        # A LISTING KIND'S WRITE GOES THROUGH THE ITEM'S OWN ACTION URL, offered by its state
        #: the act lists once before the write, as the write's own exchange — the session
        # request and one per house at the write class — and hands the driver that listing's row.
        _status, listing = calls._call(driver, "list", address, dict(wire_values, **{"class": "write"}),
                                 reach=plan["reach"])
        wire_values["row"] = (listing.get("rows") or {}).get(str(wire_values.get("gateway_id")))
    went = {"kind": route["kind"], "driver": route.get("driver"), "address": address, "reach": plan["reach"]}
    plan["command"].leaves(plan["dest"], device["name"], plan["verb"], plan["values"], went)
    status, payload = calls._call(driver, wire_verb, address, wire_values, reach=plan["reach"])
    ok, why = calls._accepted(driver["driver"], status, payload)

    # THE OUTCOME: {accepted, reason, verified, verify_error, ledger_ref, state},
    # every key present on every answer; `ledger_ref` is filled when an accepted act is recorded.
    result = {
        "device": device["name"],
        "verb": plan["verb"],
        "params": plan["values"],
        "route": went,
        "accepted": ok,
        "reason": why,
        "effect": action["effect"],
        "wire": {"verb": wire_verb, "http_status": status, "response": payload},
        "verified": None,
        "verify_error": None,
        "ledger_ref": None,
        "state": None,
        "requires": graded,
    }
    if isinstance(payload, dict) and payload.get("via"):
        # WHICH ARM AN ACT RODE: an outcome field, not a ledger column.
        result["via"] = payload["via"]
    if not ok:
        errors = next((c.get("errors") or {} for c in driver["calls"] if c["verb"] == wire_verb), {})
        code = str(payload.get("err")) if isinstance(payload, dict) else None
        result["reason_means"] = errors.get(code)
    plan["command"].answered(result)
    return result


def _verify_read(plan: dict[str, typing.Any]) -> 'tuple[dict[str, typing.Any] | None, refusals.Refused | None]':
    """The verify read — one exchange through the act's own route. A failure is returned as
    the read's refusal, never raised: the write has landed."""
    device, driver, route = plan["device"], plan["driver"], plan["route"]
    try:
        return readings._state(driver, calls._address(driver, device, route), device, route=route), None
    except refusals.Refused as e:
        return None, e


def verify(plan: dict[str, typing.Any], result: typing.Any, read: typing.Any) -> typing.Any:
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

    def matches(got: typing.Any, expected: bool | float | str | None) -> bool:
        """NUMBERS within 0.02 (a device rounds, a wire quantises); STRINGS AND BOOLEANS by
        equality — float() on a mode string crashed the first successful set_mode."""
        if got is None or expected is None:
            return False
        if isinstance(got, bool) or isinstance(expected, bool):
            return bool(got) == bool(expected)
        try:
            return abs(float(got) - float(expected)) < 0.02
        except (TypeError, ValueError):   # not two numbers: compared as text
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


def _values_of(live: typing.Any) -> dict[str, typing.Any]:
    """A reading's values: a composed reading's `(value, as_of, source)` triples, or a driver's
    plain dict."""
    if not isinstance(live, dict):
        return {}
    out = {}
    for k, v in live.items():
        out[k] = v.get("value") if isinstance(v, dict) and set(v) >= {"value", "as_of"} else v
    return out
