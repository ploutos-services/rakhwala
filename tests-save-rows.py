#!/usr/bin/env python3
"""A rule's row that stayed in the journal is saved from there, on khajana's stand-in.
tests/ground/save-rows.py runs the same on khajana itself.

    python3 tests-save-rows.py
"""
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent
sys.path[:0] = [str(ROOT), str(ROOT / "api"), str(ROOT / "tests-fixtures")]

import khajana_stub  # noqa: E402
import save_rows  # noqa: E402

FAILED = []


def check(what, ok, got=""):
    print(("ok   " if ok else "FAIL ") + what + ("" if ok else f"   got {str(got)[:900]}"), flush=True)
    if not ok:
        FAILED.append(what)


k = khajana_stub.Khajana().env()


try:
    save_rows.scenario(check)
finally:
    k.stop()
print(f"\n{len(FAILED)} failed" if FAILED else "\nall pass")
sys.exit(1 if FAILED else 0)
