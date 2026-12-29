"""`register --check`: the store's rows against the shapes, against the composition and against the committed snapshot."""
import estate_publish
import register_publish
import register_snapshot
import register_store
import register_validate
import validate_rules

import fault_log
from commands.found import Found

logger = fault_log.logger


def validator(found: Found) -> None:
    # THE VALIDATOR GATES HERE: the store's rows from the one read
    # above and the front's composition in its served form, against schema.json — keys and
    # values. A refused row is red, by name; at compose the owner only reports it.
    devices, stored = found.devices, found.stored
    if stored is None:
        return
    try:
        sets = register_validate.shaped(
            {k: stored.get(t) or [] for k, t in
             list(register_store.HOLD_TABLES.items())
             + [(k, estate_publish.TABLES[k]) for k in register_validate.INFORMATION]})
        if devices:
            sets["devices"] = devices
        refused = register_validate.grade(sets)
        names = register_validate.refused_names(refused)
        print("{!s:<4} validator           {}".format(
            "ok" if not refused else "FAIL",
            f"{sum(len(v) for v in sets.values())} row(s) graded against schema.json; "
            "none refused" if not refused else
            f"{len(names)} row(s) refused — each named below"))
        for line in register_validate.row_lines(refused):
            print(f"      {line}")
        if refused:
            found.bad.append("validator")
        # EACH REACH'S REFRESH PERIOD, DERIVED: min(half the smallest
        # max_age_seconds, the smallest history_seconds) over the fields its routes
        # carry, raised to the reach row's floor.
        reaches = register_store.reaches(rows={"reach": stored.get("haReach") or []})
        for _k, _p in validate_rules.derived_periods(
                sets["device_types"], sets["drivers"], devices, reaches).items():
            print("ok   reach:period         {}: {}".format(_k, (
                "no period — every field it carries is `meta`, so it never cycles"
                if _p["period"] is None else
                f"derived {_p['derived']:g}s, floor "
                + (f"{_p['floor']:g}s" if _p["floor"] is not None else "none")
                + f", period {_p['period']:g}s ({_p['devices']} device(s))")))
        for _k, _f, _age, _floor in validate_rules.age_reports(
                sets["device_types"], sets["drivers"], devices, reaches):
            print(f"warn reach:age            {_k}: {_f} max_age_seconds {_age:g} is under "
                  f"twice the floor {float(_floor):g}s — served stale between cycles")
        for _d, _drv, _verb, _f in validate_rules.not_carried(
                sets["device_types"], sets["drivers"], devices):
            print(f"warn not-carried          {_d} via {_drv}: {_verb} reads {_f}, which "
                  f"the driver does not carry — the attempt is the probe")
    except Exception as e:   # a check names its failure, it does not die
        logger.exception("register_check_rows: validator")
        print(f"FAIL validator           did not run: {type(e).__name__}: {e}")
        found.bad.append("validator")


def newly_served(found: Found) -> None:
    # WHAT A PUBLISH WOULD NEWLY SERVE, BY TYPE: the composed rows the
    # store does not yet hold. A devices page reads the store, so these are the rows
    # that land on it.
    devices, stored = found.devices, found.stored
    if found.sets is None or stored is None:
        return
    held_keys = {({register_publish._norm_key(k): v for k, v in r.items()}).get("key")
                 for r in stored.get("haDevice") or []}
    new_by_type: dict = {}
    for d in devices:
        if d.get("key") not in held_keys:
            new_by_type.setdefault(d.get("type") or "(none)", []).append(d.get("name"))
    print("{!s:<4} store:not-yet-held   {}".format(
        "ok", "every composed row is held" if not new_by_type else
        ", ".join(f"{t} {len(v)}" for t, v in sorted(new_by_type.items()))
        + " — rows a publish would newly serve"))
    for t, names in sorted(new_by_type.items()):
        print(f"      {t}: {', '.join(str(n) for n in names[:12])}"
              + (f" and {len(names) - 12} more" if len(names) > 12 else ""))


def row_for_row(found: Found) -> None:
    # ROW FOR ROW, not row COUNTS. A total agrees with a publish that wrote the
    # right NUMBER of wrong rows; the check compares cells and prints the SIZE of what it
    # compared. A partial compose is not compared: every device behind a dark gateway would
    # read as a row the store invented, and that is the ground's, not a defect.
    sets, devices, stored = found.sets, found.devices, found.stored
    if sets is None:
        raise register_publish.PublishError(
            "nothing was composed, so there is nothing to compare the store against "
            "— see the compose line above for which input is missing. The store "
            "read-back above is unaffected: it asks the door and needs no compose.")
    if stored is None:
        raise register_publish.PublishError("the store did not answer — see above")
    if found.unreachable:
        print(f"warn store:row-for-row    NOT COMPARED — {len(found.unreachable)} gateway family(ies) did "
              "not answer, so this compose is partial and every device behind them "
              "would read as a row the store invented. Named above as "
              "compose:lost-family.")
        return
    five = {k: stored[t] for k, t in register_publish.SETS_TO_TABLE.items()}
    # ANOTHER SERVER'S ROWS ARE ITS OWN CHECK'S: here they are what the store held
    # some minutes ago, and that server may have saved newer ones since.
    theirs = {d["key"] for d in devices if d.get("$another_server")}
    if theirs:
        print(f"ok   another-servers        {len(theirs)} device(s) of "
              + ", ".join(sorted({d["$another_server"]["reach"] for d in devices
                                  if d.get("$another_server")}))
              + " are not compared here; that server's own check does")
        for name, col in (("devices", "key"), ("routes", "device_key")):
            five[name], sets[name] = (
                [r for r in rows_ if {register_publish._norm_key(k): v for k, v in
                                      r.items()}.get(register_publish._norm_key(col))
                 not in theirs] for rows_ in (five[name], sets[name]))
    probs, covered = register_publish.compare_rows(sets, five)
    drift = covered.pop("$drift", {})
    size = ", ".join(f"{n} {r} rows/{c} cells" for n, (r, c) in covered.items())
    print("{!s:<4} store:row-for-row    {}".format("ok" if not probs else "FAIL", size))
    for pr in probs[:20]:
        print(f"      {pr}")
    if len(probs) > 20:
        print(f"      ... and {len(probs) - 20} more")
    if probs:
        found.bad.append("store:row-for-row")
    if drift:
        print("      store is older than the sweep on {} — {}. Not a fault; the "
              "next publish closes it.".format(", ".join(f"{k} x{v}" for k, v in sorted(drift.items())),
                 "discovered columns only"))
    sent_g, held_g = register_publish.gateway_id_coverage(sets, five)
    print("{!s:<4} store:gateway_id     composed {} route(s) carry one, store holds {}".format("ok" if sent_g and sent_g == held_g else "FAIL", int(sent_g), int(held_g)))
    if not (sent_g and sent_g == held_g):
        found.bad.append("store:gateway_id")


def by_site(found: Found) -> None:
    # THE SWEEP SETS, SPLIT BY SITE — because a TOTAL cannot answer the question these two
    # sets are actually asked. A whole-set write by one site that retires the other's rows
    # shows one house between sweeps, so each site's run must leave the other's rows
    # standing.
    for name in ("sweep_macs", "sweep_leases"):
        rows = (found.stored or {}).get(estate_publish.TABLES[name]) or []
        if not rows:
            continue
        per: dict = {}
        for r in rows:
            site = ({register_publish._norm_key(k): v
                     for k, v in r.items()}.get("site") or "(none)")
            per[site] = per.get(site, 0) + 1
        # BOTH SITES OR IT SAYS SO. One site alone is not proof of a fault — a site may
        # genuinely hold no leases — but it is the shape the retirement bug made, so
        # it is called out rather than left for a reader to notice a number changed.
        mark = "ok  " if len(per) > 1 else "warn"
        print("{!s:<4}  store:by-site {!s:<14} {}{}".format(
            mark, name, ", ".join(f"{k} {v}" for k, v in sorted(per.items())),
            "" if len(per) > 1 else
            "  — ONE SITE ONLY. Either the other has nothing, or a whole-set write "
            "retired it."))


def snapshot(found: Found) -> None:
    # THE DEPLOYED SNAPSHOT AGAINST THE STORE, ROW FOR ROW. The
    # snapshot is a stamped copy the suite reads; a store edited since it was taken is
    # `snapshot-behind`, named by table and row. Reported, never red: the store is the
    # authority, and the cure is a new snapshot committed from a development tree. The stamp is printed
    # beside the verdict and never compared — a store row carries no edit time.
    snap, stamp = register_snapshot.load()
    live = register_snapshot.take(
        lambda tables: {t: (found.stored or {}).get(c) or [] for t, c in tables.items()})
    lag = register_snapshot.behind(snap, live)
    stamp_s = ("UNSTAMPED" if not stamp else
               f"stamp {stamp.get('world')} {stamp.get('read_at')}")
    print("{!s:<4} snapshot              {}; {} row(s) differ from this store".format("ok" if not lag else "warn", stamp_s, len(lag)))
    for t, k, what in lag[:20]:
        print(f"      snapshot-behind {t} {'/'.join(str(x) for x in k)}: {what}")
    if len(lag) > 20:
        print(f"      ... and {len(lag) - 20} more")
