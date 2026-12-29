#!/usr/bin/env python3
"""A gateway that does not answer `api --check` is a device, not the ground, while others answer.

A deploy that takes `api --check` as its acceptance gate rolls back on rc 1. The check's own verdict
contract is "a vendor or a device did not answer ... rc 3, never a rollback".

    python3 tests-dark-reach-row.py
"""
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent
sys.path[:0] = [str(ROOT), str(ROOT / "api")]
from commands import api_check

FAILED = []


def check(label, ok, detail=""):
    print(f"{'ok  ' if ok else 'FAIL'}  {label}" + (f"  — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED.append(label)


err = OSError(113, "No route to host")
ok, inc, detail = api_check.dark_reach_row("lighting.cottage.example", 23, err, answered=27)
check("one dark gateway among answering ones is not red", ok is True, detail)
check("  ...it is inconclusive (rc 3, never a rollback)", inc is True, detail)
check("  ...and its row names the address and how many others answer",
      "lighting.cottage.example" in detail and "27 other" in detail, detail)

ok, inc, detail = api_check.dark_reach_row("lighting.cottage.example", 23, err, answered=0)
check("no gateway answering from the ground is red", ok is False, detail)
check("  ...not inconclusive", inc is False, detail)
check("  ...and says the server's own network is at fault", "network is at fault" in detail, detail)

print(f"\n{len(FAILED)} failure(s)")
sys.exit(1 if FAILED else 0)
