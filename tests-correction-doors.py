#!/usr/bin/env python3
"""The four correction doors: post, move, retire, and the keys a `row` correction needs.

Graded against stores built here, through `outstanding_corrections` and the validator:

  post     absent -> outstanding; live and listed as declared -> landed, written never again;
           live and unlisted -> outstanding at its key, written by the PATCH door, which lists
           its cells; a person's device or route row declared `row` is refused by the validator
  move     a route moved under the same key: the retire, sent only while the live row holds the
           reach it retires, then the post that lands on the freed key; a retire whose key is
           absent is landed
  retire   refused by name before any write for a device key in a discovered key space — a
           family's prefix, or a `mac:` key whose sweep row is live; a route row's admitted
  keys     a `row` correction on a credential row refused by name while any live credential row
           carries no key; a `patch` correction on one is not gated

    python3 tests-correction-doors.py
"""
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "api"))

import corrections
import corrections_declared
import register_publish as rp

FAILED = []


def check(what, got, want=True):
    ok = got == want
    print(("ok   " if ok else "FAIL ") + what + ("" if ok else f"   got {got!r}, want {want!r}"))
    if not ok:
        FAILED.append(what)


def grade(declared, stored):
    out, res, unm = corrections.outstanding_corrections(corrections_declared.declared_corrections_from(declared), stored)
    return ([corrections_declared.correction_address(c) + ":" + c.get("door", "patch") for c, _i, _h in out],
            [corrections_declared.correction_address(c) + ":" + c.get("door", "patch") for c in res],
            [(corrections_declared.correction_address(c), why) for c, why in unm])


KEY = {"device_key": "adc:Partition", "kind": "direct", "driver": "adc"}
POST = {"table": "haDeviceRoute", "door": "post", "match": KEY,
        "columns": {"address": "www.alarm.com", "reach": "cloud:alarm.com", "preferred": True}}

print("post")
out, res, unm = grade([POST], {"haDeviceRoute": []})
check("absent: outstanding", (out, res, unm), (["device_key=adc:Partition+driver=adc+kind=direct:post"], [], []))
live = dict(KEY, address="www.alarm.com", reach="cloud:alarm.com", preferred=True, id=7,
            curatedColumns=["address", "preferred"])
out, res, unm = grade([POST], {"haDeviceRoute": [live]})
check("live, listed, its cells as declared: landed and written never again", (out, len(res), unm),
      ([], 1, []))
unlisted = {"haDeviceRoute": [dict(live, curatedColumns=[])]}
out, res, unm = grade([POST], unlisted)
check("live and unlisted: outstanding", (out, res, unm),
      (["device_key=adc:Partition+driver=adc+kind=direct:post"], [], []))
o, _r, _u = corrections.outstanding_corrections(corrections_declared.declared_corrections_from([POST]), unlisted)
calls = []
was = rp.patch_row, rp.insert_row
rp.patch_row = lambda t, i, ch, timeout=30: calls.append(("patch", t, i, ch)) or {}
rp.insert_row = lambda t, row, timeout=30: calls.append(("insert", t, row)) or {}
corrections.apply_corrections(o)
rp.patch_row, rp.insert_row = was
check("  ...written by the PATCH door at its key with the declared cells, never a second insert",
      [(c[0], c[2], sorted(c[3])) for c in calls],
      [("patch", KEY, ["address", "preferred", "reach"])])
try:
    corrections_declared.declared_corrections_from([{"table": "haDevice", "door": "row", "match": {"key": "adc:x"},
                                   "columns": {"name": "x"}}])
    check("a person's device row declared `row` is refused by the validator", False)
except rp.PublishError as e:
    check("a person's device row declared `row` is refused by the validator", "post" in str(e))

print("\na route moved under one key")
RETIRE = {"table": "haDeviceRoute", "door": "retire", "match": KEY, "reach": None}
old = dict(KEY, address="www.alarm.com", reach=None, preferred=True, id=3,
           curatedColumns=["address", "preferred"])
out, res, unm = grade([RETIRE, POST], {"haDeviceRoute": [old]})
check("the retire, then the post on the key it frees: both outstanding, in that order",
      (out, unm), (["device_key=adc:Partition+driver=adc+kind=direct:retire",
                    "device_key=adc:Partition+driver=adc+kind=direct:post"], []))
out, res, unm = grade([RETIRE, POST], {"haDeviceRoute": [live]})
check("once the new row holds its reach, the retire is landed and so is the post",
      (out, len(res), unm), ([], 2, []))
out, res, unm = grade([RETIRE], {"haDeviceRoute": []})
check("a retire whose key is absent is landed", (out, len(res)), ([], 1))

print("\nthe retire refusal reads the key")
for key, why in (("powerview:54", "key space a composer"), ("hue:cottage:3", "key space a composer"),
                 ("mac:00:00:5E:00:53:01", "sweep row")):
    c = {"table": "haDevice", "door": "retire", "match": {"key": key}}
    out, res, unm = grade([c], {"haDevice": [{"key": key, "id": 1}],
                                "haSweepMac": [{"mac": "00:00:5E:00:53:01"}]})
    check(f"{key}: refused by name before any write", (out, len(unm), why in (unm or [("", "")])[0][1]),
          ([], 1, True))
c = {"table": "haDevice", "door": "retire", "match": {"key": "mac:00:00:5E:00:53:02"}}
out, res, unm = grade([c], {"haDevice": [{"key": "mac:00:00:5E:00:53:02", "id": 1}],
                            "haSweepMac": [{"mac": "00:00:5E:00:53:01"}]})
check("a person-inserted mac: row with no sweep row may be retired", (len(out), unm), (1, []))
c = {"table": "haDeviceRoute", "door": "retire", "match": KEY}
out, res, unm = grade([c], {"haDeviceRoute": [old]})
check("a route row is a person's row and its retire is admitted", (len(out), unm), (1, []))
c = {"table": "haSweepMac", "door": "retire", "match": {"mac": "00:00:5E:00:53:01"}}
out, res, unm = grade([c], {"haSweepMac": [{"mac": "00:00:5E:00:53:01", "id": 4}]})
check("a sweep row's retire is admitted, the names file gone", (len(out), unm), (1, []))

print("\nno keyed write before the seed")
ROW = {"table": "haEstateCredential", "door": "row", "insert": True, "match": {"key": "hue-cottage"},
       "columns": {c: None for c in ("item", "org", "held", "owned_by_item", "unlocks", "source")}}
PATCH = {"table": "haEstateCredential", "match": {"key": "hue-cottage"}, "column": "notes",
         "value": "Eight downlights."}
creds = [{"key": "hue-cottage", "item": "Hue Cottage", "notes": "old", "id": 1},
         {"key": None, "item": "unkeyed", "id": 2}]
out, res, unm = grade([ROW, PATCH], {"haEstateCredential": creds})
check("a row correction on a credential row is refused by name while a live row has no key",
      [why[:32] for _a, why in unm], ["REFUSED: the seed has not landed"])
check("...and a patch correction on a credential row is not gated", len(out), 1)
out, res, unm = grade([ROW], {"haEstateCredential": [creds[0]]})
check("every live row keyed: the row correction is graded like any other", unm, [])

print(f"\n{len(FAILED)} failed" if FAILED else "\nall correction-door checks pass")
sys.exit(1 if FAILED else 0)
