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
import time
import typing

import alarm_cycle
import exchanges
import held_readings
import listings
import reaches as _reaches

import fault_log

if typing.TYPE_CHECKING:
    import reaches


logger = fault_log.logger
went_on_logger = fault_log.went_on_logger

RUNTIME: dict[str, typing.Any] = {"rt": None}


def runtime() -> typing.Any:
    return RUNTIME["rt"]


def running() -> _reaches.Runtime:
    """The runtime, by a door that only a started owner answers."""
    rt = runtime()
    if rt is None:
        raise RuntimeError("the owner has not started")
    return rt


# ── the loop body ────────────────────────────────────────────────────────────────────────────


def _period(reach_key: str, devs: list[dict[str, typing.Any]]) -> typing.Any:
    import register
    import validate_rules
    try:
        got = validate_rules.derived_periods(register.device_types(), register.drivers(),
                                                devs, register_store_reaches())
    except Exception:
        went_on_logger.exception("owner: period")
        return None
    return (got.get(reach_key) or {}).get("period")


def register_store_reaches() -> dict[str, dict[str, typing.Any]]:
    import register_store
    return register_store.reaches()


def _sleeps(type_name: str | None) -> bool:
    import register
    t = next((t for t in register.device_types() if t.get("type") == type_name), None) or {}
    return bool(t.get("sleeps"))


class _Turn:
    """One cycle of a reach: its devices, its drivers, and what has answered so far."""

    def __init__(self, reach: _reaches.Reach, tmpl: typing.Any) -> None:
        self.reach, self.tmpl = reach, tmpl
        self.answered = True
        self.failures: list[Exception] = []
        self.devs: list[dict] = []
        self.drivers: dict[str, dict] = {}
        self.listed: dict[str, typing.Any] = {}
        self.started = time.time()

    def failed(self, e: Exception, key: str) -> bool:
        """Take an exchange that did not answer. True where nothing more is sent in the cycle: LOCKED OUT, OR THE TOKEN'S HOUR, and
        the reach is red by name."""
        self.answered = False
        self.failures.append(e)
        self.reach.last_error = exchanges._last_error(self.failures, key)
        return exchanges._stops_cycle(e)

    def routes(self, d: dict) -> list[dict]:
        """The device's direct routes on this reach."""
        return [r for r in d.get("routes") or [] if r.get("reach") == self.reach.key and r.get("kind") == "direct"]


def _held_back(reach: _reaches.Reach) -> str | None:
    """Why nothing is sent on the reach's cycle yet, or None."""
    import refusals
    import register
    if not reach.cycles:
        # A FIRST CYCLE WAITS FOR THE SWEEP'S ROWS BEFORE IT OPENS A DEVICE: a members read
        # that needs them and finds nothing held is not a gateway that did not answer.
        try:
            register._sweep_rows()
        except refusals.Unreachable as e:
            return f"the composition: {e}"
    return None


def _event_keys(turn: _Turn) -> dict[int, tuple[str, str]]:
    """THE OUTPUTS AN EVENT CAN STAMP, from this cycle's devices."""
    out = {}
    for d in turn.devs:
        for r in turn.routes(d):
            number = r["gateway_id"] if r.get("gateway_id") is not None else (d.get("ids") or {}).get("gateway_id")
            if str(number).isdigit():
                out[int(str(number))] = (d["key"], r["driver"])
    return out


def _read_listings(turn: _Turn) -> bool:
    """THE ACCOUNT-LISTING REACHES: one listing a cycle on the held session, serving
    every device on the reach from its answer — the driver row's `list` verb, no per-device
    call. True where the cycle stops."""
    import calls
    for name in sorted({r["driver"] for d in turn.devs for r in turn.routes(d) if calls.lists(turn.drivers.get(r["driver"]))}):
        try:
            turn.listed[name] = listings._take_listing(turn.reach, turn.drivers[name], turn.devs)
        except Exception as e:
            logger.exception("owner: cycle")
            turn.listed[name] = e
            if turn.failed(e, name):
                return True
    return False


def _read_gateway(turn: _Turn, d: dict) -> bool:
    """A ROUTED GATEWAY'S OWN ROW IS ANSWERED BY ITS MEMBERS READ: its reading is the
    members reading the cycle took, never a device read by its driver — and, where
    its driver row declares a `gateway` verb, that row's own read beside it, when due. True where the cycle stops."""
    reach = turn.reach
    if reach.members is not None:
        reach.last_answered[d["key"]] = reach.members["at"]
        listings._gateway_from_members(reach, d)
    try:
        listings._gateway_read(reach, d, turn.drivers, turn.started)
    except Exception as e:
        # A FAILED GATEWAY READ KEEPS WHAT IS HELD, to its age: named on the
        # reading, and the reach's red only where it ends the cycle.
        logger.exception("owner: cycle")
        listings._gateway_failed(reach, d, turn.drivers, e)
        if exchanges._stops_cycle(e):
            return turn.failed(e, d["key"])
    return False


def _read_route(turn: _Turn, d: dict, route: dict, driver: dict) -> bool:
    """One device's own read through one route. True where the cycle stops."""
    import calls
    import readings
    reach, key = turn.reach, (d["key"], route["driver"])
    try:
        address = calls._address(driver, d, route)
        # RETRY IS PER CYCLE, AND THE WIRE'S: every exchange is sent once; the one
        # re-send is the wire's own re-login arm. The loop re-sends nothing.
        st = exchanges._on_reach(reach, readings._state, driver, address, d, route)
        reach.readings[key] = {"at": time.time(), "as_of": _reaches.now_iso(), "state": st, "error": None}
        reach.last_answered[d["key"]] = time.time()
        reach.asleep.discard(d["key"])
        # THE COMPOSITION SERVES DECLARED FIELDS ONLY: a key the driver served
        # that the type does not declare is dropped and counted for `--check`.
        if isinstance(st, dict):
            extra = sorted(set(st) - set(listings._type_fields(d.get("type"))))
            if extra:
                reach.undeclared[d.get("type")] = extra
    except Exception as e:
        logger.exception("owner: cycle")
        reach.readings[key] = dict(reach.readings.get(key) or {}, error=f"{type(e).__name__}: {e}", error_at=time.time())
        # A DEVICE THAT SLEEPS IS NOT A SLOW VENDOR: on a route whose endpoint is
        # the device — a LAN route — and whose every device sleeps, an unanswered exchange
        # is reported asleep, never the reach's red. Its cloud route is graded as any.
        if _sleeps(d.get("type")) and not reach.key.startswith("cloud:"):
            reach.asleep.add(d["key"])
            return exchanges._stops_cycle(e)
        return turn.failed(e, d["key"])
    return False


def _read_devices(turn: _Turn, prev_answered: bool | None) -> bool:
    """Each device on the reach: from the gateway's members, from the account's listing, or by its own read. True where the cycle stops."""
    reach = turn.reach
    for d in turn.devs:
        if turn.tmpl and "members" in listings._type_fields(d.get("type")):
            if _read_gateway(turn, d):
                return True
            continue
        for route in turn.routes(d):
            driver = turn.drivers.get(route["driver"])
            if driver is None:
                continue
            if turn.tmpl and listings._from_members(reach, d, route):
                # A MEMBER SERVED FROM ITS GATEWAY'S MEMBERS ANSWER: no per-member request.
                continue
            if route["driver"] in turn.listed:
                listings._from_listing(reach, d, route, turn.listed[route["driver"]])
                continue
            if _read_route(turn, d, route, driver):
                return True
            # META: at start, on the first answering cycle after an unanswered one, and
            # on every answering cycle while the identity read itself has not answered.
            _meta(reach, d, driver, route, prev_answered)
    return False


def _pushed(turn: _Turn) -> bool:
    """Whether the reach's devices are the alarm portal's, whose readings are pushed."""
    return any(turn.drivers.get(r.get("driver"), {}).get("wire") == "adc"
               for d in turn.devs for r in d.get("routes") or [] if r.get("reach") == turn.reach.key)


def cycle(reach: typing.Any) -> bool | None:
    """One refresh cycle. True when every exchange answered, False when one did not, None when
    the reach cannot cycle yet (the composition that puts devices on it has not held)."""
    import compose
    import gateway_members
    import refusals
    import register
    try:
        templates = gateway_members.members_templates()
    except Exception as e:   # not yet
        logger.exception("owner: cycle")
        reach.last_error = f"the register hold: {e}"
        return None
    why = _held_back(reach)
    if why:
        reach.last_error = why
        return None
    # THE REACH'S LAST ERROR IS THE LAST COMPLETED CYCLE'S, written by this cycle.
    reach.last_error = None
    if reach.waiting():
        # THE HOUR AFTER A REFUSED TOKEN: no read and no refresh on the reach's cycle.
        reach.last_error = (f"token-wait: nothing is sent on {reach.key} until "
                            f"{_reaches.now_iso(reach.wait_until)}")
        return False
    turn, members_read = _Turn(reach, templates.get(reach.key)), False
    if turn.tmpl:
        try:
            listings._take_members(reach, turn.tmpl)
            members_read = True
        except Exception as e:
            logger.exception("owner: cycle")
            reach.members_error = reach.last_error = f"{type(e).__name__}: {e}"
            turn.answered = False
            if exchanges._stops_cycle(e):
                return False
    try:
        rows, _lost = compose.devices_partial()
    except (refusals.Unreachable, refusals.NotConfigured) as e:
        reach.last_error = f"the composition: {e}"
        # Not yet able to cycle the devices — unless this cycle's own members read failed.
        return None if turn.answered else False
    devs = turn.devs = listings._devices_on(reach.key, rows)
    # THE DEPTH, from the reach's own held inputs: its device count plus one — derived when
    # those inputs first hold (a routed gateway's members reading, the device rows otherwise),
    # and re-derived at every cycle after. Before that the reach's entries are `warming`.
    if not turn.tmpl or reach.members is not None:
        reach.runtime.set_depth(reach, compose.derived_depths(devs).get(reach.key, 1))
    reach.period = _period(reach.key, devs)
    turn.drivers = {d["driver"]: d for d in register.drivers()}
    prev_answered = reach._prev_answered
    # A PUSHED REACH: its confirmation read, its stream's bound and its subscriptions,
    # on the held session, before the per-device reads that serve from it.
    if _pushed(turn):
        try:
            alarm_cycle._alarm_cycle(reach, devs, turn.drivers)
        except Exception as e:
            logger.exception("owner: cycle")
            reach.last_error = f"{type(e).__name__}: {e}"
            reach.drop_session()
            return False
    turn.started = reach.cycle_started or time.time()
    if not turn.tmpl and _read_listings(turn):
        return False
    if hasattr(reach.session, "on_event"):
        reach.event_keys = _event_keys(turn)
    if _read_devices(turn, prev_answered):
        return False
    # HISTORY IS QUEUED AFTER THE CYCLE'S GATEWAY READ, from this cycle's own
    # answered members read.
    if members_read:
        _queue_history(reach, devs, turn.drivers, turn.started)
    reach.ceilings = _ceilings(reach, devs, turn.drivers)
    return turn.answered


def _history_every(type_name: str | None) -> tuple[int | None, tuple[typing.Any, ...]]:
    """The least `history_seconds` of a type's fields, and those fields; (None, ()) for none."""
    fields = {n: f for n, f in listings._type_fields(type_name).items()
              if isinstance(f.get("history_seconds"), (int, float))}
    if not fields:
        return None, ()
    return min(f["history_seconds"] for f in fields.values()), tuple(sorted(fields))


def _held_tz(reach: 'reaches.Reach', devs: typing.Any) -> typing.Any:
    """The gateway row's held `tz` reading on the reach: (value, the instant it was read, its
    max_age_seconds), or None where no row on the reach declares `tz`."""
    for d in devs:
        spec = listings._type_fields(d.get("type")).get("tz")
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


def _queue_history(reach: typing.Any, devs: list[dict[str, typing.Any]], drivers: dict[str, dict[str, typing.Any]],
                   started: typing.Any) -> None:
    """One cycle's history rows, queued as one call on the reach's writer."""
    import history
    import readings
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
    w: typing.Any = reach.history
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
    if reach.members is None:
        return
    value, as_of = reach.members["value"], reach.members["as_of"]
    rows = []
    for d, route, every, fields in due:
        if not w.due(d["key"], started, every):
            continue
        got, serves = readings.member_reading(route["driver"], value, d["key"])
        if not serves or not isinstance(got, dict):
            continue
        rows.append({"key": d["key"], "as_of": as_of, "tz": tz,
                     "values": {f: got.get(f) for f in fields}})
    if rows:
        w.queue(rows, started)


def _ceilings(reach: typing.Any, devs: list[dict[str, typing.Any]], drivers: dict[str, dict[str, typing.Any]]) -> dict[str, typing.Any]:
    """THE REACH'S CEILINGS, per type and verb on it, from its kind's constants, its depth
    and its last listing's house count: computed, or `absent` where a term is (a listing kind
    before its first listing)."""
    import calls
    import ceilings
    import refusals
    import register
    import seam
    out: dict = {}
    if reach.depth is None:
        return out
    try:
        types = {t["type"]: t for t in register.device_types()}
    except (refusals.Unreachable, refusals.NotConfigured, register_store_unavailable()):
        return out              # nothing held to compute from: no ceilings served, none guessed
    for d in devs:
        for r in d.get("routes") or []:
            drv = drivers.get(r.get("driver"))
            if r.get("reach") != reach.key or drv is None or drv.get("wire") not in calls.WIRES:
                continue
            mod = seam.wire_kind(drv["wire"])
            for a in (types.get(d.get("type")) or {}).get("actions") or []:
                key = f"{d.get('type')}.{a.get('verb')}"
                if key in out:
                    continue
                got = ceilings.action(mod, a, reach.depth, reach.listing_houses,
                                      drv.get("session") in ("held", "held-loop"))
                out[key] = got if got is not None else "absent"
    return dict(sorted(out.items()))


def register_store_unavailable() -> type[Exception]:
    import register_store
    return register_store.StoreUnavailable


def _pushed_event(reach: 'reaches.Reach', oid: int, value: float, at: float) -> None:
    """A HELD CONNECTION'S EVENT: an unsolicited `~OUTPUT` stamped to its key the
    moment it arrives — its latency is the processor's, never the polling period."""
    hit = (getattr(reach, "event_keys", None) or {}).get(oid)
    if hit is None:
        return
    reach.readings[hit] = {"at": at, "as_of": _reaches.now_iso(at), "state": {"level": value},
                           "error": None, "event": True}
    reach.last_answered[hit[0]] = at


def _meta(reach: 'reaches.Reach', device: typing.Any, driver: dict[str, typing.Any], route: dict[str, typing.Any],
          prev_answered: bool | None) -> None:
    import calls
    import identity
    if route.get("driver") not in identity.PROBES:
        return
    fields = [f for f, spec in listings._type_fields(device.get("type")).items()
              if spec.get("freshness") == "meta" and f in ("model", "serial", "firmware")]
    if not fields:
        return
    held = reach.meta.get(device["key"])
    read_now = held is None or not held.get("answered") or prev_answered is False
    if not read_now:
        return
    try:
        address = calls._address(driver, device, route)
        status, got = exchanges._on_reach(reach, calls._call, driver, "identity", address, {}, reach.key)
        if status != 200 or not isinstance(got, dict):
            raise exchanges.BadAnswer(f"the identity call answered {status}")
        reach.meta[device["key"]] = {"answered": True, "as_of": _reaches.now_iso(),
                                     "source": got.get("source"),
                                     "fields": {f: got.get(f) for f in fields}}
    except Exception as e:
        logger.exception("owner: meta")
        reach.meta[device["key"]] = dict(held or {}, answered=False,
                                         error=f"{route.get('driver')} identity read: "
                                               f"{type(e).__name__}: {e}")


# ── the members source the composition reads ────────────────────────────────────────────────


# ── held state, per field ───────────────────────────────────────────────────────────────────


# ── fresh reads and the floor ────────────────────────────────────────────────────────────────


# ── the act, as one queue entry ─────────────────────────────────────────────────────────────


# ── start ────────────────────────────────────────────────────────────────────────────────────

def start(owned: frozenset[str], store_holds: int) -> 'reaches.Runtime':
    """Build and start the runtime for the owned set; hand the composition its members."""
    import gateway_members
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
    gateway_members.MEMBERS_SOURCE["held"] = held_readings._HeldMembers(rt)
    # A PUSHED REACH'S EVENTS: handed to any held session that reports changes — the
    # Lutron held connection — and called by nothing else.
    for r in rt.reaches.values():
        r.event_sink = (lambda oid, value, at, r=r: _pushed_event(r, oid, value, at))
    rt.reset_pool()
    rt.start()
    return rt


def stop() -> None:
    rt = RUNTIME["rt"]
    if rt is not None:
        rt.stop()
