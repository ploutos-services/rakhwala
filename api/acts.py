"""The act as one queue entry: the `requires` reads, the write, the settle and the verify, each exchange under the reach's lock and the
settle outside it.
"""
import asyncio
import time

import exchanges
import fresh_reads
import listings
import owner
import reaches as _reaches


def default_deadline(plan):
    """`deadline`'s DEFAULT for an act sent with none: the action's per-reach ceiling less
    the terms after the write take; None — never dropped — where the ceiling is absent."""
    import act
    import ceilings
    rt = owner.runtime()
    reach = rt.get(plan["reach"]) if rt else None
    if reach is None or reach.depth is None or plan["driver"].get("wire") not in act.WIRES:
        return None
    got = ceilings.action(act.wire_kind(plan["driver"]["wire"]), plan["action"], reach.depth,
                          reach.listing_houses,
                          plan["driver"].get("session") in ("held", "held-loop"))
    return None if got is None else got["deadline_default"]


class Deadline:
    """A span in seconds from the door's receipt of the act — never an instant, so no
    caller's clock enters the test."""

    def __init__(self, seconds, received=None):
        base = time.monotonic() if received is None else received
        self.at = None if seconds is None else base + float(seconds)

    def passed(self):
        return self.at is not None and time.monotonic() > self.at


async def act_entry(plan, wait=True, deadline=None):
    """The act: the reach's queue slot, the device token from write to verify, the `requires`
    read and the write each one exchange under the lock, the settle awaited outside it, the
    verify one exchange more. Runs on a task of the door's own."""
    import act
    import refusals
    rt = owner.runtime()
    reach = rt.get(plan["reach"])
    if reach is None:
        raise refusals.Refused("not-owner", f"{plan['reach']} is not this instance's reach")
    fresh_reads._admit(reach)
    token = reach.token(plan["device"]["key"])
    held_token = False
    try:
        await token.acquire()
        held_token = True
        # THE REQUIRES READ, live before the write whatever `wait` is. The deadline is
        # tested at every take before the write — the requires read's and the write's — never
        # at the verify's.
        try:
            graded, self_reading = await _requires_async(plan, deadline)
            result = await rt.pool.run(_write_sync, reach, plan, graded, self_reading, deadline)
        except exchanges.DeadlinePassed:
            return _dropped(plan)
        reach.last_write[plan["device"]["key"]] = time.time()
        if result.get("via") == "held connection":
            reach.held_acts += 1
        if not result["accepted"] or not plan["verify_list"]:
            return result
        if not wait:
            result["verify_error"] = "not-waited"
            token.release()
            held_token = False
            return result
        # THE SETTLE IS ON THE LOOP, outside the lock.
        await asyncio.sleep(plan["action"].get("duration_seconds") or 0)
        read = await rt.pool.run(_verify_sync, reach, plan)
        out = act.verify(plan, result, read)
        if out.get("state") is not None:
            out["state"] = _triples(plan, out["state"])
        return out
    finally:
        if held_token:
            token.release()
        reach.release()


def _dropped(plan):
    return {"device": plan["device"]["name"], "verb": plan["verb"], "accepted": False,
            "reason": "deadline", "verified": None, "verify_error": None, "ledger_ref": None,
            "state": None, "_dest": None}


def _write_sync(reach, plan, graded, self_reading, deadline=None):
    import act
    return exchanges._on_reach(reach, act.write, plan, graded, self_reading, deadline=deadline)


def _verify_sync(reach, plan):
    import act
    import gateway_members
    import refusals
    device, name = plan["device"], plan["route"]["driver"]
    tmpl = gateway_members.members_templates().get(reach.key)
    if name == "hue" and tmpl and "members" in listings._type_fields(device.get("type")):
        # A COMMAND TO THE WHOLE BRIDGE IS VERIFIED BY ONE MEMBERS READ, held as the cycle's is.
        try:
            reach.last_answered[device["key"]] = listings._take_members(reach, tmpl)["at"]
        except refusals.Unreachable as e:
            return None, refusals.Refused("unreachable", str(e))
        listings._gateway_from_members(reach, device)
        listings._lamps_from_members(reach, name)
        return reach.readings[(device["key"], name)]["state"], None
    got = exchanges._on_reach(reach, act._verify_read, plan)
    live, refused = got
    if refused is None:
        reach.readings[(plan["device"]["key"], plan["route"]["driver"])] = {
            "at": time.time(), "as_of": _reaches.now_iso(), "state": live, "error": None}
        reach.last_answered[plan["device"]["key"]] = time.time()
    return got


def _triples(plan, live):
    """The verify read as the door serves a reading: (value, as_of, source) per field."""
    if not isinstance(live, dict):
        return live
    at = _reaches.now_iso()
    return {k: {"value": v, "as_of": at, "source": plan["route"]["driver"]}
            for k, v in live.items()}


async def _requires_async(plan, deadline=None):
    """Each `requires` entry read live before the write — on the reach's queue entry the act
    already holds, a pool token and one exchange each. A target under another act's token
    waits behind that act's verify."""
    import act
    import lookup
    import refusals
    device, action, route = plan["device"], plan["action"], plan["route"]
    graded, self_reading = [], None
    marked = bool(action.get("physical_access"))
    for spec in action.get("requires") or []:
        if not isinstance(spec, dict) or not {"device", "field", "equals"} <= set(spec):
            raise refusals.Refused(
                "unknown-precondition",
                f"{device['name']}: a requires entry this door cannot evaluate: {spec!r}")
        target = act._resolve_required_device(spec, device, route)
        field = spec["field"]
        carried = act._carries(target)
        if carried is not None and field not in carried:
            if marked:
                raise refusals.Refused(
                    "not-carried",
                    f"{device['name']}: {action['verb']!r} is a physical-access verb and "
                    f"requires {target['name']}.{field}, which its route's driver does not "
                    f"carry — a physical-access verb never fires on a precondition it cannot "
                    f"read")
            graded.append({"device": target["name"], "field": field, "equals": spec["equals"],
                           "verdict": "not-carried"})
            continue
        troute = lookup.pick_route(target)
        treach = owner.runtime().get(troute.get("reach"))
        if target["key"] != device["key"] and treach is not None:
            tok = treach.tokens.get(target["key"])
            if tok is not None and tok.locked():
                async with tok:
                    pass
        try:
            reading, _how = await fresh_reads.fresh_reading(
                target, troute, floor=not marked,
                entered=(troute.get("reach") == plan["reach"]), deadline=deadline)
        except refusals.Refused as e:
            raise refusals.Refused(
                "stale-precondition",
                f"{device['name']}: the requires read of {target['name']}.{field} could not "
                f"be taken ({e.reason}: {e.detail})") from e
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
