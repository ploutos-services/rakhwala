#!/usr/bin/env python3
"""The houses read: each home's code, what a person calls it, and its position, from homes.json."""
import asyncio
import json
import pathlib
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent
sys.path[:0] = [str(ROOT), str(ROOT / "api")]
import doors_register
import main

import homes

FAILED = []


def check(what, got, want=True):
    ok = got == want
    print(f"{'ok  ' if ok else 'FAIL'} {what}" + ("" if ok else f"\n       got  {got!r}\n       want {want!r}"))
    if not ok:
        FAILED.append(what)


HERE = {"latitude": 38.72, "longitude": -9.14}
check("a home is told whole", homes.houses([{"name": "A", "zone": "z", "entry": "e", "spoken": "the barn", "position": HERE}]),
      [{"code": "A", "spoken": "the barn", "position": HERE}])
check("a home that says neither is called by its code, with no position", homes.houses([{"name": "A", "zone": "z"}]),
      [{"code": "A", "spoken": "A", "position": None}])
check("the order is the file's", [h["code"] for h in homes.houses([{"name": "B"}, {"name": "A"}])], ["B", "A"])
check("the settings' own homes are what is served", [h["code"] for h in homes.houses()], list(homes.NAMES))
check("the route answers with them", asyncio.run(doors_register.register_houses()), {"houses": homes.houses()})
check("the route is a GET at /v1/register/houses",
      [sorted(r.methods) for r in main.app.routes if getattr(r, "path", "") == "/v1/register/houses"], [["GET"]])


def refused(position):
    said = json.loads((ROOT / "homes.json").read_text())
    said["homes"][0]["position"] = position
    with tempfile.TemporaryDirectory() as tmp:
        path = pathlib.Path(tmp) / "homes.json"
        path.write_text(json.dumps(said))
        try:
            homes.load(path)
        except homes.BadSettings as e:
            return said["homes"][0]["name"] in str(e)
    return False


check("the southern and western ends are positions", refused({"latitude": -90, "longitude": -180}), False)
check("none is no fault", refused(None), False)
for wrong in ({"latitude": 91, "longitude": 0}, {"latitude": 0, "longitude": 181}, {"latitude": 1}, [1, 2], "1,2", {},
              {"latitude": "1", "longitude": 2}, {"latitude": True, "longitude": 2},
              {"latitude": float("nan"), "longitude": 2}, {"latitude": 1, "longitude": 2, "street": "x"}):
    check(f"{wrong} is refused, and the home named", refused(wrong), True)

print()
if FAILED:
    print(f"{len(FAILED)} FAILED: {FAILED}")
    sys.exit(1)
print("all houses checks pass")
