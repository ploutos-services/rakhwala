"""`rakhwala.py register --check`: what the publish needs, by name, and the store against what a publish would save."""
import os
import sys
import time
import typing
from collections.abc import Callable

import compose
import estate_publish
import estate_store
import front
import register
import register_publish
import register_store

import fault_log
from commands import register_check_names, register_check_rows, store_phases
from commands.found import CheckTape, Found

logger = fault_log.logger


def run() -> typing.NoReturn:
    found = Found()
    tape = CheckTape(sys.stdout)
    sys.stdout = typing.cast(typing.TextIO, tape)
    started = time.monotonic()
    register_publish.READS["requests"] = 0
    front.READS["requests"] = 0
    needs(found)
    kinds(found)
    graded(found, "store:read-back", "FAIL store:read-back     ", read_back)
    front_verdict(found)
    graded(found, "compose", "FAIL compose: ", composed)
    depths(found)
    register_check_rows.validator(found)
    register_check_rows.newly_served(found)
    graded(found, "store:row-for-row", "FAIL store:row-for-row   ", register_check_rows.row_for_row)
    register_check_rows.by_site(found)
    graded(found, "snapshot", "FAIL snapshot              ", register_check_rows.snapshot)
    register_check_names.credential_keys(found)
    graded(found, "classifier", "FAIL classifier          ", register_check_names.classifier)
    graded(found, "addresses", "FAIL addresses           ", register_check_names.addresses)
    graded(found, "seed:landing", "FAIL seed:landing        ", register_check_names.seed)
    graded(found, "corrections", "FAIL corrections         ", register_check_names.corrections_left)
    # THE PHASES OF ONE STORE REQUEST, from this ground (moved here from `estate --check`):
    # dns, tcp, tls, first byte. An instrument; it reports and never fails the check.
    phase_url = os.environ.get("KHAJANA_URL") or ""
    if phase_url:
        print("ok   store:phases        {}".format(store_phases.probe(
            phase_url.rstrip("/") + "/v1/health")))

    # WHAT THIS CHECK COST: its requests, counted where they are made, and its
    # duration, measured — never computed.
    print("ok   check:cost          {} store request(s), {} front request(s), {:.1f}s".format(
        int(register_publish.READS["requests"]), int(front.READS["requests"]),
        time.monotonic() - started))
    # THE VERDICT LAST, BY NAME. The run door serves this output's TAIL, so a failing row and
    # its reasons printed early can be cut off — every red block is said again here, above the
    # verdict (CheckTape).
    if found.bad:
        red = tape.red_blocks()
        print("-- the red lines again, so the tail carries them:")
        for line in red[-60:]:
            print(line)
        print("FAIL rows: " + ", ".join(found.bad))
    sys.stdout = tape.out
    sys.exit(1 if found.bad else 0)


def graded(found: Found, name: str, label: str, step: Callable[[Found], None]) -> None:
    """One step of the check. It names its failure, it does not die."""
    try:
        step(found)
    except Exception as e:
        logger.exception("register_check: graded")
        print(f"{label}{e}")
        found.bad.append(name)


def needs(found: Found) -> None:
    # WHAT THE STORE NEEDS, and nothing more: its address and the jobs' key. Whether it ADMITS
    # the key and holds the kinds as this build declares them is a second fact, on its own line:
    # the two can come apart.
    for k, v in (("KHAJANA_URL", os.environ.get("KHAJANA_URL")),
                 ("KHAJANA_KEY_JOBS", os.environ.get("KHAJANA_KEY_JOBS"))):   # a name, no value — pragma: allowlist secret
        print("{!s:<4} env:{}".format("ok" if v else "FAIL", k))
        if not v:
            found.bad.append(k)


def kinds(found: Found) -> None:
    """Whether the store admits the key and holds the kinds as this build declares them."""
    try:
        told = register_publish.store_usable()
        print("{!s:<4} store:kinds          {}".format(
            "ok" if not told else "FAIL",
            "the key is known, and every kind is described as schema.json declares it"
            if not told else f"{len(told)} disagreement(s) — `register --publish` describes "
                              f"a kind khajana has not been told of"))
        for d in told[:20]:
            print(f"      {d}")
        if told:
            found.bad.append("store:kinds")
    except register_publish.StoreRefused as e:
        print(f"FAIL store:kinds          {e}")
        found.bad.append("store:kinds")
    except Exception as e:   # a check names its failure, it does not die
        logger.exception("register_check: kinds")
        print("warn store:kinds          the store did not answer, so this says nothing "
              f"about the key: {e}")


def read_back(found: Found) -> None:
    # EACH TABLE IS READ ONCE. One paged read of
    # every table this check grades — the register's six, the eight information tables, the
    # sweep's two — held in the register and estate holds, so every grade below, the
    # composition's store reads included, is served from that one read. A page's body
    # carries `total`, so the counts are that read too.
    ALL = dict(register_publish.SETS_TO_TABLE, reach="haReach")
    # THE ESTATE HOLD'S LIST IS THE OWNER'S: the client's tables less
    # the register's six and the lease table; the lease table is the lease hold's alone.
    INFO = estate_store.hold_tables()
    LEASE = estate_publish.TABLES["sweep_leases"]
    got = register_publish.read_rows(
        tables={t: t for t in list(ALL.values()) + list(INFO.values()) + [LEASE]})
    found.stored = got
    register_store._held.hold({k: got[t] for k, t in ALL.items()})
    estate_store._held.hold({k: got[t] for k, t in INFO.items()})
    estate_store._leases_held.hold({"sweep_leases": got[LEASE]})
    counts = {k: len(got[t]) for k, t in ALL.items()}
    empty = [n for n, c in counts.items() if not c]
    print("{!s:<4} store:read-back      {}".format("ok" if not empty else "warn",
          ", ".join(f"{n} {c}" for n, c in counts.items())))
    if empty:
        print(f"      the store answers but holds no rows for {', '.join(empty)} — "
              f"the door and the grant are working and nothing has been published "
              f"to this ground yet")


def front_verdict(found: Found) -> None:
    # THE FRONT'S VERDICT, AS IT STANDS: the same verdict the job reads, waiting
    # on nothing — held, warming or failed with its input named, or the front not answering.
    try:
        v = front.health()
        comp = v.get("composition")
        print("{!s:<4} front:composition   {}".format(
            "ok" if comp == "held" else "warn",
            {"held": "held — the job would publish"
                     + (f"; {', '.join(x.get('gateway', '?') for x in v['composition_lost'])}"
                        f" not answering, its family from the last publish"
                        if v.get("composition_lost") else ""),
             "warming": "warming — the job would exit owner-not-composed, rc 3",
             "failed": f"failed on {v.get('composition_failed')} — the job would exit "
                       f"owner-not-composed, rc 3: {v.get('composition_detail')}"}
            .get(str(comp), f"{comp!r} — not a verdict this check knows")))
    except front.NotConfigured as e:
        print(f"FAIL front:composition   {e}")
        found.bad.append("front")
    except (front.Unreachable, front.Refused) as e:
        print(f"FAIL front:composition   owner-unreachable — {e}")
        found.bad.append("front")


def composed(found: Found) -> None:
    # THE PARTIAL PAIR, AT THE FRONT'S DOOR. This check composes nothing:
    # it reads the rows that composed and, per lost family, its name and reason, and
    # runs to the end with a family dark, naming it.
    found.devices, found.unreachable = front.partial()
    found.sets, dropped = register_publish.compose_sets(
        found.devices, register.device_types(), register.drivers(), register.knowledge())
    for u in found.unreachable:
        print(f"warn compose:lost-family  {u.get('family')}: {str(u.get('reason'))[:120]} "
              f"(fills {', '.join(u.get('types') or [])})")
    sets = found.sets
    keyless = [r for r in sets["devices"] if not r.get("key")]
    print("{!s:<4} compose: {}".format("FAIL" if keyless else "ok",
          ", ".join(f"{k} {len(v)}" for k, v in sets.items())))
    if keyless:
        found.bad.append("keyless-devices")
        print(f"      {len(keyless)} device row(s) carry no key — the door refuses them")
    for name, keys in dropped.items():
        print(f"warn  '{name}' carries key(s) the store has no column for: {keys} — "
              f"a new register field needs a column in schema.json")
    refused = register_publish.reach_refusals(sets["routes"], set(register_store.reaches()))
    print("{!s:<4} reach               {}".format(
        "ok" if not refused else "FAIL",
        f"every one of {len(sets['routes'])} route(s) names a reach that has a row"
        if not refused else f"{len(refused)} route(s) the publish would refuse"))
    for r in refused[:20]:
        print(f"      {r}")
    if refused:
        found.bad.append("reach")


def depths(found: Found) -> None:
    # EACH REACH'S DERIVED DEPTH: its device count plus one, from this
    # composition; a declared ceiling below it is reported and refuses nothing.
    if found.devices:
        deep = compose.derived_depths(found.devices)
        print("ok   reach:depth          " + ", ".join(f"{k} {v}" for k, v in sorted(deep.items())))
        for k, ceiling, derived in compose.depth_reports(found.devices, register_store.reaches()):
            print(f"warn reach:ceiling        {k}: the vendor's ceiling {ceiling} lies below "
                  f"the derived depth {derived} — a `busy` a rule will meet, not a broken row")
