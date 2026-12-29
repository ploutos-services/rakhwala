"""`register --check`: the names. Each credential's key, each name's kind, each address, and what the files here declare."""
import concurrent.futures
import json
import socket

import corrections
import corrections_declared
import gateway_keys
import register
import register_publish

from commands.found import Found, Row
from settings_folder import FOLDER


def credential_keys(found: Found) -> None:
    # THE CREDENTIAL TABLE'S KEYS: a live row with a null `key` is red by name —
    # "the seed has not landed" — the same red the keyed write refuses on.
    unkeyed = [({register_publish._norm_key(k): v for k, v in r.items()}).get("item")
               for r in (found.stored or {}).get("haEstateCredential") or []
               if not ({register_publish._norm_key(k): v for k, v in r.items()}).get("key")]
    print("{!s:<4} store:credential-keys {}".format(
        "ok" if not unkeyed else "FAIL",
        "every live credential row carries its key" if not unkeyed else
        f"{len(unkeyed)} live row(s) carry no key — the seed has not landed: "
        + ", ".join(str(i) for i in unkeyed[:6])))
    if unkeyed:
        found.bad.append("store:credential-keys")


def classifier(found: Found) -> None:
    # THE CLASSIFIER. Its rules are pairwise disjoint over the names it
    # classifies — a name two rules claim, or a rule and the exclusion list, is red; every
    # `unclassified` row is listed by name; a rename that changed a row's kind is reported,
    # the row still served.
    devices = found.devices
    rules = register._classifier()
    names = sorted({d["name"] for d in devices
                    if str(d.get("key") or "").startswith("mac:") and d.get("name")})
    twice = []
    for n in names:
        claims = [t["type"] for t in rules["types"] if register._claims(n, t["match"])]
        if register._claims(n, rules["excluded"]["match"]):
            claims.append("$excluded")
        if len(claims) > 1:
            twice.append(f"{n} <- {', '.join(claims)}")
    print("{!s:<4} classifier:disjoint  {}".format(
        "ok" if not twice else "FAIL",
        f"{len(names)} name(s), each claimed by at most one rule" if not twice
        else f"{len(twice)} name(s) two rules claim"))
    for t in twice[:20]:
        print(f"      {t}")
    if twice:
        found.bad.append("classifier:disjoint")
    uncl = sorted(d["name"] for d in devices if d.get("type") == "unclassified")
    print("{!s:<4} classifier:unclassified {}{}".format(
        "ok" if not uncl else "warn", len(uncl),
        (": " + ", ".join(uncl)) if uncl else ""))
    swept = register._sweep_rows()
    moved = []
    for d in devices:
        k = str(d.get("key") or "")
        v = swept.get(k[4:].upper()) if k.startswith("mac:") else None
        if v and v.get("name") and d.get("name") != v.get("name"):
            before = register._classify(v["name"]) or register.INFRASTRUCTURE_TYPE
            after = register._classify(d["name"]) or register.INFRASTRUCTURE_TYPE
            if before != after:
                moved.append(f"{v['name']!r} -> {d['name']!r}: {before} -> {after}")
    if moved:
        print(f"warn classifier:renamed   {len(moved)} rename(s) moved a row's kind; "
              f"each row is still served")
        for m_ in moved[:20]:
            print(f"      {m_}")


def route_host_names(devices: list[Row]) -> list[str]:
    """The route addresses that name a host, sorted. A cloud unit's address is its path at the
    vendor (an eero's `/2.2/eeros/<id>`), which names no host and has nothing to resolve."""
    return sorted({r.get("address") for d in devices for r in d.get("routes") or []
                   if r.get("address") and not str(r["address"]).startswith("/")})


def resolves(name: str) -> tuple[str, str | None]:
    """(the name, why it does not resolve here or None)"""
    try:
        socket.getaddrinfo(name, None)
        return name, None
    except OSError as e:
        return name, str(e)


def addresses(found: Found) -> None:
    # ADDRESSES. Every named route address resolves on the ground this runs on
    # — a name with no answer is red by name; a null-address route whose device the last
    # sweep did not see (no observed ip, no lease) is red; a row whose lease and observed
    # ip disagree is reported.
    devices = found.devices
    named = route_host_names(devices)
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        answered = list(pool.map(resolves, named))
    dead = [f"{n}: {why}" for n, why in answered if why]
    print("{!s:<4} address:names        {}".format(
        "ok" if not dead else "FAIL",
        f"{len(named)} named route address(es) resolve here" if not dead
        else f"{len(dead)} of {len(named)} do not resolve on this ground"))
    for d_ in dead[:20]:
        print(f"      {d_}")
    if dead:
        found.bad.append("address:names")
    # A ROUTE WHOSE DRIVER READS ITS DAEMON FROM ITS `auth_env` (the NUT and NIS routes,
    # see `auth_env`) is not resolved here: its driver's answer grades it.
    unseen = [str(d.get("name")) for d in devices
              if any(r.get("address") is None
                     and r.get("driver") not in gateway_keys.DAEMON_ROUTED_DRIVERS
                     for r in d.get("routes") or [])
              and not (d.get("network") or {}).get("ip")]
    print("{!s:<4} address:endpoints    {}".format(
        "ok" if not unseen else "FAIL",
        "every device that is its own endpoint has a lease or an observed ip"
        if not unseen else "a device the last sweep did not see: " + ", ".join(unseen)))
    if unseen:
        found.bad.append("address:endpoints")
    disagree = [f"{d.get('name')}: lease {(d.get('network') or {}).get('ip')}, "
                f"seen at {(d.get('network') or {}).get('observed_ip')}"
                for d in devices
                if (d.get("network") or {}).get("ip_kind") == "lease"
                and (d.get("network") or {}).get("observed_ip")
                and (d.get("network") or {}).get("observed_ip")
                != (d.get("network") or {}).get("ip")]
    if disagree:
        print(f"warn address:moved        {len(disagree)} row(s) whose lease and "
              f"observed ip disagree")
        for d_ in disagree[:20]:
            print(f"      {d_}")


def seed(found: Found) -> None:
    # THE SEED'S LANDING. Per row the fixture names: a
    # live row without its list is red by name; a row the store does not serve live is
    # named and not red — the store serves live rows alone, so retired and absent
    # read the same here.
    with open(FOLDER / "tests-fixtures" / "register-seed" / "devices-overlay.json",
              encoding="utf-8") as f:
        fixture = json.load(f)["devices"]
    live_dev = {({register_publish._norm_key(k): v for k, v in r.items()}).get("key"):
                ({register_publish._norm_key(k): v for k, v in r.items()})
                for r in (found.stored or {}).get("haDevice") or []}
    unlisted = [k for k in fixture
                if k in live_dev and not live_dev[k].get("curatedcolumns")]
    gone = [k for k in fixture if k not in live_dev]
    print("{!s:<4} seed:landing         {} fixture row(s): {} live and listed, {} live "
          "and unlisted, {} not live".format(
              "ok" if not unlisted else "FAIL", len(fixture),
              int(len(fixture) - len(unlisted) - len(gone)), len(unlisted), len(gone)))
    for k in unlisted[:20]:
        print(f"      UNLISTED {k}")
    for k in gone[:20]:
        print(f"      not live (retired or never held) {k}")
    if unlisted:
        found.bad.append("seed:landing")


def corrections_left(found: Found) -> None:
    # THE CORRECTIONS, graded against the same one read: outstanding (a real
    # work item), already-landed (a no-op whose entry should be deleted), unmatched or
    # refused (red, by name — never counted as landed).
    declared = corrections_declared.declared_corrections()
    if not declared:
        print("ok   corrections         none declared — the finished state")
    else:
        out, res, unm = corrections.outstanding_corrections(declared,
                                                                  stored=found.stored)
        # The summary AFTER its entries: the run door serves the tail, and a summary
        # printed above 191 entries never reached it.
        for c, _rid, have in out:
            print(f"      OUTSTANDING {corrections_declared.correction_name(c)} {corrections_declared.correction_address(c)} "
                  f"({c.get('ticket', 'no ticket')}) — the store holds "
                  f"{str(have)[:80]!r}; `register --publish` applies it")
        for c in res:
            print(f"      landed      {corrections_declared.correction_name(c)} {corrections_declared.correction_address(c)} "
                  f"({c.get('ticket', 'no ticket')}) — delete this entry")
        for c, why in unm:
            print(f"      UNMATCHED   {corrections_declared.correction_name(c)} {corrections_declared.correction_address(c)} — {why}")
        print("{!s:<4} corrections         {} declared: {} outstanding, {} already "
              "landed, {} unmatched".format("FAIL" if unm else ("warn" if out else "ok"),
                 len(declared), len(out), len(res), len(unm)))
        if unm:
            found.bad.append("corrections")
