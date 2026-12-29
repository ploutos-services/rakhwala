"""`rakhwala.py solar-day`: one row for each CT and day, derived from history."""
import argparse
import datetime
import os
import sys
import typing

import ledger
import solar_day

DOC = """One solar_day row per CT per day, derived from history.

    rakhwala.py solar-day           derive and write every missing day of every CT
    rakhwala.py solar-day --check   prerequisites and each CT's position, by name

A DERIVATION, READING NO DEVICE. The CTs are the register's `solar-ct` rows. Per CT, now is
its newest history row; a run derives every day after the CT's newest day row up to the day
before that row's local date, in order, and takes no day argument. The minute series it reads
is written by the owner's refresh loop for the solar gateway's reach (history); api/solar_day.py says how
a day is cut.

Exit codes: 0 every CT derived; 2 a need is not set; 3 the store did not answer."""


def run(argv: list[str]) -> None:
    # EACH NEED READ BY ITS LITERAL NAME (an indirect read is invisible to the env emitter).
    needs = (("KHAJANA_KEY_JOBS", os.environ.get("KHAJANA_KEY_JOBS")),   # a name, no value — pragma: allowlist secret
             ("KHAJANA_URL", os.environ.get("KHAJANA_URL")))
    ap = argparse.ArgumentParser(description=DOC,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args(argv)
    missing = [n for n, v in needs if not v]
    stores = solar_day.Stores()
    if a.check:
        check(stores, needs)
    if missing:
        print("not configured: {} — declared in service.json, placed per ground; no defaults".format(", ".join(missing)), file=sys.stderr)
        sys.exit(2)
    derive(stores)


def check(stores: solar_day.Stores, needs: tuple[tuple[str, str | None], ...]) -> typing.NoReturn:
    """The needs and each CT's position, by name."""
    bad = []
    for n, v in needs:
        print("{!s:<4} env:{}".format("ok" if v else "FAIL", n))
        if not v:
            bad.append("env:" + n)
    if bad:
        print(f"\nstatus: degraded  missing: {bad}")
        sys.exit(1)
    try:
        keys = solar_day.cts(stores)
        print("ok   register:solar-ct  {} CT row(s): {}".format(len(keys), ", ".join(keys)))
    except (solar_day.NoCT, ledger.StoreUnavailable) as e:
        print(f"FAIL register:solar-ct  {e}")
        print("\nstatus: degraded  missing: ['register:solar-ct']")
        sys.exit(1)
    for key in keys:
        if not position(stores, key):
            bad.append("ct:" + solar_day.ct_of(key))
    print("\nstatus: %s" % ("ok" if not bad else f"degraded  missing: {bad}"))
    sys.exit(1 if bad else 0)


def position(stores: solar_day.Stores, key: str) -> bool:
    """Say how far one CT is derived. False when the store did not answer."""
    ct = solar_day.ct_of(key)
    try:
        newest = solar_day._one(stores.history, {"key": key, "order": "-as_of",
                                                 "limit": 1}, [])
        prev = solar_day._one(stores.days, {"ct": ct, "order": "-day", "limit": 1}, [])
    except ledger.StoreUnavailable as e:
        print(f"FAIL ct:{ct!s:<18} {e}")
        return False
    if newest is None:
        print(f"ok   ct:{ct!s:<18} no history row yet — nothing to derive")
        return True
    through = solar_day.local_date(newest["as_of"], newest["tz"])
    print("ok   ct:{!s:<18} newest history {} ({}); {}".format(
        ct, newest["as_of"], newest["tz"],
        "newest day row {}".format(str(prev["day"])[:10]) if prev is not None else
        "no day row — the first span starts at its oldest history row"))
    print(f"     ct:{ct!s:<18} a run derives through {(through - datetime.timedelta(days=1)).isoformat()}")
    return True


def derive(stores: solar_day.Stores) -> typing.NoReturn:
    """Write every missing day of every CT."""
    try:
        keys = solar_day.cts(stores)
    except solar_day.NoCT as e:
        print(f"not configured: {e}", file=sys.stderr)
        sys.exit(2)
    except ledger.StoreUnavailable as e:
        print(f"inconclusive: {e}", file=sys.stderr)
        sys.exit(3)
    failed = []
    for key in keys:
        try:
            _rows, said = solar_day.derive_ct(stores, key)
            print(said)
        except ledger.StoreUnavailable as e:
            print(f"inconclusive: {solar_day.ct_of(key)}: {e}", file=sys.stderr)
            failed.append(key)
    sys.exit(3 if failed else 0)
