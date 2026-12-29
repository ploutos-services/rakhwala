"""`rakhwala.py proof`: users can work."""
import argparse
import os
import sys

import ledger
import solar_day

from logic import door

DOC = """Proof that users can work.

    rakhwala.py proof    the register at its own door; one solar_day row written back and read

STEP 1, THE REGISTER: GET /v1/register/devices at this instance's own listener answers 200 with
at least one row. STEP 2, A WRITE READ BACK: the newest solar_day row is got from the store, saved back
unchanged, and got again equal. Nothing
changes value and no device is commanded, so it runs on every ground.

Exit codes: 0 both steps passed; 1 a step failed (the step is named); 2 a need is not set."""

FIELDS = ("day", "ct", "delivered_wh", "received_wh", "delivered_counter_start",
          "delivered_counter_end", "received_counter_start", "received_counter_end",
          "read_start_at", "read_end_at", "tz", "source")


def register_answers() -> bool:
    """Step 1: the register's own door has a device."""
    try:
        # THE DOOR CLIENT IS THE ONE WAY IN (tests-import-scan.py): this program imports no client.
        rows = door._get("/v1/register/devices", "composition", timeout=30)
        # The door answers {"devices": [...], ...} (api/main.py register_devices).
        rows = rows.get("devices") if isinstance(rows, dict) else rows
        ok = isinstance(rows, list) and len(rows) > 0
        print("{!s:<4} step 1 register: GET /v1/register/devices answered {} row(s)".format("ok" if ok else "FAIL", int(len(rows) if isinstance(rows, list) else 0)))
    except (door.Refused, door.Unreachable, door.NotConfigured) as e:
        ok = False
        print(f"FAIL step 1 register: GET /v1/register/devices: {str(e)[:300]}")
    return ok


def write_reads_back() -> bool:
    """Step 2: the newest solar_day row, saved as it was and got again."""
    stores = solar_day.Stores()
    try:
        row = solar_day._one(stores.days, {"order": "-day", "limit": 1}, [])
        if row is None:
            raise ledger.StoreUnavailable("solar_day holds no row to write back")
        mine = {k: row.get(k) for k in FIELDS}
        stores.days.put_day(mine)
        back = solar_day._one(stores.days, {"ct": mine["ct"], "day": mine["day"], "limit": 1}, [])
        same = back is not None and all(str(back.get(k)) == str(mine[k]) for k in FIELDS)
        print("{!s:<4} step 2 write: solar_day {} {} PUT back and read {}".format("ok" if same else "FAIL", mine["ct"], str(mine["day"])[:10],
                 "equal" if same else "DIFFERENT"))
        ok = same
    except ledger.StoreUnavailable as e:
        ok = False
        print(f"FAIL step 2 write: {str(e)[:300]}")
    return ok


def run(argv: list[str]) -> None:
    ap = argparse.ArgumentParser(description=DOC,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.parse_args(argv)
    # EACH NEED READ BY ITS LITERAL NAME (an indirect read is invisible to the env emitter).
    needs = (("RAKHWALA_API_BIND", os.environ.get("RAKHWALA_API_BIND")),
             ("KHAJANA_KEY_JOBS", os.environ.get("KHAJANA_KEY_JOBS")),   # a name, no value — pragma: allowlist secret
             ("KHAJANA_URL", os.environ.get("KHAJANA_URL")))
    missing = [n for n, v in needs if not v]
    if missing:
        print("not configured: {} — declared in service.json, placed per ground; no defaults".format(", ".join(missing)))
        sys.exit(2)
    failed = [name for name, passed in (("register", register_answers), ("write", write_reads_back)) if not passed()]
    print("\nstatus: %s" % ("ok" if not failed else f"red  failed: {failed}"))
    sys.exit(1 if failed else 0)
