"""The owner's process: what `rakhwala.py api` holds for every reach it owns.

    the cycle        a reach's loop body: its gateway's `members` where it is a routed gateway's,
                     then each route on the reach of each device the composition puts there,
                     one exchange at a time under the reach's lock, on its held session.
    held state       per device a reading per route, served per field as (value, as_of,
                     source) with the type's max_age_seconds; `not-carried` where the route's
                     driver does not carry a field; `<driver>: unanswered` where the route has
                     not answered since start.
    the composition  reads the members readings the loops hold; a reading absent or aged past
                     its max_age_seconds is that family's loss, named.
    fresh            `state(key, fresh=true)` and every read on an act's path: an entry on the
                     reach's queue, a pool token, then one exchange under the lock. Inside the
                     reach's `min_period_seconds` of its last answered read of the key (counted
                     after the last write the door sent it) a fresh or `requires` read is served
                     the held reading, the floor named — never a verify read, never the
                     `requires` read of a physical-access action.

Nothing here runs in a process that owns no reach.
"""
import asyncio
import time
import typing

import reaches as _reaches

import fault_log

logger = fault_log.logger

RUNTIME: dict[str, typing.Any] = {"rt": None}


def runtime():
    return RUNTIME["rt"]


# ── the loop body ────────────────────────────────────────────────────────────────────────────

def _devices_on(reach_key, rows):
    return [d for d in rows if any(r.get("reach") == reach_key for r in d.get("routes") or [])]


def _period(reach_key, devs):
    import register
    import register_validate
    try:
        got = register_validate.derived_periods(register.device_types(), register.drivers(),
                                                devs, register_store_reaches())
    except Exception:
        logger.exception("owner: period")
        return None
    return (got.get(reach_key) or {}).get("period")


def register_store_reaches():
    import register_store
    return register_store.reaches()


def _type_fields(type_name):
    import register
    t = next((t for t in register.device_types() if t.get("type") == type_name), None) or {}
    return {f.get("field"): f for f in t.get("state") or []}


def _sleeps(type_name):
    import register
    t = next((t for t in register.device_types() if t.get("type") == type_name), None) or {}
    return bool(t.get("sleeps"))


class BadAnswer(RuntimeError):
    """A vendor answered, and not with what was asked."""


class DeadlinePassed(Exception):
    """An act's entry reached the lock past its deadline, at a take before the write."""


def _on_reach(reach, fn, *args, deadline=None):
    """Run one wire exchange on the reach's lock, handing its held session and its recorder to the
    wire. A `deadline` is tested at the take — once the lock is held, before the exchange."""
    import act

    def provider(sign_in, values):
        return reach.held_session(sign_in, dict(values, mint=mint_inputs()))

    def run():
        if deadline is not None and deadline.passed():
            raise DeadlinePassed()
        act._SESSION.provider = provider
        act._SESSION.recorder = reach.recorder
        try:
            got = fn(*args)
        except Exception as e:
            # THE WIRE DECIDES WHAT AN ERROR COSTS THE SESSION: the held session is dropped
            # on a lost session and on a lockout, its cause carried to the reach; an unanswered
            # exchange keeps it. No arm drops a session on an error it was not told is a lost one.
            logger.exception("owner: run")
            cost = getattr(e, "cost", None)
            if cost in ("session-lost", "locked-out"):
                reach.drop_session(cost)
            reach.note_until(e)
            raise
        finally:
            act._SESSION.provider = None
            act._SESSION.recorder = None
        answered = getattr(reach.session, "answered", None)
        if callable(answered):
            answered()
        return got
    return reach.exchange(run)


def cycle(reach):
    """One refresh cycle. True when every exchange answered, False when one did not, None when
    the reach cannot cycle yet (the composition that puts devices on it has not held)."""
    import act
    import register
    try:
        templates = register.members_templates()
    except Exception as e:   # not yet
        logger.exception("owner: cycle")
        reach.last_error = f"the register hold: {e}"
        return None
    if not reach.cycles:
        # A FIRST CYCLE WAITS FOR THE SWEEP'S ROWS BEFORE IT OPENS A DEVICE: a members read
        # that needs them and finds nothing held is not a gateway that did not answer.
        try:
            register._sweep_rows()
        except register.Unreachable as e:
            reach.last_error = f"the composition: {e}"
            return None
    # THE REACH'S LAST ERROR IS THE LAST COMPLETED CYCLE'S, written by this cycle.
    reach.last_error = None
    if reach.waiting():
        # THE HOUR AFTER A REFUSED TOKEN: no read and no refresh on the reach's cycle.
        reach.last_error = (f"token-wait: nothing is sent on {reach.key} until "
                            f"{_reaches.now_iso(reach.wait_until)}")
        return False
    answered = True
    members_read = False
    tmpl = templates.get(reach.key)
    if tmpl:
        try:
            _take_members(reach, tmpl)
            members_read = True
        except Exception as e:
            logger.exception("owner: cycle")
            reach.members_error = f"{type(e).__name__}: {e}"
            reach.last_error = reach.members_error
            answered = False
            if _stops_cycle(e):
                return False
    try:
        rows, _lost = register.devices_partial()
    except (register.Unreachable, register.NotConfigured) as e:
        reach.last_error = f"the composition: {e}"
        # Not yet able to cycle the devices — unless this cycle's own members read failed.
        return None if answered else False
    devs = _devices_on(reach.key, rows)
    failures = []
    # THE DEPTH, from the reach's own held inputs: its device count plus one — derived when
    # those inputs first hold (a routed gateway's members reading, the device rows otherwise),
    # and re-derived at every cycle after. Before that the reach's entries are `warming`.
    rt = reach.runtime
    if not tmpl or reach.members is not None:
        rt.set_depth(reach, register.derived_depths(devs).get(reach.key, 1))
    reach.period = _period(reach.key, devs)
    drivers = {d["driver"]: d for d in register.drivers()}
    epoch_answered = reach._prev_answered
    # A PUSHED REACH: its confirmation read, its stream's bound and its subscriptions,
    # on the held session, before the per-device reads that serve from it.
    if any(drivers.get(r.get("driver"), {}).get("wire") == "adc"
           for d in devs for r in d.get("routes") or [] if r.get("reach") == reach.key):
        try:
            _alarm_cycle(reach, devs, drivers)
        except Exception as e:
            logger.exception("owner: cycle")
            reach.last_error = f"{type(e).__name__}: {e}"
            reach.drop_session()
            return False
    started = reach.cycle_started or time.time()
    listed = {}
    if not tmpl:
        # THE ACCOUNT-LISTING REACHES: one listing a cycle on the held session, serving
        # every device on the reach from its answer — the driver row's `list` verb, no per-device
        # call.
        for driver_name in sorted({r["driver"] for d in devs for r in d.get("routes") or []
                                   if r.get("reach") == reach.key and r.get("kind") == "direct"
                                   and act.lists(drivers.get(r.get("driver")))}):
            try:
                listed[driver_name] = _take_listing(reach, drivers[driver_name], devs)
            except Exception as e:
                logger.exception("owner: cycle")
                listed[driver_name] = e
                answered = False
                failures.append(e)
                reach.last_error = _last_error(failures, driver_name)
                if _stops_cycle(e):
                    return False
    if hasattr(reach.session, "on_event"):
        # THE OUTPUTS AN EVENT CAN STAMP, from this cycle's devices.
        reach.event_keys = {int(str(r["gateway_id"] if r.get("gateway_id") is not None
                                    else (d.get("ids") or {}).get("gateway_id"))): (d["key"], r["driver"])
                            for d in devs for r in d.get("routes") or []
                            if r.get("reach") == reach.key and r.get("kind") == "direct"
                            and str(r.get("gateway_id") if r.get("gateway_id") is not None
                                    else (d.get("ids") or {}).get("gateway_id")).isdigit()}
    for d in devs:
        # A ROUTED GATEWAY'S OWN ROW IS ANSWERED BY ITS MEMBERS READ: its reading is the
        # members reading the cycle took above, never a device read by its driver — and, where
        # its driver row declares a `gateway` verb, that row's own read beside it, when due.
        if tmpl and "members" in _type_fields(d.get("type")):
            if reach.members is not None:
                reach.last_answered[d["key"]] = reach.members["at"]
                _gateway_from_members(reach, d)
            try:
                _gateway_read(reach, d, drivers, started)
            except Exception as e:
                # A FAILED GATEWAY READ KEEPS WHAT IS HELD, to its age: named on the
                # reading, and the reach's red only where it ends the cycle.
                logger.exception("owner: cycle")
                _gateway_failed(reach, d, drivers, e)
                if _stops_cycle(e):
                    answered = False
                    failures.append(e)
                    reach.last_error = _last_error(failures, d["key"])
                    return False
            continue
        for route in d.get("routes") or []:
            if route.get("reach") != reach.key or route.get("kind") != "direct":
                continue
            driver = drivers.get(route.get("driver"))
            if driver is None:
                continue
            key = (d["key"], route["driver"])
            if tmpl and _from_members(reach, d, route):
                # A MEMBER SERVED FROM ITS GATEWAY'S MEMBERS ANSWER: no per-member request.
                continue
            if route["driver"] in listed:
                _from_listing(reach, d, route, listed[route["driver"]])
                continue
            try:
                address = act._address(driver, d, route)
                # RETRY IS PER CYCLE, AND THE WIRE'S: every exchange is sent once; the one
                # re-send is the wire's own re-login arm. The loop re-sends nothing.
                st = _on_reach(reach, act._state, driver, address, d, route)
                reach.readings[key] = {"at": time.time(), "as_of": _reaches.now_iso(),
                                       "state": st, "error": None}
                reach.last_answered[d["key"]] = time.time()
                reach.asleep.discard(d["key"])
                # THE COMPOSITION SERVES DECLARED FIELDS ONLY: a key the driver served
                # that the type does not declare is dropped and counted for `--check`.
                if isinstance(st, dict):
                    extra = sorted(set(st) - set(_type_fields(d.get("type"))))
                    if extra:
                        reach.undeclared[d.get("type")] = extra
            except Exception as e:
                logger.exception("owner: cycle")
                prev = reach.readings.get(key) or {}
                reach.readings[key] = dict(prev, error=f"{type(e).__name__}: {e}",
                                           error_at=time.time())
                # A DEVICE THAT SLEEPS IS NOT A SLOW VENDOR: on a route whose endpoint is
                # the device — a LAN route — and whose every device sleeps, an unanswered exchange
                # is reported asleep, never the reach's red. Its cloud route is graded as any.
                if _sleeps(d.get("type")) and not reach.key.startswith("cloud:"):
                    reach.asleep.add(d["key"])
                else:
                    answered = False
                    failures.append(e)
                    reach.last_error = _last_error(failures, d["key"])
                if _stops_cycle(e):
                    # LOCKED OUT, OR THE TOKEN'S HOUR: nothing more is sent in the cycle, and the
                    # reach is red by name.
                    return False
            # META: at start, on the first answering cycle after an unanswered one, and
            # on every answering cycle while the identity read itself has not answered.
            _meta(reach, d, driver, route, epoch_answered)
    # HISTORY IS QUEUED AFTER THE CYCLE'S GATEWAY READ, from this cycle's own
    # answered members read.
    if members_read:
        _queue_history(reach, devs, drivers, started)
    reach.ceilings = _ceilings(reach, devs, drivers)
    return answered


def _history_every(type_name):
    """The least `history_seconds` of a type's fields, and those fields; (None, ()) for none."""
    fields = {n: f for n, f in _type_fields(type_name).items()
              if isinstance(f.get("history_seconds"), (int, float))}
    if not fields:
        return None, ()
    return min(f["history_seconds"] for f in fields.values()), tuple(sorted(fields))


def _held_tz(reach, devs):
    """The gateway row's held `tz` reading on the reach: (value, the instant it was read, its
    max_age_seconds), or None where no row on the reach declares `tz`."""
    for d in devs:
        spec = _type_fields(d.get("type")).get("tz")
        if spec is None:
            continue
        for r in d.get("routes") or []:
            if r.get("reach") != reach.key:
                continue
            got = reach.readings.get((d["key"], r.get("driver"))) or {}
            st: dict = got["state"] if isinstance(got.get("state"), dict) else {}
            if "tz" in st or got.get("at"):
                return st.get("tz"), got.get("at"), spec.get("max_age_seconds")
        return None, None, spec.get("max_age_seconds")
    return None


def _queue_history(reach, devs, drivers, started):
    """One cycle's history rows, queued as one call on the reach's writer."""
    import act
    import history
    due = []
    for d in devs:
        every, fields = _history_every(d.get("type"))
        if every is None:
            continue
        route = next((r for r in d.get("routes") or [] if r.get("reach") == reach.key
                      and r.get("kind") == "direct"), None)
        if route is None:
            continue
        due.append((d, route, every, fields))
    if not due:
        return
    w = reach.history
    if w is None:
        w = reach.history = history.Writer(reach.key)
    w.set_period(reach.period)
    held = _held_tz(reach, devs)
    tz, tz_at, tz_age = held if held is not None else (None, None, None)
    if not tz or tz_at is None:
        w.tz_aged(None, f"{reach.key}: no tz held for its gateway row — no history row queued")
        return
    if isinstance(tz_age, (int, float)) and started - tz_at > tz_age:
        w.tz_aged(tz_at + tz_age, f"{reach.key}: tz past its {tz_age}s max_age_seconds since "
                                  f"{_reaches.now_iso(tz_at + tz_age)} — no history row queued")
        return
    w.tz_ok()
    value, as_of = reach.members["value"], reach.members["as_of"]
    rows = []
    for d, route, every, fields in due:
        if not w.due(d["key"], started, every):
            continue
        got, serves = act.member_reading(route["driver"], value, d["key"])
        if not serves or not isinstance(got, dict):
            continue
        rows.append({"key": d["key"], "as_of": as_of, "tz": tz,
                     "values": {f: got.get(f) for f in fields}})
    if rows:
        w.queue(rows, started)


def _take_members(reach, tmpl, deadline=None):
    """One members read on the reach — the cycle's, or a fresh read's — held as the one copy."""
    import register
    value = _on_reach(reach, register.read_members, tmpl, deadline=deadline)
    prev = reach.members
    if prev is not None and prev["value"] == value:
        # THE SAME MEMBERS, RE-STAMPED IN PLACE: the composition's memo keys on the reading's
        # identity, so an unchanged gateway costs no recomposition.
        prev.update(as_of=_reaches.now_iso(), at=time.time())
    else:
        reach.members = {"value": value, "as_of": _reaches.now_iso(), "at": time.time(),
                         "source": f"{reach.key}: members"}
    reach.members_error = None
    return reach.members


def _take_listing(reach, driver, devs, deadline=None):
    """One account listing on the reach: {gateway id: reading}. The reach keeps the house
    count its last listing spanned — what each later listing costs."""
    import act
    d0, r0 = next((d, r) for d in devs for r in d.get("routes") or []
                  if r.get("reach") == reach.key and r.get("driver") == driver["driver"])
    status, got = _on_reach(reach, act._call, driver, "list", act._address(driver, d0, r0),
                            act._wire_values(driver, d0, r0), reach.key, deadline=deadline)
    if status != 200 or not isinstance(got, dict):
        raise BadAnswer(f"the {driver['driver']} listing answered {status}")
    if got.get("houses") is not None:
        reach.listing_houses = got["houses"]
    return got.get("readings") or {}


def _from_listing(reach, device, route, listing):
    """A device's reading is its row in the reach's listing."""
    key = (device["key"], route["driver"])
    if isinstance(listing, Exception):
        prev = reach.readings.get(key) or {}
        reach.readings[key] = dict(prev, error=f"{type(listing).__name__}: {listing}",
                                   error_at=time.time())
        return
    gid = route.get("gateway_id") if route.get("gateway_id") is not None else \
        (device.get("ids") or {}).get("gateway_id")
    got = listing.get(str(gid))
    if got is None:
        prev = reach.readings.get(key) or {}
        reach.readings[key] = dict(prev, error=f"the {route['driver']} listing carries no "
                                               f"{gid}", error_at=time.time())
        return
    reach.readings[key] = {"at": time.time(), "as_of": _reaches.now_iso(), "state": got,
                           "error": None}
    reach.last_answered[device["key"]] = time.time()


def _from_members(reach, device, route):
    """A member whose driver serves its reading from the members answer (the Enphase CTs): held
    from the reach's members reading, its as_of the reading's. True when so served."""
    import act
    if reach.members is None:
        return False
    got, serves = act.member_reading(route["driver"], reach.members["value"], device["key"])
    if not serves:
        return False
    key = (device["key"], route["driver"])
    if got is None:
        prev = reach.readings.get(key) or {}
        reach.readings[key] = dict(prev, error="the gateway's members answer carries no live "
                                               "reading for it", error_at=time.time())
        return True
    reach.readings[key] = {"at": reach.members["at"], "as_of": reach.members["as_of"],
                           "state": got, "error": None}
    reach.last_answered[device["key"]] = reach.members["at"]
    return True


def _gateway_from_members(reach, device):
    """THE GATEWAY ROW'S OWN FIELDS, counted from the members reading the reach holds: no request."""
    import act
    if reach.members is None:
        return
    for r in device.get("routes") or []:
        if r.get("reach") != reach.key:
            continue
        got = act.gateway_of_members(r.get("driver"), reach.members["value"])
        if got is not None:
            reach.readings[(device["key"], r["driver"])] = {
                "at": reach.members["at"], "as_of": reach.members["as_of"], "state": got,
                "error": None}


def _lamps_from_members(reach, driver_name):
    """EVERY LAMP'S READING FROM THE MEMBERS READING, after a command to the whole bridge: no lamp
    is served as it was before the command until the cycle reaches it."""
    import hue
    import register
    rows, _lost = register.devices_partial()
    for d in _devices_on(reach.key, rows):
        got = hue.lamp_state(reach.members["value"], (d.get("ids") or {}).get("gateway_id"))
        if d.get("type") == "light" and got is not None:
            reach.readings[(d["key"], driver_name)] = {
                "at": reach.members["at"], "as_of": reach.members["as_of"], "state": got,
                "error": None}


def _gateway_route(reach, device, drivers):
    for r in device.get("routes") or []:
        drv = drivers.get(r.get("driver")) or {}
        if r.get("reach") == reach.key and any(c.get("verb") == "gateway"
                                               for c in drv.get("calls") or []):
            return r, drv
    return None, None


def _gateway_due(reach, device, route, started):
    """THE GATEWAY ROW'S OWN READ IS DUE: on every cycle where its driver declares no
    re-read interval; else while nothing is held, or the held reading is past its age, or the
    interval has run since the last ATTEMPT, answered or not — tested on the cycle's start."""
    import act
    every = act.gateway_reread(route["driver"])
    if every is None:
        return True
    held = reach.readings.get((device["key"], route["driver"])) or {}
    if not held.get("state"):
        return True
    fields = _type_fields(device.get("type"))
    ages = [f.get("max_age_seconds") for name, f in fields.items()
            if name in held["state"] and isinstance(f.get("max_age_seconds"), (int, float))]
    if ages and started - held.get("at", 0) > min(ages):
        return True
    last = reach.gateway_attempts.get(device["key"])
    return last is None or started - last >= every


def _gateway_read(reach, device, drivers, started, force=False):
    """The gateway row's `gateway` read, when due — tested and its attempt stamped in the one lock
    take that sends it, with `started` (the cycle's start, or a fresh read's admission). The last
    attempt only moves forward; an answer stamps its fields' as_of with that same instant; a
    failed read keeps what is held."""
    import act
    route, driver = _gateway_route(reach, device, drivers)
    if route is None:
        return False

    def take():
        if not force and not _gateway_due(reach, device, route, started):
            return None
        reach.gateway_attempts[device["key"]] = max(
            started, reach.gateway_attempts.get(device["key"]) or 0)
        status, got = act._call(driver, "gateway", act._address(driver, device, route),
                                act._wire_values(driver, device, route), reach=reach.key)
        return got if status == 200 else None
    got = _on_reach(reach, take)
    if got is None:
        return False
    key = (device["key"], route["driver"])
    reach.readings[key] = {"at": started, "as_of": _reaches.now_iso(started), "state": got,
                           "error": None}
    return True


def _gateway_failed(reach, device, drivers, e):
    route, _drv = _gateway_route(reach, device, drivers)
    if route is not None:
        key = (device["key"], route["driver"])
        reach.readings[key] = dict(reach.readings.get(key) or {}, error=f"{type(e).__name__}: {e}",
                                   error_at=time.time())


def _last_error(failures, key):
    """THE REACH'S LAST ERROR IS THE CYCLE'S: the bare word `sign-in-floor` only when every
    failing read of the cycle met the floor, else the first failure, named."""
    if all(getattr(e, "cost", None) == "sign-in-floor" for e in failures):
        return "sign-in-floor"
    e = next(f for f in failures if getattr(f, "cost", None) != "sign-in-floor")
    return f"{key}: {type(e).__name__}: {e}"


def _ceilings(reach, devs, drivers):
    """THE REACH'S CEILINGS, per type and verb on it, from its kind's constants, its depth
    and its last listing's house count: computed, or `absent` where a term is (a listing kind
    before its first listing)."""
    import act
    import ceilings
    import register
    out: dict = {}
    if reach.depth is None:
        return out
    try:
        types = {t["type"]: t for t in register.device_types()}
    except (register.Unreachable, register.NotConfigured, register_store_unavailable()):
        return out              # nothing held to compute from: no ceilings served, none guessed
    for d in devs:
        for r in d.get("routes") or []:
            drv = drivers.get(r.get("driver"))
            if r.get("reach") != reach.key or drv is None or drv.get("wire") not in act.WIRES:
                continue
            mod = act.wire_kind(drv["wire"])
            for a in (types.get(d.get("type")) or {}).get("actions") or []:
                key = f"{d.get('type')}.{a.get('verb')}"
                if key in out:
                    continue
                got = ceilings.action(mod, a, reach.depth, reach.listing_houses,
                                      drv.get("session") in ("held", "held-loop"))
                out[key] = got if got is not None else "absent"
    return dict(sorted(out.items()))


def register_store_unavailable():
    import register_store
    return register_store.StoreUnavailable


def default_deadline(plan):
    """`deadline`'s DEFAULT for an act sent with none: the action's per-reach ceiling less
    the terms after the write take; None — never dropped — where the ceiling is absent."""
    import act
    import ceilings
    rt = runtime()
    reach = rt.get(plan["reach"]) if rt else None
    if reach is None or reach.depth is None or plan["driver"].get("wire") not in act.WIRES:
        return None
    got = ceilings.action(act.wire_kind(plan["driver"]["wire"]), plan["action"], reach.depth,
                          reach.listing_houses,
                          plan["driver"].get("session") in ("held", "held-loop"))
    return None if got is None else got["deadline_default"]


def _stops_cycle(e):
    """A lockout or a refused token ends the cycle: nothing more is sent on the reach in it."""
    return getattr(e, "cost", None) in ("locked-out", "token-refused", "token-wait")


def mint_inputs():
    """THE MINT'S TWO INPUTS, READ BY THE OWNER: the OTP mailbox's read — a non-driver
    client in a module of its own — and the host's own name, the device name the mint enrols
    under. The alarm.com wire reads neither."""
    import socket

    import otp_mailbox
    return otp_mailbox.read_code, socket.gethostname()


def _alarm_cycle(reach, devs, drivers):
    """cloud:alarm.com: the held controller's one `async_update()`, the stream past its bound
    closed and reopened, the partition, the watched sensor and the doors subscribed."""
    import act
    route_dev = [(d, r) for d in devs for r in d.get("routes") or []
                 if r.get("reach") == reach.key and drivers.get(r.get("driver"), {}).get("wire")
                 == "adc"]
    d0, r0 = route_dev[0]
    values = act._wire_values(drivers[r0["driver"]], d0, r0)
    with reach.lock:
        handle = reach.held_session(act.SIGN_IN["adc"], dict(values, mint=mint_inputs()))
    if handle.expired():
        # The keep-alive task ended: one unanswered cycle; the next session restarts it.
        reach.drop_session()
        raise act.wire_kind("adc").WireError("the keep-alive task ended")
    by_name = {}
    for d, r in route_dev:
        kind = ("partition" if d.get("type") == "alarm-partition" else
                "sensor" if d.get("type") == "sensor" else "door")
        by_name[(kind, r.get("gateway_id"))] = (d["key"], r["driver"])
    handle.event_sink = lambda dev: _alarm_event(reach, handle, dev, by_name)
    # THE CONFIRMATION READ IS ONE EXCHANGE, under the reach's lock like any other.
    reach.exchange(lambda: handle.run(handle.owner.update()))
    if not handle.owner.subscribed:
        handle.call(handle.owner.subscribe,
                    {"sensor": [n for (k, n) in by_name if k == "sensor"],
                     "door": [n for (k, n) in by_name if k == "door"]})
    handle.run(handle.owner.bound_stream())
    reach.stream = {"reopens": handle.owner.stream_reopens, "mints": handle.owner.mints,
                    "mint_error": handle.owner.mint_error,
                    "subscribed": list(handle.owner.subscribed)}


def _pushed_event(reach, oid, value, at):
    """A HELD CONNECTION'S EVENT: an unsolicited `~OUTPUT` stamped to its key the
    moment it arrives — its latency is the processor's, never the polling period."""
    hit = (getattr(reach, "event_keys", None) or {}).get(oid)
    if hit is None:
        return
    reach.readings[hit] = {"at": at, "as_of": _reaches.now_iso(at), "state": {"level": value},
                           "error": None, "event": True}
    reach.last_answered[hit[0]] = at


def _alarm_event(reach, handle, device, by_name):
    """A pushed event stamps the key it changes."""
    devs = handle.owner.controller.devices
    if device in devs.partitions.values():
        kind, name = "partition", None
    elif device in devs.garage_doors.values():
        kind, name = "door", device.name
    else:
        kind, name = "sensor", device.name
    hit = next((v for (k, n), v in by_name.items() if k == kind and (name is None or n == name)),
               None)
    if hit is None:
        return
    reach.readings[hit] = {"at": time.time(), "as_of": _reaches.now_iso(),
                           "state": {"state": device.state.name if device.state is not None
                                     else None},
                           "error": None, "event": True}
    reach.last_answered[hit[0]] = time.time()


def _meta(reach, device, driver, route, prev_answered):
    import act
    import identity
    if route.get("driver") not in identity.PROBES:
        return
    fields = [f for f, spec in _type_fields(device.get("type")).items()
              if spec.get("freshness") == "meta" and f in ("model", "serial", "firmware")]
    if not fields:
        return
    held = reach.meta.get(device["key"])
    read_now = held is None or not held.get("answered") or prev_answered is False
    if not read_now:
        return
    try:
        address = act._address(driver, device, route)
        status, got = _on_reach(reach, act._call, driver, "identity", address, {}, reach.key)
        if status != 200 or not isinstance(got, dict):
            raise BadAnswer(f"the identity call answered {status}")
        reach.meta[device["key"]] = {"answered": True, "as_of": _reaches.now_iso(),
                                     "source": got.get("source"),
                                     "fields": {f: got.get(f) for f in fields}}
    except Exception as e:
        logger.exception("owner: meta")
        reach.meta[device["key"]] = dict(held or {}, answered=False,
                                         error=f"{route.get('driver')} identity read: "
                                               f"{type(e).__name__}: {e}")


# ── the members source the composition reads ────────────────────────────────────────────────

class _HeldMembers:
    """register.MEMBERS_SOURCE['held'] in the owner: a reach's members reading, refused by
    name when absent or aged past the gateway type's max_age_seconds."""

    def __init__(self, rt):
        self.rt = rt

    def stamp(self):
        return self.rt.stamp()

    def __call__(self, reach_key):
        import register
        reach = self.rt.get(reach_key)
        if reach is None:
            raise register.NotOurs(f"{reach_key} is {register.ANOTHER_SERVERS} reach, so no "
                                   f"members reading is held for it")
        got = reach.members
        if got is None:
            raise register.Unreachable(
                f"{reach_key}: no members reading held"
                + (f" — {reach.members_error}" if reach.members_error else " yet"))
        age = time.time() - got["at"]
        limit = members_max_age()
        if age > limit:
            raise register.Unreachable(
                f"{reach_key}: the members reading is {int(age)}s old, past its "
                f"{limit}s max_age_seconds"
                + (f" — {reach.members_error}" if reach.members_error else ""))
        return got["value"]


def members_max_age():
    """The `members` field's max_age_seconds, as the gateway types declare it: the least
    of them, so no gateway's reading is served past its own type's age."""
    import register
    try:
        ages = [f.get("max_age_seconds") for t in register.device_types()
                for f in t.get("state") or [] if f.get("field") == "members"
                and isinstance(f.get("max_age_seconds"), (int, float))]
    except Exception:
        logger.exception("owner: members_max_age")
        ages = []
    return min(ages) if ages else MEMBERS_MAX_AGE_SECONDS


# What a held members reading is graded against when no gateway type declares a `members` age —
# the seed's own number for every gateway type, used only where the types cannot be read.
MEMBERS_MAX_AGE_SECONDS = 600


# ── held state, per field ───────────────────────────────────────────────────────────────────

def _carries(driver_row, type_name, fields):
    import register_validate
    return register_validate._carried(driver_row, type_name, fields)


def _vendor_stamp(reading, field):
    """WHERE THE VENDOR STAMPS A VALUE, `as_of` IS THE VENDOR'S STAMP: a driver reading's
    `<p>_as_of` stamps every field whose name begins with `<p>` (the oven's `state_as_of` stamps
    `state`, its `cavity_as_of` stamps `cavity_temp_f`, its `cooktop_as_of` stamps `cooktop` and
    `cooktop_raw`). None where the vendor gives no stamp: the read time stands."""
    if not isinstance(reading, dict):
        return None
    for k, v in reading.items():
        if k.endswith("_as_of") and v and field.startswith(k[:-len("_as_of")]):
            return v
    return None


def held_state(device):
    """state(key) from memory: per field the preferred route's reading where its driver carries
    the field, else another route's; `not-carried` where no route carries it."""
    import register
    rt = runtime()
    fields = _type_fields(device.get("type"))
    drivers = {d["driver"]: d for d in register.drivers()}
    routes = [r for r in device.get("routes") or [] if r.get("kind") == "direct"]
    routes.sort(key=lambda r: not r.get("preferred"))
    out, values = {}, {}
    for name, spec in fields.items():
        if spec.get("freshness") == "meta":
            continue
        cell = None
        if name == "members":
            # A GATEWAY ROW'S `members` IS SERVED FROM THE MEMBERS READING — value, as_of,
            # source — whatever its route carries.
            cell = _members_cell(device, routes, rt)
            if cell is not None:
                cell["max_age_seconds"] = spec.get("max_age_seconds")
                out[name] = cell
                values[name] = cell["value"]
                continue
        for r in routes:
            if name not in _carries(drivers.get(r.get("driver")), device.get("type"), fields):
                continue
            reach = rt.get(r.get("reach")) if rt else None
            got = (reach.readings.get((device["key"], r["driver"])) if reach else None) or {}
            if got.get("state") is None and not got.get("at"):
                cell = {"value": None, "as_of": None, "source": f"{r['driver']}: unanswered"}
                continue
            st = got.get("state") or {}
            cell = {"value": st.get(name) if isinstance(st, dict) else None,
                    "as_of": _vendor_stamp(st, name) or got.get("as_of"), "source": r["driver"]}
            break
        if cell is None:
            cell = {"value": None, "as_of": None, "source": "not-carried"}
        cell["max_age_seconds"] = spec.get("max_age_seconds")
        out[name] = cell
        values[name] = cell["value"]
    # meta, from the reach's identity read
    for r in routes:
        reach = rt.get(r.get("reach")) if rt else None
        m = (reach.meta.get(device["key"]) if reach else None) or {}
        for f, v in (m.get("fields") or {}).items():
            if f in fields:
                out[f] = {"value": v, "as_of": m.get("as_of"), "source": m.get("source"),
                          "max_age_seconds": None}
                values[f] = v
    route = routes[0] if routes else None
    return {"device": device["name"], "type": device["type"],
            "route": {"kind": route["kind"], "driver": route.get("driver")} if route else None,
            "state": values, "fields": out,
            "staleness": {f: s.get("staleness") for f, s in fields.items()}}


def _members_cell(device, routes, rt):
    for r in routes:
        reach = rt.get(r.get("reach")) if rt else None
        if reach is None:
            continue
        got = reach.members
        if got is None:
            return {"value": None, "as_of": None, "source": f"{r.get('driver')}: unanswered"}
        return {"value": got["value"], "as_of": got["as_of"], "source": got["source"]}
    return None


def route_state(device, driver_name):
    """`state(key, driver=<driver>)`: ONE ROUTE's held reading as it is — the
    fields that route's driver carries for the type, each (value, as_of, source) — anonymous,
    held, no vendor paid. The read `record` makes for the device-layer half."""
    import register
    rt = runtime()
    route = next((r for r in device.get("routes") or []
                  if r.get("driver") == driver_name and r.get("kind") == "direct"), None)
    if route is None:
        raise register.Refused("no-such-route", f"{device.get('key')} has no route through "
                                                f"{driver_name!r}")
    reach = rt.get(route.get("reach")) if rt else None
    if reach is None:
        raise register.Refused("not-owner", f"{route.get('reach')} is not this instance's reach")
    fields = _type_fields(device.get("type"))
    drv = {d["driver"]: d for d in register.drivers()}.get(driver_name)
    carried = _carries(drv, device.get("type"), fields)
    got = reach.readings.get((device["key"], driver_name)) or {}
    st: dict = got["state"] if isinstance(got.get("state"), dict) else {}
    out = {}
    for name in carried:
        spec = fields.get(name) or {}
        if name == "members":
            cell = _members_cell(device, [route], rt) or {}
        elif not got.get("at"):
            cell = {"value": None, "as_of": None, "source": f"{driver_name}: unanswered"}
        else:
            cell = {"value": st.get(name), "as_of": _vendor_stamp(st, name) or got.get("as_of"),
                    "source": driver_name}
        cell["max_age_seconds"] = spec.get("max_age_seconds")
        out[name] = cell
    return {"device": device.get("name"), "key": device.get("key"), "type": device.get("type"),
            "route": {"driver": driver_name, "reach": route.get("reach")}, "fields": out,
            **({"error": got.get("error")} if got.get("error") else {})}


def recording():
    """recording(): per owned reach, the latest raw answer per recording key,
    each with its own `as_of`, substituted."""
    rt = runtime()
    if rt is None:
        return {"reaches": {}}
    return {"reaches": {k: r.recorder.served() for k, r in sorted(rt.reaches.items())}}


def keyless_state():
    """state() with no key: every held reading of every device, the partial shape — and
    each key of a lost family served `(null, null, "<family>: <reason>")`. A device of
    another server's reach is served `(null, null, "another server's: <reach>")`."""
    import register
    rows, lost = register.devices_partial()
    readings = {}
    for d in rows:
        reach = register.elsewhere(d)
        readings[d["key"]] = held_state(d)["fields"] if reach is None else _empty_cells(
            d.get("type"), f"{register.ANOTHER_SERVERS}: {reach}")
    readings.update(lost_family_cells(rows, lost))
    return {"readings": readings, "another_servers": register.another_servers(),
            "lost": [{"family": u["family"], "reason": u["detail"], "types": u["categories"]}
                     for u in lost]}


def _empty_cells(type_name, why):
    return {name: {"value": None, "as_of": None, "source": why,
                   "max_age_seconds": spec.get("max_age_seconds")}
            for name, spec in _type_fields(type_name).items() if spec.get("freshness") != "meta"}


def lost_family_cells(rows, lost):
    """A LOST FAMILY'S KEYS: every store row not composed with a route on one of
    a lost entry's reaches, one cell per type field, each `(null, null, "<family>: <reason>")` —
    so a rule deciding on one records `no-reading` with that reason instead of meeting no key."""
    import register_store
    if not lost:
        return {}
    composed = {d.get("key") for d in rows}
    try:
        raw = register_store._rows()
    except Exception:   # nothing held
        logger.exception("owner: lost_family_cells")
        return {}
    types = {}
    for d in raw.get("devices") or []:
        n = register_store._norm(d)
        types[register_store._pick(n, "key")] = register_store._pick(n, "type")
    out = {}
    for r in raw.get("routes") or []:
        n = register_store._norm(r)
        key, reach = register_store._pick(n, "device_key"), register_store._pick(n, "reach")
        if not key or key in composed or key in out:
            continue
        gone = next((u for u in lost if reach and reach in (u.get("reaches") or [])), None)
        if gone is None:
            continue
        out[key] = _empty_cells(types.get(key), f"{gone.get('family')}: {gone.get('detail')}")
    return out


# ── fresh reads and the floor ────────────────────────────────────────────────────────────────

def _floor_holds(reach, device_key, now=None):
    floor = (register_store_reaches().get(reach.key) or {}).get("min_period_seconds")
    if not floor:
        return False
    last = reach.last_answered.get(device_key)
    if last is None:
        return False
    wrote = reach.last_write.get(device_key)
    if wrote is not None and wrote >= last:
        return False
    return (now or time.time()) - last < float(floor)


def _fresh_read_sync(reach, driver, device, route, deadline=None, started=None):
    import act
    import register
    tmpl = register.members_templates().get(reach.key)
    if tmpl and "members" in _type_fields(device.get("type")):
        # A GATEWAY ROW'S FRESH READ: one fresh members read, and that row's `gateway` read
        # beside it when due under its own rule, the attempt stamped with this read's admission —
        # never the driver's `read` verb on the row.
        got = _take_members(reach, tmpl, deadline)
        reach.last_answered[device["key"]] = got["at"]
        _gateway_from_members(reach, device)
        drivers = {d["driver"]: d for d in register.drivers()}
        try:
            _gateway_read(reach, device, drivers, started or time.time())
        except Exception as e:
            logger.exception("owner: fresh_read_sync")
            _gateway_failed(reach, device, drivers, e)
            if _stops_cycle(e):
                raise
        return held_state(device)["state"]
    if not tmpl and act.lists(driver):
        # A LISTING REACH'S FRESH READ IS ONE LISTING — the verify after a write included —
        # every device of the reach re-stamped from it.
        rows, _lost = register.devices_partial()
        devs = _devices_on(reach.key, rows)
        listing = _take_listing(reach, driver, devs, deadline)
        for d in devs:
            for r in d.get("routes") or []:
                if r.get("reach") == reach.key and r.get("driver") == driver["driver"]:
                    _from_listing(reach, d, r, listing)
        return (reach.readings.get((device["key"], route["driver"])) or {}).get("state")
    if tmpl:
        _, serves = act.member_reading(route["driver"], None, device["key"])
        if serves:
            # A MEMBER SERVED FROM THE MEMBERS ANSWER: its fresh read is one members read.
            got = _take_members(reach, tmpl, deadline)
            _from_members(reach, device, route)
            reach.last_answered[device["key"]] = got["at"]
            st, _ = act.member_reading(route["driver"], got["value"], device["key"])
            return st
    address = act._address(driver, device, route)
    st = _on_reach(reach, act._state, driver, address, device, route, deadline=deadline)
    reach.readings[(device["key"], route["driver"])] = {
        "at": time.time(), "as_of": _reaches.now_iso(), "state": st, "error": None}
    reach.last_answered[device["key"]] = time.time()
    return st


async def fresh_reading(device, route, floor=True, entered=False, deadline=None):
    """One live read of `device` through `route`: an entry on the reach's queue (unless the
    caller already holds one), a pool token, one exchange. Inside the floor, the held reading
    with the floor named."""
    import register
    rt = runtime()
    reach = rt.get(route.get("reach"))
    if reach is None:
        raise register.Refused("not-owner", f"{route.get('reach')} is not this instance's reach")
    if floor and _floor_holds(reach, device["key"]):
        got = reach.readings.get((device["key"], route["driver"])) or {}
        return got.get("state"), {"floor": True, "as_of": got.get("as_of"),
                                   "source": f"{reach.key}: floor"}
    driver = {d["driver"]: d for d in register.drivers()}[route["driver"]]
    if not entered:
        _admit(reach)
    try:
        st = await rt.pool.run(_fresh_read_sync, reach, driver, device, route, deadline,
                               time.time())
    finally:
        if not entered:
            reach.release()
    return st, {"floor": False, "as_of": _reaches.now_iso(), "source": route["driver"]}


def _admit(reach):
    import register
    if reach.waiting():
        # AN ACT OR A FRESH READ INSIDE THE HOUR IS REFUSED BY NAME, BEFORE THE WIRE.
        raise register.Refused(
            "token-wait", f"{reach.key}: a refused token or refresh — nothing is sent on the "
                          f"reach until {_reaches.now_iso(reach.wait_until)}")
    try:
        reach.admit()
    except _reaches.Warming as e:
        raise register.Refused("warming", str(e)) from e
    except _reaches.Busy as e:
        raise register.Refused("busy", str(e)) from e


async def fresh_state(device, floor=True):
    """state(key, fresh=true): one queue entry on each reach that carries a field; a route
    that refuses answers its fields `unanswered` beside the other's; refused whole only when
    every route refuses."""
    import register
    register.refuse_elsewhere(device)
    held = held_state(device)
    routes = [r for r in device.get("routes") or [] if r.get("kind") == "direct"]
    refusals, answered = [], 0
    for r in routes:
        reach = runtime().get(r.get("reach"))
        if reach is None:
            continue
        tok = reach.tokens.get(device["key"])
        if tok is not None and tok.locked():
            # A read never takes the token; it waits behind an act's verify.
            async with tok:
                pass
        try:
            await fresh_reading(device, r, floor=floor)
            answered += 1
        except register.Refused as e:
            refusals.append(e)
            continue
    if routes and not answered and refusals:
        raise refusals[0]
    out = held_state(device)
    out["fresh"] = True
    return out if answered else held


# ── the act, as one queue entry ─────────────────────────────────────────────────────────────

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
    import register
    rt = runtime()
    reach = rt.get(plan["reach"])
    if reach is None:
        raise register.Refused("not-owner", f"{plan['reach']} is not this instance's reach")
    _admit(reach)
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
        except DeadlinePassed:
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
    return _on_reach(reach, act.write, plan, graded, self_reading, deadline=deadline)


def _verify_sync(reach, plan):
    import act
    import register
    device, name = plan["device"], plan["route"]["driver"]
    tmpl = register.members_templates().get(reach.key)
    if name == "hue" and tmpl and "members" in _type_fields(device.get("type")):
        # A COMMAND TO THE WHOLE BRIDGE IS VERIFIED BY ONE MEMBERS READ, held as the cycle's is.
        try:
            reach.last_answered[device["key"]] = _take_members(reach, tmpl)["at"]
        except register.Unreachable as e:
            return None, register.Refused("unreachable", str(e))
        _gateway_from_members(reach, device)
        _lamps_from_members(reach, name)
        return reach.readings[(device["key"], name)]["state"], None
    got = _on_reach(reach, act._verify_read, plan)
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
    import register
    device, action, route = plan["device"], plan["action"], plan["route"]
    graded, self_reading = [], None
    marked = bool(action.get("physical_access"))
    for spec in action.get("requires") or []:
        if not isinstance(spec, dict) or not {"device", "field", "equals"} <= set(spec):
            raise register.Refused(
                "unknown-precondition",
                f"{device['name']}: a requires entry this door cannot evaluate: {spec!r}")
        target = act._resolve_required_device(spec, device, route)
        field = spec["field"]
        carried = act._carries(target)
        if carried is not None and field not in carried:
            if marked:
                raise register.Refused(
                    "not-carried",
                    f"{device['name']}: {action['verb']!r} is a physical-access verb and "
                    f"requires {target['name']}.{field}, which its route's driver does not "
                    f"carry — a physical-access verb never fires on a precondition it cannot "
                    f"read")
            graded.append({"device": target["name"], "field": field, "equals": spec["equals"],
                           "verdict": "not-carried"})
            continue
        troute = register.pick_route(target)
        treach = runtime().get(troute.get("reach"))
        if target["key"] != device["key"] and treach is not None:
            tok = treach.tokens.get(target["key"])
            if tok is not None and tok.locked():
                async with tok:
                    pass
        try:
            reading, _how = await fresh_reading(
                target, troute, floor=not marked,
                entered=(troute.get("reach") == plan["reach"]), deadline=deadline)
        except register.Refused as e:
            raise register.Refused(
                "stale-precondition",
                f"{device['name']}: the requires read of {target['name']}.{field} could not "
                f"be taken ({e.reason}: {e.detail})") from e
        value = reading.get(field) if isinstance(reading, dict) else None
        if value is None:
            raise register.Refused(
                "stale-precondition",
                f"{device['name']}: {target['name']}.{field} read null — a precondition that "
                f"cannot be read is never taken as met")
        if value != spec["equals"]:
            raise register.Refused(
                "precondition-unmet",
                f"{device['name']}: {action['verb']!r} requires {target['name']}.{field} "
                f"= {spec['equals']!r}; it reads {value!r}")
        if spec.get("device") == "self":
            self_reading = reading
        graded.append({"device": target["name"], "field": field, "equals": spec["equals"],
                       "read": value, "verdict": "met"})
    return graded, self_reading


# ── start ────────────────────────────────────────────────────────────────────────────────────

def start(owned, store_holds):
    """Build and start the runtime for the owned set; hand the composition its members."""
    import register
    rt = _reaches.Runtime(owned, cycle)
    rt.store_holds = store_holds
    RUNTIME["rt"] = rt
    # A copy of each rotating credential kept elsewhere, where the household has a `mirror` of its own.
    import os

    import homes
    mirror = homes.own("mirror")
    for key, reach_key in mirror.marked() if mirror else ():
        r = rt.get(reach_key)
        if r is not None:
            r.mirror = mirror.Mirror(key, reach_key, os.environ.get(key))
    register.MEMBERS_SOURCE["held"] = _HeldMembers(rt)
    # A PUSHED REACH'S EVENTS: handed to any held session that reports changes — the
    # Lutron held connection — and called by nothing else.
    for r in rt.reaches.values():
        r.event_sink = (lambda oid, value, at, r=r: _pushed_event(r, oid, value, at))
    rt.reset_pool()
    rt.start()
    return rt


def stop():
    rt = RUNTIME["rt"]
    if rt is not None:
        rt.stop()
