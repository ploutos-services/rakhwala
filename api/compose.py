"""The composition: every device of every home, made from the rows the store holds and the lists the gateways gave, and remembered until one of them changes."""
import logging
import threading
import time
import typing

import gateway_members
import listed
import refusals
import register
import register_store

import fault_log

logger = fault_log.logger

_log = logging.getLogger("rakhwala")


NO_ROUTE_REASON = ("No route: the sweep sees this device on the network and nothing in "
                   "rakhwala drives it. A route is a person's insert.")

# THE COMPOSITION IS A FUNCTION, NOT A HOLD. It is computed on the read,
# from held inputs — the register hold, the estate hold, the lease hold, and each routed gateway's
# members reading — and opens no gateway. `_HOLDERS`, its ttl and its budgets are gone. What is
# remembered is the last answer for the same inputs, keyed on the inputs themselves, so a read
# whose inputs have not moved pays a lookup; it has no ttl, no thread and no budget.
_MEMO: dict = {}

_MEMO_LOCK = threading.Lock()

COMPOSE_COST: dict[str, typing.Any] = {"last_seconds": None, "computed": 0, "served_from_memo": 0}

# A NO-REACH INSTANCE COMPOSES NOTHING: its `devices()` is the front's
# composition, held, with this world's own overlay applied — the cells a person wrote here and
# nothing the publish inserted — on each read.
FRONT_SOURCE = {"on": False}

# WHAT THE VALIDATOR LAST SAID OF THE STORE'S ROWS AND THIS COMPOSITION.
# A WITNESS: at compose a refused row is REPORTED and the composition is still
# served — the rows that turn it green are written by the `register` job after the deploy's gate,
# so refusing here would hold every door down until then. Health names the rows; `api --check`
# writes each INCONCLUSIVE; `register --check` and the suite fail on them.
VALIDATION: dict[str, typing.Any] = {"refused": [], "graded_at": None, "error": None}


def _inputs_key(include: tuple[bool, bool, bool, bool, bool]) -> tuple[int, int, int, tuple[bool, bool, bool, bool, bool],
                tuple[typing.Any, ...]] | tuple[object, ...]:
    import estate_store
    parts = [id(register_store._held.rows), id(estate_store._held.rows),
             id(estate_store._leases_held.rows), include]
    held = gateway_members.MEMBERS_SOURCE["held"]
    if held is not None and getattr(held, "stamp", None):
        parts.append(held.stamp())
    else:
        parts.append(tuple(sorted((k, id(v)) for k, v in gateway_members._ONE_SHOT_MEMBERS.items())))
    return tuple(parts)


def _compose(include_shades: bool = True, include_hue: bool = True, include_lutron: bool = True,
             include_somfy: bool = True, include_enphase: bool = True, fresh: bool = False,
             tolerate_unreachable: bool = False) -> tuple[list[dict[str, typing.Any]], list[dict[str, typing.Any]]]:
    """(rows, lost) — every thing found, in every home, and per lost family its name and reason.

    `tolerate_unreachable` decides only what a caller is handed: the complete set refuses on a
    required family's loss (devices()), the partial pair names it (devices_partial())."""
    include = (include_shades, include_hue, include_lutron, include_somfy, include_enphase)
    if FRONT_SOURCE["on"]:
        return _from_front(), []
    if fresh:
        return _compose_fresh(include, tolerate_unreachable)
    key = _inputs_key(include)
    with _MEMO_LOCK:
        got = _MEMO.get(key)
        if got is not None:
            COMPOSE_COST["served_from_memo"] += 1
    if got is None:
        t0 = time.perf_counter()
        got = _compose_now(*include)
        COMPOSE_COST["last_seconds"] = time.perf_counter() - t0
        COMPOSE_COST["computed"] += 1
        with _MEMO_LOCK:
            _MEMO.clear()
            _MEMO[key] = got
    rows, lost = got
    if not tolerate_unreachable and lost:
        # ONE GATEWAY HOLDS NOTHING BACK. The complete composition serves a lost family from
        # the store's last published rows, each marked `$held`, so it never shrinks in silence
        # and the register job's whole-set publish writes those rows back unchanged.
        rows = sorted(rows + _carried(lost),
                      key=lambda d: ((d["house"] or ""), (d["name"] or "").lower()))
    return rows, [{k: v for k, v in u.items() if k != "prefixes"} for u in lost]


def _compose_fresh(include: tuple[bool, bool, bool, bool, bool],
                   tolerate_unreachable: bool) -> tuple[list[dict[str, typing.Any]], list[dict[str, typing.Any]]]:
    """The composition over the store's newest rows, for a save of the whole register. A hold
    older than a writer's rows composes without them, and the save then removes what was just
    written; a copy's rows would go over newer ones. So
    all three holds are read again from the writer, and the composition counts only if the holds
    were not refreshed from elsewhere under it. No gateway is asked."""
    import estate_store
    for _ in range(3):
        try:
            mine = (register_store.reread(), *estate_store.reread())
        except (register_store.StoreUnavailable, estate_store.StoreUnavailable) as e:
            raise refusals.Unreachable(f"the newest rows are not to be had: {e}") from e
        clear_compositions()
        shades, hue, lutron, somfy, enphase = include
        got = _compose(shades, hue, lutron, somfy, enphase, tolerate_unreachable=tolerate_unreachable)
        held = (register_store._held.rows, estate_store._held.rows, estate_store._leases_held.rows)
        if all(a is b for a, b in zip(mine, held)):
            return got
    raise refusals.Unreachable("the store's rows were read again under each of three compositions")


def _carried(lost: list[dict[str, typing.Any]]) -> list[dict[str, typing.Any]]:
    """Every store device row in a lost family's key spaces, rebuilt as the composition serves
    it — the exact inverse of `register_publish.flatten_device` — with its route rows and
    `$held: {family, reason}`. A family the store holds no rows of carries none. A family of
    another server's gateway is carried the same way, marked `$another_server: {family, reach}`."""
    import register_publish
    rows, pick = register_store._rows(), register_store._pick
    routes_by_key: dict = {}
    for r in rows.get("routes") or []:
        n = register_store._norm(r)
        # A route's cells travel as the composition holds them (`flatten_device` copies them
        # unchanged), so the stored cell is the composed one. `_pick`, never `.get`: `_norm`
        # spells a column without its underscores, and a column missed here is saved empty.
        routes_by_key.setdefault(pick(n, "device_key"), []).append(
            {c: pick(n, c) for c in register_publish.ROUTE_COLUMNS if c != "device_key"})
    out = []
    for u in lost:
        prefixes = tuple(u.get("prefixes") or ())
        if not prefixes:
            continue
        for d in rows.get("devices") or []:
            n = register_store._norm(d)
            key = n.get("key")
            if not key or not key.startswith(prefixes):
                continue
            out.append({
                "key": key,
                **{c: pick(n, c) for c in ("name", "house", "room", "type", "vendor", "model",
                                         "firmware", "via", "controllable", "gateway", "notes",
                                         "identity_note")},
                "ids": {c: pick(n, c) for c in ("mac", "serial", "gateway_id", "dhcp_hostname",
                                                "vendor_id")},
                "network": {"segment": pick(n, "network_segment"), "ip": pick(n, "ip"),
                            "ip_kind": pick(n, "ip_kind"),
                            # A composed row serves a list here, and the store's read omits
                            # an empty cell, so nothing read is the empty list.
                            "reachable_from": register_store._un(pick(n, "reachable_from")) or []},
                "routes": routes_by_key.get(key, []),
                **({"$another_server": {"family": u.get("family"), "reach": u["another"]}}
                   if u.get("another") else
                   {"$held": {"family": u.get("family"), "reason": u.get("detail")}}),
            })
    return out


def _from_front() -> list[dict[str, typing.Any]]:
    import front
    try:
        rows = front.held_composition()
    except front.NotHeld as e:
        raise refusals.Unreachable(str(e)) from e
    overlay = register._overlay()
    return [listed._apply_listed(dict(r), overlay["devices"].get(r.get("key"), {}),
                          r.get("routes") or []) for r in rows]


def clear_compositions() -> None:
    """Forget the remembered answer and a one-shot process's members readings — for a caller
    that changed an input the memo is not keyed on (the suite)."""
    with _MEMO_LOCK:
        _MEMO.clear()
    with gateway_members._ONE_SHOT_LOCK:
        gateway_members._ONE_SHOT_MEMBERS.clear()


def _address_of(sighting: dict, leases: list[dict]) -> tuple[dict, str | None, str | None]:
    """(lease, ip, ip kind) — the lease at the sweep row's site, then any lease, then the sweep's
    own observed ip. The kind names which."""
    at_site = [r for r in leases if r.get("site") == sighting.get("site")]
    mine = at_site or leases
    if mine:
        lease = mine[-1]
        return lease, lease.get("address"), "lease"
    if sighting.get("ip"):
        return {}, sighting.get("ip"), "observed"
    return {}, None, None


def _swept_row(sighting: dict, name: str, own: dict, leases: list[dict], ident: dict) -> dict:
    """A named sweep row as a device: its model and serial from the identity job's table, its
    DHCP hostname from the lease row."""
    # CLASSIFIED ON THE NAME THE ROW SERVES. A rename can change a row's kind
    # and never delete it: an excluded name is served `infrastructure`, a name no rule
    # claims `unclassified`, and `register --check` reports a rename that moved a row.
    klass = register._classify(name) or register.INFRASTRUCTURE_TYPE
    lease, ip, ip_kind = _address_of(sighting, leases)
    # A DEVICE THAT MOVES HAS NO HOUSE: a location on it would be wrong much of the time.
    # A device seen in one house and leased in another, or leased in both, is served with
    # house null; one that stays is served the house its sweep row and its leases agree on.
    sites = {r.get("site") for r in [*leases, sighting] if r.get("site")}
    row: dict = {
        "key": f"{register.MAC_PREFIX}{sighting.get('mac')}",
        "name": name,
        "house": next(iter(sites)) if len(sites) == 1 else None,
        "room": None,
        "type": klass,
        "vendor": None,
        "model": ident.get("model"),
        "firmware": None,
        "ids": {"mac": sighting.get("mac"), "serial": ident.get("serial"), "gateway_id": None,
                "dhcp_hostname": lease.get("hostname"), "vendor_id": None},
        "network": {"segment": None, "name": None, "ip": ip, "ip_kind": ip_kind,
                    "lease": lease.get("site"),
                    "observed": sighting.get("last_seen") if ip_kind == "observed" else None,
                    # The sweep's own sighting, kept beside the lease so a moved device —
                    # leased in one place, seen in another — is reported, never hidden.
                    "observed_ip": sighting.get("ip"),
                    "reachable_from": []},
        "via": None,
        "controllable": False,
        # A GATEWAY IS NOT AN UNREACHABLE DEVICE: served on the row, from the
        # listed cell, so a reader can tell a bridge from a television nothing reaches.
        "gateway": False,
        "routes": [],
        # The sweep's free text is kept verbatim: it is the only place some facts live.
        "notes": sighting.get("note") or (register.INFRASTRUCTURE_REASON
                                          if klass == register.INFRASTRUCTURE_TYPE else None),
    }
    row = listed._apply_listed(row, own)
    row["network"]["name"] = listed._preferred_address(row["routes"])
    # EVERY ROUTELESS DEVICE SAYS WHY. A named sweep row nobody wrote a note for is
    # still a device the register serves; its reason is that nothing here drives it.
    if not row["routes"] and not (row.get("notes") or "").strip():
        row["notes"] = NO_ROUTE_REASON
    return row


def _swept_devices(swept: dict, per_device: dict, identity: dict) -> list[dict]:
    """THE MAC DEVICES, FROM THE STORE'S SWEEP ROWS. Every named sweep row is a device: its name
    the listed name of its `mac:` row, else the sweep's; a row with neither is inventory the
    register does not serve."""
    lease_rows = register._lease_rows()
    out = []
    for mac, sighting in swept.items():
        own = per_device.get(f"{register.MAC_PREFIX}{sighting.get('mac')}", {})
        name = own.get("name") or sighting.get("name")
        if name:
            out.append(_swept_row(sighting, name, own, lease_rows.get(mac) or [],
                                  identity.get(mac) or {}))
    return out


def _lost_family(family: str, defaults_keys: tuple, overlay: dict,
                 err: Exception) -> tuple[bool, dict]:
    """(whether it is another server's, the row that names it) for a family whose composer
    refused. Either row carries the key spaces the family composes, which `_carried` reads the
    store by."""
    prefixes = sorted(p for p, t in gateway_members.TEMPLATE_OF_PREFIX.items()
                      if t in defaults_keys)
    reaches = sorted({r["reach"] for k in defaults_keys
                      for r in (overlay["defaults"].get(k) or {}).get("routes") or []
                      if r.get("reach")})
    if isinstance(err, refusals.NotOurs):
        # ANOTHER SERVER'S GATEWAY: its devices are the store's rows, in every
        # composition, so a command to one is refused from its own route and no save drops it.
        return True, {"family": family, "another": reaches[0], "prefixes": prefixes}
    # The failure is CARRIED, never swallowed. What is lost is named by the categories the
    # family would have filled, read from the templates rather than typed here.
    return False, {"family": family, "detail": str(err),
                   "categories": sorted({overlay["defaults"][k]["type"]
                                         for k in defaults_keys if k in overlay["defaults"]}),
                   "reaches": reaches, "prefixes": prefixes}


def _family_devices(wanted: dict[str, bool], overlay: dict, seconds: list[tuple[str, float]]
                    ) -> tuple[list[dict], list[dict], list[dict]]:
    """(devices, lost families, another server's families). THE FAMILIES READ HELD MEMBERS, SO
    THEY RUN IN TURN: no family composer opens a gateway, so there is nothing to wait on in
    parallel. Each keeps its own exception contract: a family whose members reading is absent or
    aged is that family's loss, named, and never another family's. No family is required: the
    complete composition serves a lost one's last published rows rather than refuse."""
    out: list[dict] = []
    lost: list[dict] = []
    theirs: list[dict] = []
    for family, composer, defaults_keys in listed.GATEWAY_FAMILIES:
        if not wanted[family]:
            continue
        t0 = time.time()
        try:
            rows = composer(overlay)
        except (refusals.Unreachable, refusals.NotConfigured) as e:
            another, named = _lost_family(family, defaults_keys, overlay, e)
            (theirs if another else lost).append(named)
        else:
            # A row of a family's key space that a person listed is overlaid here, one row,
            # listed cells over the family's.
            out.extend(listed._apply_listed(r, overlay["devices"].get(r["key"], {}), r["routes"])
                       for r in rows)
        seconds.append((family, time.time() - t0))
    return out, lost, theirs


def _refuse_routes_to_nowhere(rows: list[dict]) -> None:
    """EVERY ROUTE NAMES A REACH THAT HAS A ROW. A route without one has no owner placement can
    name, so the composition refuses rather than serve a register whose routes nothing can be
    held to."""
    import register_publish
    refused = register_publish.reach_refusals(
        [dict(r, device_key=d["key"]) for d in rows for r in (d.get("routes") or [])],
        set(register_store.reaches()))
    if refused:
        raise refusals.Unreachable(
            "the register is incomplete — " + "; ".join(refused[:5])
            + (f"; and {len(refused) - 5} more" if len(refused) > 5 else ""))


def _by_name(d: dict) -> tuple[str, str]:
    return d["house"] or "", (d["name"] or "").lower()


def _compose_now(include_shades: bool = True, include_hue: bool = True,
                 include_lutron: bool = True, include_somfy: bool = True,
                 include_enphase: bool = True) -> tuple[list[dict], list[dict]]:
    """The composition itself, from held inputs. Every family is composed tolerating its loss;
    each loss is named."""
    overlay = register._overlay()
    swept = register._sweep_rows()
    identity = register._identity_rows()
    out = _swept_devices(swept, overlay["devices"], identity)
    seconds: list[tuple[str, float]] = []
    rows, lost, theirs = _family_devices(
        {"shades": include_shades, "hue": include_hue, "lutron": include_lutron,
         "somfy": include_somfy, "enphase": include_enphase}, overlay, seconds)
    out += rows
    t0 = time.time()
    out.extend(listed._listed_devices(overlay, swept))
    seconds.append(("listed", time.time() - t0))
    total = sum(s for _, s in seconds)
    if total > 1.0:
        _log.warning("register: composed in %.1fs — %s", total,
                       ", ".join(f"{f} {s:.1f}s" for f, s in seconds))

    # EVERY ROW SAYS WHY IT HAS NO MODEL OR NO SERIAL. Composed here, once: the rule is about
    # the finished row and applies identically to a MAC device, a shade and a Lutron zone.
    # `identity` writes the per-device sentence onto the curated inventory row when it probes
    # and gets nothing; where there is none, the DRIVER's own account answers.
    for d in out:
        mac = ((d.get("ids") or {}).get("mac") or "").upper()
        d["identity_note"] = listed.identity_note(d, (identity.get(mac) or {}).get("identity_note"))
    _refuse_routes_to_nowhere(out)
    _validate(sorted(out, key=_by_name))
    return sorted(out + _carried(theirs), key=_by_name), lost


def _validate(rows: list[dict[str, typing.Any]]) -> None:
    """Grade the held store rows and the composed devices; record, never raise."""
    try:
        import register_validate
        sets = register_validate.from_holds()
        sets["devices"] = rows
        refused = register_validate.grade(sets)
        VALIDATION.update(refused=refused, graded_at=time.time(), error=None)
    except Exception as e:   # a report, never a crash
        logger.exception("compose: validate")
        VALIDATION.update(graded_at=time.time(), error=f"{type(e).__name__}: {e}")
        _log.warning("register: the validator did not run: %s", VALIDATION["error"])


def devices(**kw: bool) -> typing.Any:
    """The complete register of devices: every composed row, and a lost family's rows from the
    store's last publish, each marked `$held`. A gateway that does not answer shrinks
    nothing and stops nothing; `devices_whole` names what is lost."""
    return _compose(**kw, tolerate_unreachable=False)[0]


def devices_whole(**kw: bool) -> tuple[list[dict[str, typing.Any]], list[dict[str, typing.Any]]]:
    """(devices, lost) — `devices()` and, per lost family, its name, reason and categories."""
    return _compose(**kw, tolerate_unreachable=False)


def devices_partial(**kw: bool) -> tuple[list[dict[str, typing.Any]], list[dict[str, typing.Any]]]:
    """(devices, unreachable) -- every device that CAN be composed, and what was lost, named.

    One gateway off the network must not take down the reading of every device in every house,
    most of which have nothing behind that hub. `devices()` above is right to refuse -- a bare
    list must not shrink in silence -- but the grid is the one caller that has somewhere
    to PUT the failure. It renders a reason wherever it cannot render a reading, so it can be
    told the truth in parts, and this is the door that tells it: the rows that composed, and a
    row per family that did not, carrying the gateway's own error and the categories it fills.

    Never use this to serve a list AS a register. The pair is the contract; the caller that
    drops the second half has re-created the quiet shrink by hand.
    """
    return _compose(**kw, tolerate_unreachable=True)


def everything() -> dict[str, list[dict[str, typing.Any]]]:
    """The whole register, in the shape schema.json describes.

    Ten kinds, and the unit is NOT the device. A thing is everything the program can sense,
    detect, touch, feel, connect with, probe or know on its own. So a
    `device` is one face of that — the face that answers a probe — and the kinds below
    partition what can be known rather than narrowing it to what is drivable.

        device      a physical item with an address
        thing       a physical item without one — the larger half of a house
        network     the ground a device sits on, including the segments it CANNOT reach
        credential  the name of a secret-store item, and the ones that are missing
        endpoint    a door that answers with machine-readable data, driven or not
        artefact    data and documents held, with what writes them or nothing
        service     an outside account a cloud-only device is exactly as reachable as
        device_type / driver / knowledge   how any of it is driven, and what was measured
    """
    rows, lost = devices_whole()
    return {
        "devices": [{k: v for k, v in d.items() if k != "key"} for d in rows],
        "another_servers": gateway_members.another_servers(),
        # A family whose gateway did not answer, served from the store's last publish.
        "lost": [{"family": u.get("family"), "reason": u.get("detail"),
                  "types": u.get("categories") or []} for u in lost],
        "things": register.things(),
        "networks": register.networks(),
        "credentials": register.credentials(),
        "endpoints": register.endpoints(),
        "artefacts": register.artefacts(),
        "services": register.services(),
        "device_types": register.device_types(),
        "drivers": register.drivers(),
        "knowledge": register.knowledge(),
    }


def derived_depths(devices: list[dict[str, typing.Any]]) -> dict[str, int]:
    """{reach: depth} — each reach's queue depth, derived: the count of composed
    devices with a route on it, plus one, so a rule may act on every device of a reach in one
    evaluation with one fresh read beside them. Computed from the composition it is handed and
    held on no row; a `depth_ceiling` below it is a report, never a refusal."""
    count: dict = {}
    for d in devices:
        for reach in {r.get("reach") for r in d.get("routes") or [] if r.get("reach")}:
            count[reach] = count.get(reach, 0) + 1
    return {reach: n + 1 for reach, n in count.items()}


def depth_reports(devices: list[dict[str, typing.Any]], reach_rows: dict[str, dict[str, typing.Any]]) -> list[tuple[str, typing.Any, int]]:
    """[(reach, ceiling, derived)] for every reach whose declared ceiling lies below its derived
    depth — a fact about the vendor and a `busy` a rule will meet, never a broken row."""
    depths = derived_depths(devices)
    return [(k, r.get("depth_ceiling"), depths[k]) for k, r in sorted(reach_rows.items())
            if r.get("depth_ceiling") is not None and k in depths
            and int(r["depth_ceiling"]) < depths[k]]
