"""From a name or a key to a device, and from a verb to its route and its checked parameters: each refusal is named."""
import typing

import compose
import gateway_members
import refusals
import register

import fault_log

went_on_logger = fault_log.went_on_logger

# EVERY PRECONDITION A TYPE MAY DECLARE, and for each one either the check or the reason
# there is none. A name that is not here is REFUSED — see check_preconditions.
#
# WHY THIS LIST EXISTS: a declared guard that nothing enforces is worse than no guard,
# because the declaration is what a reader trusts.
_PRECONDITIONS = {
    "controllable": "enforced here — the register's own flag",
    "routable": "enforced here — the register's own routes",
    # NOT ENFORCEABLE HERE, AND THAT IS A PROPERTY OF THE REGISTER RATHER THAN AN OMISSION.
    # The register says what a thing IS and how to reach it; what it is doing now is read
    # through the route (see _shade_devices). So there is no liveness field to test, and the
    # only way to answer "is it reachable" before acting is a wire read — which is the same
    # wire the action is about to use, and would double the traffic to learn what the action
    # itself reveals a moment later. The verify pass catches it as verified:false, which is
    # why a wrong claim never reaches a caller.
    "reachable": "checked by the WIRE, not here — the attempt is the probe, and a failure "
                 "surfaces as verified:false rather than as a refusal",
}


def elsewhere(device: dict[str, typing.Any]) -> str | None:
    """The reach of a device that another server owns, else None: every direct route it has is on
    a reach this server does not own. A device with no such route is nobody's to refuse."""
    import owner
    rt = owner.runtime()
    routes = [r for r in device.get("routes") or [] if r.get("kind") == "direct" and r.get("reach")]
    if rt is None or not routes or any(rt.get(r["reach"]) is not None for r in routes):
        return None
    return next((r["reach"] for r in routes if r.get("preferred")), routes[0]["reach"])


def refuse_elsewhere(device: dict[str, typing.Any]) -> None:
    """`not-owner` for a device another server owns, from its route and whatever any gateway
    says. It names no server: this one knows its own reaches alone."""
    reach = elsewhere(device)
    if reach is not None:
        raise refusals.Refused("not-owner", f"{device.get('name')} is on {reach}, {gateway_members.ANOTHER_SERVERS} reach: "
                                   f"nothing was read or sent here")


def find_device(name: str | None) -> dict[str, typing.Any]:
    """Resolve a caller's name to exactly one device, or refuse.

    Exact match on the curated name first, case-insensitively; then a unique substring.
    An ambiguous name is REFUSED with the candidates named — picking the likeliest is
    how the wrong shade moves.
    """
    # FROM THE PARTIAL PAIR: one name is resolved from the held inputs
    # that compose it, so a dark family costs its own members and no other device. A name not
    # found while a family is lost says so, since it may be that family's.
    all_devices, lost = compose.devices_partial()
    want = (name or "").strip().lower()
    if not want:
        raise refusals.Refused("no-device-named", "the request named no device")

    exact = [d for d in all_devices if (d["name"] or "").lower() == want]
    if len(exact) == 1:
        return exact[0]
    if len(exact) > 1:
        raise refusals.Refused("ambiguous", f"{len(exact)} devices are named {name!r}")

    partial = [d for d in all_devices if want in (d["name"] or "").lower()]
    if len(partial) == 1:
        return partial[0]
    if len(partial) > 1:
        raise refusals.Refused("ambiguous", "candidates: " + ", ".join(sorted(d["name"] for d in partial)))
    raise refusals.Refused("no-such-device", f"nothing in the register is named {name!r}"
                  + ("" if not lost else " — and " + "; ".join(
                      f"the {u['family']} family is lost ({u['detail']})" for u in lost)
                     + ", so a device of it cannot be named here"))


def find_key(key: str | None) -> dict[str, typing.Any]:
    """One device by the register's own key, from the held inputs that compose it.
    A key of a lost gateway is refused naming its family and reason; no other loss refuses it."""
    rows, lost = compose.devices_partial()
    found = next((d for d in rows if d.get("key") == key), None)
    if found is not None:
        return found
    tmpl = next((t for p, t in gateway_members.TEMPLATE_OF_PREFIX.items() if (key or "").startswith(p)), None)
    reach = None
    if tmpl:
        try:
            reach = ((register._overlay()["defaults"].get(tmpl) or {}).get("routes") or [{}])[0].get("reach")
        except Exception:
            went_on_logger.exception("lookup: find_key")
            reach = None
    gone = next((u for u in lost if reach and reach in (u.get("reaches") or [])), None)
    fam = gone.get("family") if gone else None
    if gone is not None:
        raise refusals.Refused("family-lost",
                      f"{key!r} is a {fam} key and the {fam} family is lost: {gone['detail']}")
    raise refusals.Refused(
        "no-such-device",
        f"no device in the register has key {key!r}. Keys come from /v1/grid or "
        f"/v1/register/devices and are the register's own — a NAME goes to "
        f"/v1/state/<name> instead, and that door refuses a name two devices share.")


def find_action(device: dict[str, typing.Any], verb: str) -> tuple[dict[str, typing.Any], dict[str, typing.Any]]:
    types = {t["type"]: t for t in register.device_types()}
    t = types.get(device["type"])
    if t is None:
        raise refusals.Refused("no-such-type", f"device type {device['type']!r} has no row in device_types")
    for a in t["actions"]:
        if a["verb"] == verb:
            return t, a
    if not t["actions"]:
        raise refusals.Refused("read-only-type",
                      f"no verb is proven for type {device['type']!r} — the register claims none")
    raise refusals.Refused("no-such-verb",
                  f"type {device['type']!r} takes " + ", ".join(a["verb"] for a in t["actions"]))


def pick_route(device: dict[str, typing.Any], kind: str | None = None) -> typing.Any:
    routes = device.get("routes") or []
    if not routes:
        raise refusals.Refused("inventory-only",
                      f"{device['name']} is in the register with no route — nothing can reach it yet")
    usable = list(routes)
    if kind:
        usable = [r for r in usable if r["kind"] == kind]
        if not usable:
            raise refusals.Refused("no-such-route", f"{device['name']} has no usable {kind} route")
    preferred = [r for r in usable if r.get("preferred")]
    return (preferred or usable)[0]


def check_params(action: dict[str, typing.Any], given: dict[str, typing.Any]) -> dict[str, typing.Any]:
    """Validate against the type's declared params. Range is enforced, not documented."""
    out = {}
    declared = {p["name"]: p for p in action.get("params", [])}
    for name in given:
        if name not in declared:
            raise refusals.Refused("no-such-param",
                          f"verb {action['verb']!r} takes " +
                          (", ".join(declared) or "no parameters"))
    for name, spec in declared.items():
        if name in given:
            value = given[name]
        elif "default" in spec:
            value = spec["default"]
        elif spec.get("required"):
            raise refusals.Refused("missing-param", f"{name} is required for {action['verb']!r}")
        else:
            continue
        if spec["datatype"] in ("float", "integer"):
            # Integers are range-checked too: an out-of-range value that reached the wire
            # would come back refused by the DRIVER, which names the wrong kind of fault.
            try:
                value = float(value) if spec["datatype"] == "float" else int(value)
            except (TypeError, ValueError):
                raise refusals.Refused(
                    "bad-parameter",
                    f"{name} must be " + ("a number" if spec["datatype"] == "float"
                                          else "a whole number")) from None
            rng = spec.get("range")
            if rng and ".." in rng:
                lo, hi = (float(x) for x in rng.split(".."))
                if not lo <= value <= hi:
                    raise refusals.Refused("out-of-range", f"{name} must be within {rng}, got {value}")
        elif spec["datatype"] == "string":
            # Same omission, other datatype: a declared value set that nothing checked.
            # `range` here is the vendor's own enumeration, "a|b|c".
            rng = spec.get("range")
            if rng and "|" in rng and str(value) not in rng.split("|"):
                raise refusals.Refused("out-of-range",
                              f"{name} must be one of {rng.replace('|', ', ')}, got {value!r}")
        elif spec["datatype"] == "boolean" and not isinstance(value, bool):
            # A web form sends the two words as text. The text "false" is truthy, so it is turned
            # into false here: a driver that cast it would switch the thing on.
            if value not in ("true", "false"):
                raise refusals.Refused("bad-parameter", f"{name} must be true or false, got {value!r}")
            value = value == "true"
        out[name] = value
    return out


def check_preconditions(device: dict[str, typing.Any], action: dict[str, typing.Any]) -> None:
    """Refuse before the wire on what the register can answer, and NAME what it cannot.

    THE FAIL-CLOSED HALF IS THE POINT. An unrecognised precondition raises rather than
    being skipped, so a type declaring a guard this code does not implement breaks loudly
    at the first attempt instead of quietly permitting the thing it was written to stop.
    """
    for pre in action.get("preconditions", []):
        if pre not in _PRECONDITIONS:
            raise refusals.Refused(
                "unknown-precondition",
                f"{device['name']}: the action declares a precondition this door does not "
                f"implement ({pre!r}). Refusing rather than ignoring it — a guard nothing "
                f"enforces is why this check exists. Known: "
                f"{', '.join(sorted(_PRECONDITIONS))}")
        if pre == "controllable" and not device.get("controllable"):
            raise refusals.Refused("not-controllable",
                          f"{device['name']} is marked not controllable — {device.get('notes') or 'no reason recorded'}")
        if pre == "routable" and not device.get("routes"):
            raise refusals.Refused("inventory-only", f"{device['name']} has no route")
