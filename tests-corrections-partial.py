#!/usr/bin/env python3
"""A REFUSAL PART WAY DOWN THE CORRECTIONS KEEPS THE WRITES BEFORE IT.

`apply_corrections` raises at the refused one, so a list it only returned would never reach the
caller and the job would say it applied none. The caller hands its own list, which is filled as
each write lands.

    python3 tests-corrections-partial.py
"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "api"))
import corrections
import register_publish as rp

FAILURES = []


def check(label, got, want):
    ok = got == want
    print(f"{'ok  ' if ok else 'FAIL'}  {label}" + ("" if ok else f"  — got {got!r}, want {want!r}"))
    if not ok:
        FAILURES.append(label)


calls = []


def fake_patch(table, row_id, changes, timeout=30):
    calls.append(row_id)
    if row_id == 3:
        raise rp.PublishError("PATCH refused 403: no such curated column")
    return {"table": table, "id": row_id, "changed": sorted(changes)}


rp.patch_row = fake_patch
outstanding = [({"table": "haDevice", "column": "notes", "value": f"n{i}"}, i, None)
               for i in (1, 2, 3, 4)]
applied = []
try:
    corrections.apply_corrections(outstanding, done=applied)
    raised = False
except rp.PublishError:
    raised = True

check("the refusal still raises", raised, True)
check("the caller's list holds every write that landed before it", [r["id"] for _, r in applied], [1, 2])
check("nothing after the refusal is sent", calls, [1, 2, 3])
check("without a list handed in, the return is unchanged",
      [r["id"] for _, r in corrections.apply_corrections(outstanding[:2])], [1, 2])

print()
if FAILURES:
    print(f"FAILED: {len(FAILURES)} — " + ", ".join(FAILURES))
    sys.exit(1)
print("all partial-corrections checks pass")
