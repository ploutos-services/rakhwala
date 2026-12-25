"""Composing the curated register from the STORE gives what the publisher was given.

THE SHAPES ARE NOT SYMMETRICAL, which is the thing that makes this non-obvious: a curated file holds
OVERRIDES keyed by register key and a block of per-type route templates, while the store holds the
COMPOSED OUTPUT, the defaults already expanded.

So register_store does not reconstruct the overlay. It reconstructs what the overlay PRODUCES, which
is what _compose actually consumes. This file grades that claim by taking the composed rows,
flattening them exactly as the publisher does, serving them back in the door's own camelCase shape,
and asserting the reconstruction returns the same values.

    python3 tests-register-store.py
"""

import json
import os
import pathlib
import sys

sys.path.insert(0, "api")

import register_publish as rp  # noqa: E402
import register_store as rs  # noqa: E402

HERE = pathlib.Path(__file__).resolve().parent
# THE CURATED SEED IS A TEST FIXTURE, NOT THE APPLICATION'S DATA: the store is the only authority the
# running program reads. These cases need whole rows to grade a flattener and a reader against, and
# nothing in api/ can reach this directory.
DATA = HERE / "tests-fixtures" / "register-seed"
# A register's composed rows, {"device_rows": [...]}, for the device cases; a household's own, so it
# is not carried here.
EXPORT = HERE / "tests-fixtures" / "register-export.json"
FAILURES = []


def check(label, got, want=True):
    if got == want:
        print(f"  ok    {label}")
    else:
        print(f"  FAIL  {label}\n          got  {str(got)[:300]!r}\n          want {str(want)[:300]!r}")
        FAILURES.append(label)


def as_store(rows):
    """The rows as the store's read door serves them: camelCase, plus its own bookkeeping, and NULL
    COLUMNS OMITTED, which is the reason the reconstruction must not assume a key is present."""
    out = []
    for i, r in enumerate(rows):
        o = {"id": i + 1, "isDeleted": False, "created": "2030-01-01T00:00:00Z"}
        for k, v in r.items():
            if v is None or v == "":
                continue
            p = k.split("_")
            o[p[0] + "".join(w.title() for w in p[1:])] = v
        out.append(o)
    return out


if not os.path.exists(EXPORT):
    print("NOT MEASURED (no captured export): the equivalence needs "
          "tests-fixtures/register-export.json — the composed rows the store was loaded "
          "from. The curated-file cases below still grade.")
    exp = None
else:
    exp = json.load(open(EXPORT))

# THE SNAPSHOT IS THE STORE'S OWN ROWS, so the reader is graded against them directly: served the way
# the door serves them, read back through register_store, and flattened again by the publisher —
# which must give the snapshot's rows back, cell for cell.
import register_snapshot as sn  # noqa: E402
snap, _stamp = sn.load(DATA)
snap["ha_device_type"], snap["ha_driver"] = rs.shipped()["device_types"], rs.shipped()["drivers"]
SNAP = {"device_types": "ha_device_type", "drivers": "ha_driver", "knowledge": "ha_knowledge"}
sets, _ = rp.compose_sets(exp["device_rows"] if exp is not None else [], [], [], [])
for _n, _t in SNAP.items():
    sets[_n] = snap[_t]

# Serve them back the way the door does, and let register_store read them.
rs._held.hold({n: as_store(v) for n, v in sets.items()}, at=float("inf"))
curated_types, curated_drivers, curated_knowledge = (
    snap["ha_device_type"], snap["ha_driver"], snap["ha_knowledge"])

print("the three curated kinds round-trip through the store")
back_types = rs.device_types()
check("device_types: same count", len(back_types), len(curated_types))
check("...and every type's actions survive as objects, not text",
      all(isinstance(t.get("actions"), list) for t in back_types if "actions" in t))
check("...and the JSON state column parses back",
      all(not isinstance(t.get("state"), str) for t in back_types if "state" in t))
check("...and the store's comment column lands back as $comment",
      sum(1 for t in back_types if "$comment" in t),
      sum(1 for t in curated_types if t.get("comment")))

back_drivers = rs.drivers()
check("drivers: same count", len(back_drivers), len(curated_drivers))
check("...and calls/limits come back as objects",
      all(not isinstance(d.get("calls"), str) for d in back_drivers if "calls" in d))

back_k = rs.knowledge()
check("knowledge: same count", len(back_k), len(curated_knowledge))

# THE ROUND TRIP: the reader's objects, flattened by the publisher, are the snapshot's rows.
_again, _dropped = rp.compose_sets([], back_types, back_drivers, back_k)
for _n, _t in SNAP.items():
    _lag = [x for x in sn.behind({_t: sn.normalise(_t, _again[_n])}, {_t: snap[_t]})
            if x[0] == _t]
    check(f"{_t}: read and re-flattened, every snapshot row comes back unchanged", _lag, [])
check("...and the reader carries no key the publisher drops", _dropped, {})

# ── the devices, which is where the shapes disagree ─────────────────────────────────────
if exp is None:
    print("\nNOT MEASURED here: the device equivalence needs the export")
else:
    print("\nthe devices reconstruct what the overlay PRODUCES")
    ov = rs.overlay()
    check("one entry per composed device", len(ov["devices"]), len(exp["device_rows"]))

    CURATED = ("name", "house", "room", "type", "controllable", "notes", "identity_note")
    bad, cells = [], 0
    for d in exp["device_rows"]:
        got = ov["devices"].get(d["key"])
        if got is None:
            bad.append((d["key"], "missing from the reconstruction"))
            continue
        for col in CURATED:
            want = d.get(col)
            if want is None or want == "":
                continue          # the door omits nulls; absence is agreement
            cells += 1
            if got.get(col) != want:
                bad.append((d["key"], col, want, got.get(col)))
    check(f"every curated value survives ({cells} cells over {len(exp['device_rows'])} devices)",
          bad[:5], [])

    # THE ROUTES ARE THE HALF THE FILE EXPRESSED AS TEMPLATES, so they are the interesting one.
    want_routes = sum(len(d.get("routes") or []) for d in exp["device_rows"])
    got_routes = sum(len(v.get("routes") or []) for v in ov["devices"].values())
    check("every route comes back", got_routes, want_routes)
    check("...including every vendor addressing id",
          sum(1 for v in ov["devices"].values()
              for r in (v.get("routes") or []) if r.get("gateway_id")),
          sum(1 for d in exp["device_rows"]
              for r in (d.get("routes") or []) if r.get("gateway_id")))

    # DISCOVERED COLUMNS MUST NOT COME BACK. They are the sweep's, re-read live every
    # composition; handing the store's copy back would make this a second authority.
    leaked = sorted({c for v in ov["devices"].values()
                     for c in v if c in ("mac", "serial", "ip", "ip_kind", "firmware",
                                         "model", "vendor", "dhcp_hostname", "vendor_id",
                                         "network_segment", "reachable_from")})
    check("no discovered column is served as curated", leaked, [])

print("\nan unreachable store REFUSES — it never composes a short register")
rs._held.clear()
_orig = rp.read_rows
rp.read_rows = lambda *a, **k: (_ for _ in ()).throw(rp.PublishError("door down"))
try:
    rs.overlay(fresh=True)
    check("a dead store raises rather than returning empty", False)
except rs.StoreUnavailable as e:
    check("a dead store raises rather than returning empty", True)
    check("...and says there is nothing to fall back to",
          "nothing to fall back to" in str(e) and "will not invent" in str(e))
finally:
    rp.read_rows = _orig

# ── THE JSON COLUMNS ROUND-TRIP, AND THE ROUND TRIP IS IDEMPOTENT ─────────────────────
#
# `_un` must be the exact inverse of `register_publish._dumps`. A `_un` that parses only text opening
# with `[` or `{` hands back a JSON column holding a STRING scalar still carrying its quotes, and
# each further publish adds a layer of them.
#
# IDEMPOTENCE IS THE PROPERTY, NOT EQUALITY. A reader that merely returns "something"
# passes an equality check against itself; what this store needs is that publishing twice
# writes the same bytes, because the composer reads its own input back out of the
# store. So each case asserts BOTH: the value survives, and a second publish is a no-op.
for _name, _v in (
        ("a prose string", "A move takes about 20 s and the position does not read back."),
        ("an object", {"a": 1, "b": [2, 3]}),
        ("a list", [1, "two", None]),
        ("nothing at all", None),
        ("the empty string", ""),
        ("a string carrying quotes", 'he said "no"'),
        ("an em dash and a number", "err 209 — the shade lies")):
    _stored = rp._dumps(_v)
    _back = rs._un(_stored)
    check(f"a JSON column holding {_name} reads back as itself", _back == _v)
    check(f"...and a second publish of {_name} writes the same bytes",
          rp._dumps(_back) == _stored)

# A value written by something OTHER than the flattener does not parse, and is returned
# untouched rather than guessed at — the reader never invents a shape for it.
_raw = "written by hand, and not JSON at all"
check("text that is not JSON comes back untouched", rs._un(_raw) == _raw)

# A LONG PROSE VALUE, the shape a driver's `limits` holds: if `_un` ever narrows to brackets and
# braces, this case goes red.
_prose = ("THE BRIDGE ACCEPTS COMMANDS FOR LAMPS THAT ARE NOT THERE. A PUT to a light "
          "whose state.reachable is false returns success and changes nothing.")
check("the hue limits prose does not gain a quoting level per publish",
      rp._dumps(rs._un(rp._dumps(_prose))) == rp._dumps(_prose))


print()
if FAILURES:
    print(f"{len(FAILURES)} FAILED")
    sys.exit(1)
print("all graded, all ok")
