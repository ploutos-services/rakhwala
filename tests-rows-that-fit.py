#!/usr/bin/env python3
"""No register row that breaks schema.json is saved, and no other row waits for it.

THE CASES ARE READ FROM THE SCHEMA: every enum, required list and pattern of a stored table's
shape is broken once, in a row that is right otherwise, and the write that carries it must refuse
it. One that no row here reaches is a failure too, so a new one cannot go untested.

    python3 tests-rows-that-fit.py
"""
import ast
import copy
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent
sys.path[:0] = [str(ROOT / "api"), str(ROOT / "tests-fixtures")]

import corrections
import estate_publish
import keep
import keep_wire
import khajana_stub
import register_publish as rp
import register_validate as rv

import homes

FAILED = []


def check(what, got, want=True):
    ok = got == want
    print(f"{'ok  ' if ok else 'FAIL'}  {what}" + ("" if ok else f"  — got {got!r}, want {want!r}"))
    if not ok:
        FAILED.append(what)


HOME = homes.NAMES[0]
SCHEMA = rv._schema()["$defs"]
SHIPPED = ROOT / "api" / "data" / "register"
TYPES = json.loads((SHIPPED / "device-types.json").read_text())
DRIVERS = json.loads((SHIPPED / "drivers.json").read_text())
ROUTE = {"kind": "direct", "driver": "hue", "address": "lamp.example.org", "reach": "lan:x",
         "preferred": True}


def device(key="mac:AA", **more):
    return {"key": key, "name": "Porch lamp", "house": HOME, "type": "light", "controllable": True,
            "ids": {"mac": "AA"}, "network": {"segment": "main", "ip": None, "ip_kind": "lease",
                                              "reachable_from": []},
            "routes": [dict(ROUTE)], **more}


FACT = {"subject": "lamp", "fact": "it is on the porch", "probe": "looked", "measured": "2026-01-01",
        "source": "a person"}
ONE_BY_ONE = {
    "reaches": [{"key": "cloud:x", "kind": "cloud", "min_period_seconds": 300,
                 "min_period_source": "declared"}],
    "things": [{"name": "roof", "house": HOME, "category": "building", "status": "present", "source": "s"}],
    "networks": [{"name": "main", "house": HOME, "cidr": "192.0.2.0/24", "reachable_from": [],
                  "owner": "o", "source": "s"}],
    "endpoints": [{"name": "door", "house": HOME, "url": "https://example.org", "auth": "none",
                   "state": "live", "source": "s"}],
    "artefacts": [{"name": "leases", "shape": "series", "write_mode": "append", "store": "files",
                   "writer": "w", "owner": "o", "source": "s"}],
    "services": [{"name": "power", "kind": "utility", "house": HOME, "reachable": "api",
                  "serves": [], "source": "s"}],
    "credentials": [{"key": "a-key", "item": "an item", "held": True, "unlocks": [], "source": "s"}],
}
RIGHT = {"devices": [device(), device("mac:DD", **{"$held": {"family": "hue", "reason": None}})], "device_types": TYPES, "drivers": DRIVERS, "knowledge": [FACT],
         **ONE_BY_ONE}

SEEN = set()


def breaks(shape, value, at=(), name=""):
    """[(where in the schema, path in the row, what to put there)], for each rule a row reaches."""
    if "$ref" in shape:
        ref = shape["$ref"].rsplit("/", 1)[1]
        yield from breaks(SCHEMA[ref], value, at, ref)
        return
    for word, wrong in (("enum", "no such word"), ("pattern", " \n ")):
        if word in shape:
            yield f"{name} {word}", at, wrong
    if isinstance(value, dict):
        for c in shape.get("required") or []:
            if c in value:
                yield f"{name} required", (*at, c), None
        for c, s in (shape.get("properties") or {}).items():
            if value.get(c) is not None:
                yield from breaks(s, value[c], (*at, c), f"{name}/{c}")
        for n, s in enumerate(shape.get("allOf") or []):
            # A rule between cells: what its `then` asks for, taken away where the `if` holds.
            import jsonschema
            if jsonschema.Draft202012Validator(s["if"]).is_valid(value):
                yield from breaks(s["then"], value, at, f"{name}/allOf{n}/then")
    if isinstance(value, list) and "items" in shape:
        for n, v in enumerate(value):
            yield from breaks(shape["items"], v, (*at, n), f"{name}/items")
    for n, s in enumerate(shape.get("anyOf") or []):
        if (s.get("type") == "array") == isinstance(value, list):
            yield from breaks(s, value, at, name if "$ref" in s else f"{name}/anyOf{n}")


def rules(shape, name):
    """Where the schema states an enum, a required list or a pattern of a value that must hold."""
    if not isinstance(shape, dict):
        return
    for word in ("enum", "pattern", "required"):
        if word in shape:
            yield f"{name} {word}"
    for c, s in (shape.get("properties") or {}).items():
        yield from rules(s, f"{name}/{c}")
    if "items" in shape:
        yield from rules(shape["items"], f"{name}/items")
    for n, s in enumerate(shape.get("allOf") or []):
        yield from rules(s["then"], f"{name}/allOf{n}/then")
    for n, s in enumerate(shape.get("anyOf") or []):
        yield from rules(s, f"{name}/anyOf{n}")


def broken(row, path, wrong):
    row = copy.deepcopy(row)
    into = row
    for p in path[:-1]:
        into = into[p]
    if wrong is None and len(path) > 1:
        del into[path[-1]]
    else:
        into[path[-1]] = wrong
    return row


def refused_by_publish(kind, row):
    five = {"devices": [], "device_types": TYPES, "drivers": [], "knowledge": [], kind: [row]}
    if kind == "device_types":            # beside the other types, which its `requires` may name
        five[kind] = [t for t in TYPES if t["type"] != row.get("type")] + [row]
    if kind == "devices" and "routes" not in row:
        row["routes"] = None
    sets, _dropped = rp.compose_sets(five["devices"], five["device_types"], five["drivers"],
                                     five["knowledge"])
    return bool(rv.rows_that_do_not_fit(sets, five["devices"])[kind])


SENT = []
real_upsert, keep.upsert = keep.upsert, lambda table, row, **k: SENT.append(row) or {}


def upsert(kind, row):
    """What becomes of a whole row, as its source gives it."""
    return upsert_flat(kind, row if kind == "reaches" else estate_publish.flatten(kind, row, {}))


def upsert_flat(kind, flat):
    return alone("haReach" if kind == "reaches" else estate_publish.TABLES[kind], flat)


def alone(table, flat):
    del SENT[:]
    try:
        rp.upsert_row(table, flat)
        return "saved" if SENT else "nothing"
    except rp.PublishError as e:
        return "sent and refused" if SENT else ("refused" if "does not fit" in str(e) else str(e))


print("what a type or a driver names, and no type has")
NEEDY = next(t for t in TYPES if any(a.get("requires") for a in t.get("actions") or []))
for what, cell in (("a field", {"field": "no_such_field"}), ("a type", {"device": "no-such-type"}), ("a value", {"equals": "NOT_A_STATE"})):
    row = copy.deepcopy(NEEDY)
    next(a for a in row["actions"] if a.get("requires"))["requires"][0].update(cell)
    check(f"a `requires` that names {what} which is not there: the publish leaves the type out", refused_by_publish("device_types", row), True)
    check("  ...and alone it is refused before it is sent", alone("haDeviceType", rp.flatten_type(row, {})), "refused")
check("as shipped it is saved", (refused_by_publish("device_types", NEEDY), alone("haDeviceType", rp.flatten_type(NEEDY, {}))), (False, "saved"))
SHIPPED_DRIVERS = json.loads((ROOT / "api/data/register/drivers.json").read_text())
CALLS = next(d for d in SHIPPED_DRIVERS if d.get("wire") == "http" and d.get("calls"))
row = copy.deepcopy(CALLS)
row["calls"][0]["path"] = "/x/{nobodys_input}"
check("a template with a place that nothing fills is refused alone too", alone("haDriver", rp.flatten_driver(row, {})), "refused")
check("as shipped it is saved ", alone("haDriver", rp.flatten_driver(CALLS, {})), "saved")

print("every rule of the schema, broken once")
bad = []
for kind, rows in RIGHT.items():
    for row in rows:
        shape = rv.KINDS[kind][0]
        served = {k: v for k, v in row.items() if k != "key"} if kind == "devices" else row
        wrong_ones = [b for b in breaks(SCHEMA[shape], served, (), shape) if b[0] not in SEEN
                      or kind in ONE_BY_ONE]
        for where, path, wrong in wrong_ones:
            one = broken(row, path, wrong)
            if kind in ONE_BY_ONE:
                said = upsert(kind, one) == "refused"
            else:
                said = refused_by_publish(kind, one)
            if said:
                SEEN.add(where)
            else:
                bad.append((where, path))
check("each was refused, and nothing was sent", [b for b in bad if b[0] not in SEEN], [])
stated = {r for k in RIGHT for r in rules(SCHEMA[rv.KINDS[k][0]], rv.KINDS[k][0])}
for ref in ("route", "action", "verify_entry"):
    stated |= set(rules(SCHEMA[ref], ref))
check(f"all {len(stated)} the schema states were tried", sorted(stated - SEEN), [])
check("the rows are right as they are",
      ([(k, upsert(k, r)) for k, rows in ONE_BY_ONE.items() for r in rows if upsert(k, r) != "saved"],
       [k for k in ("devices", "device_types", "drivers", "knowledge")
        for r in RIGHT[k] if refused_by_publish(k, copy.deepcopy(r))]), ([], []))

print("\na single write answers for what it carries")
end = estate_publish.flatten("endpoints", ONE_BY_ONE["endpoints"][0], {})
check("a program's row without its person's word is saved",
      (upsert_flat("endpoints", {k: v for k, v in end.items()
                             if k in ("house", "name") or k not in keep.persons("ha_estate_endpoint")}),
       "state" in keep.persons("ha_estate_endpoint")), ("saved", True))
keep.upsert = real_upsert


def why(act, *a):
    try:
        act(*a)
    except rp.PublishError as e:
        return str(e)
    return ""


store = khajana_stub.Khajana().env()
for what, act in {
        "a person's word that the enum does not have":
            (rp.patch_row, "haEstateEndpoint", {"house": HOME, "name": "door"}, {"state": "gone"}),
        "a needed cell emptied": (rp.patch_row, "haDevice", {"key": "mac:AA"}, {"name": None}),
        "a device's cell inside an object": (rp.insert_row, "haDevice", {"key": "mac:AA", "ip_kind": "x"}),
        "a route's address that is no address":
            (rp.insert_row, "haDeviceRoute", {"device_key": "mac:AA", "kind": "direct", "driver": "hue",
                                              "address": "a b"})}.items():
    check(f"{what} is refused", "does not fit" in why(*act))
check("the table of a person's words takes no write of its own",
      "through the row" in why(rp.upsert_row, "haSaid", {"kind": "device", "which": "x", "cells": {}}))
check("nothing was sent for any of them", store.asked("/v1/save"), [])
check("a table with no shape passes", rv.write_refusals("haSweepMac", {"mac": 3}, True), [])

for what, act in {
        "a number the store would cut to nothing":
            (rp.upsert_row, "haReach", {**ONE_BY_ONE["reaches"][0], "min_period_seconds": 0.5}),
        "a list that is an object": (rp.insert_row, "haDevice", {"key": "mac:AA", "reachable_from": "{}"}),
        "a key with a line break after it":
            (rp.upsert_row, "haEstateCredential", estate_publish.flatten(
                "credentials", {**ONE_BY_ONE["credentials"][0], "key": "a-key\n"}, {})),
        "a day that is no day": (rp.upsert_row, "haKnowledge", {**FACT, "measured": "last week"}),
        "a column nobody has": (rp.insert_row, "haDeviceRoute", {
            "device_key": "mac:AA", "kind": "direct", "driver": "hue", "$comment": "x"}),
        "a table nobody has": (rp.upsert_row, "haNothing", {"key": "x"})}.items():
    check(f"{what} is refused by name", why(*act) != "")
check("...and nothing was sent", store.asked("/v1/save"), [])

print("\nthe publish leaves a wrong row out")


def publish(*devices, knowledge=(FACT,)):
    sets, _d = rp.compose_sets(devices, TYPES, DRIVERS, knowledge)
    receipt = rp.publish(sets, devices)
    return receipt, rp.check_receipt(sets, receipt)


def held():
    got = rp.read_rows()
    return ({r["key"]: r["name"] for r in got["devices"]},
            {r["device_key"]: r["address"] for r in got["routes"]}, len(got["knowledge"]))


A, B = device(), device("mac:BB", name="Hall lamp")
_r, problems = publish(A, B)
check("right rows are saved", (problems, held()), ([], (
    {"mac:AA": "Porch lamp", "mac:BB": "Hall lamp"},
    {"mac:AA": "lamp.example.org", "mac:BB": "lamp.example.org"}, 1)))
bad_a = device(name="New name", routes=[dict(ROUTE, address="a b")])
receipt, problems = publish(bad_a, device("mac:BB", name="Kitchen lamp"), device("mac:CC", name=None))
check("a wrong device keeps its saved row and route, the others are saved, a new wrong one is not",
      (problems, held()), ([], ({"mac:AA": "Porch lamp", "mac:BB": "Kitchen lamp"},
                                {"mac:AA": "lamp.example.org", "mac:BB": "lamp.example.org"}, 1)))
check("nothing is retired by it", {k: receipt[k]["retired"] for k in receipt},
      dict.fromkeys(rp.SETS_TO_TABLE, 0))
check("each is named", sorted(receipt["devices"]["left"]), ["mac:AA", "mac:CC"])
publish(B)
check("a device that is gone still goes", held()[0], {"mac:BB": "Hall lamp"})
check("a row that was not composed is refused",
      "not graded" in why(lambda: rp.publish(rp.compose_sets([A], TYPES, DRIVERS, [])[0], [])))

print("\nthe corrections")
SENT = []
real = rp.patch_row, rp.retire_row, rp.insert_row
rp.patch_row = lambda t, k, ch, timeout=30: SENT.append(("patch", ch)) or {}
rp.retire_row = lambda t, k, timeout=30: SENT.append(("retire", k["device_key"])) or {}
rp.insert_row = lambda t, r, timeout=30: SENT.append(("post", r["device_key"])) or {}


def route(key, address):
    """A route moved to another driver."""
    match = {"device_key": key, "kind": "direct", "driver": "hue"}
    return [({"table": "haDeviceRoute", "door": "retire", "match": match, "reach": "lan:x"}, None, None),
            ({"table": "haDeviceRoute", "door": "post", "match": {**match, "driver": "tuya"},
              "columns": {"address": address, "reach": "lan:y"}}, None, "absent")]


def name(n):
    return ({"table": "haDevice", "key": f"mac:{n}", "column": "name",
             "value": n if isinstance(n, str) else None}, {"key": f"mac:{n}"}, None)


done = []
said = why(lambda: corrections.apply_corrections(
    [name("one"), name(3), ({"table": "haDevice", "key": "mac:four", "column": "model", "value": "m"}, {}, None),
     *route("mac:AA", "a b"), *route("mac:BB", "b.example.org"), name("two")], done=done))
check("a refused one and the retire that makes room for it are not sent, the others are",
      SENT, [("patch", {"name": "one"}), ("retire", "mac:BB"), ("post", "mac:BB"), ("patch", {"name": "two"})])
check("...the caller has each that landed, and each refused one is named",
      (len(done), "mac:3" in said, "mac:AA" in said, "mac:four" in said), (4, True, True, True))
rp.patch_row = lambda t, k, ch, timeout=30: rp._asked(_away)


def _away(**k):
    raise keep_wire.Away("the store does not answer")


said = why(lambda: corrections.apply_corrections([name("one"), name(3)]))
check("a store that does not answer stops the list, and a refused one is still named",
      ("does not answer" in said, "mac:3" in said), (True, True))
rp.patch_row, rp.retire_row, rp.insert_row = real

print("\nno other module saves a table that has a shape")
# The writers of keep.py, keep_said.py and keep_once.py, and who may call each: a new caller is added here with its table's reason.
MAY = {"api/register_publish.py", "api/ledger.py"}
WRITERS = {"save", "_put", "upsert", "insert", "publish", "said_by_person", "retire", "once"}


def calls(source):
    return {n.attr for n in ast.walk(ast.parse(source)) if isinstance(n, ast.Attribute)
            and isinstance(n.value, ast.Name) and n.value.id in ("keep", "keep_said", "keep_once") and n.attr in WRITERS}


found = {str(p.relative_to(ROOT)) for d in ("api", "commands", "logic", ".") for p in (ROOT / d).glob("*.py")
         if not p.name.startswith(("tests-", "keep_")) and calls(p.read_text())}
check("the callers of the store's writers", found, MAY)
check("the scan sees a call", calls("import keep\nkeep.upsert('haReach', {})"), {"upsert"})
import ledger

shaped = [v for v in vars(ledger).values() if isinstance(v, ledger.Store) and rv._shape_of(v.table)]
sent = len(store.asked("/v1/save"))
for s in shaped:
    for put in (s.put, s.put_day):
        try:
            put({"key": "mac:AA"})
        except ledger.StoreUnavailable:
            pass   # refused, which the count below shows
check("a ledger's table has no shape, or its door only reads",
      ([s.table for s in shaped], len(store.asked("/v1/save")) - sent), (["ha_device"], 0))

print()
if FAILED:
    print(f"FAILED: {len(FAILED)} — " + ", ".join(FAILED))
    sys.exit(1)
print("all checks pass")
