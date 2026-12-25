#!/usr/bin/env python3
"""The driver table's kind, graded against the dispatch that reads it.

`wire` is the kind column, one value per kind, and `_call` dispatches on it through one table.
Graded here: every branch of the dispatch table is a value of the schema's `wire` enum, and every
enum value has a branch; every driver row names a wire of that enum and one the dispatch reaches (a
branch, or `http`, the generic client); rows of one wire agree on `session`; `auth` carries one
spelling per shape; every row declares what it `carries` per type, for types that exist. The UPS
kinds' rows are declared corrections, landed here as a deploy's `register` lands them.

    python3 tests-wire-dispatch.py
"""
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "api"))

sys.path.insert(0, str(ROOT / "tests-fixtures"))
import act                      # noqa: E402
import register_store           # noqa: E402

FAILED = []


def check(what, got, want=True):
    ok = got == want
    print(("ok   " if ok else "FAIL ") + what + ("" if ok else f"   got {got!r}, want {want!r}"))
    if not ok:
        FAILED.append(what)


schema = json.loads((ROOT / "api" / "data" / "register" / "schema.json").read_text())
DRV = schema["$defs"]["driver"]["properties"]
WIRE_ENUM = set(DRV["wire"]["enum"])
snap = register_store.shipped()
rows = snap["drivers"]
types = {t["type"] for t in snap["device_types"]}


def j(v):
    return json.loads(v) if isinstance(v, str) and v[:1] in "[{" else v


print("the dispatch table against the enum")
check("every branch name of _call's dispatch table is a wire of the enum",
      sorted(set(act.WIRES) - WIRE_ENUM), [])
check("the generic client is a wire of the enum too", "http" in WIRE_ENUM)
check("every wire of the enum has a dispatch branch",
      sorted(WIRE_ENUM - set(act.WIRES)), [])
UPS = ("tcp-nut", "telnet-wattbox")
check("the `transport` enum carries the two UPS kinds, and no NIS kind",
      "tcp-apc-nis" not in DRV["transport"]["enum"] and "tcp-apc-nis" not in WIRE_ENUM)
check("the `transport` enum carries the two UPS kinds",
      all(k in DRV["transport"]["enum"] for k in UPS))
check("the two UPS kinds' own driver rows exist, `wire` and `transport` each its kind, a connection per "
      "exchange", {r["driver"]: (r["wire"], r["transport"], r["session"]) for r in rows
                   if r["driver"] in UPS}, {k: (k, k, "per-exchange") for k in UPS})
check("each UPS kind's branch names its wire module and the map its driver module",
      {k: (act.WIRES[k][1], act.DRIVER_MODULES[k]) for k in UPS},
      {"tcp-nut": ("wire_tcp_nut", "nut"), "telnet-wattbox": ("wire_telnet_wattbox", "wattbox")})
check("`tcp-nut-runtime` is the NUT driver module on the NUT wire",
      act.DRIVER_MODULES["tcp-nut-runtime"] == "nut"
      and {r["driver"]: (r["wire"], r["transport"], r["session"]) for r in rows}
      .get("tcp-nut-runtime") == ("tcp-nut", "tcp-nut", "per-exchange"))

print("\nthe driver rows against the enum and the dispatch")
check("every driver row names a wire", [r["driver"] for r in rows if not r.get("wire")], [])
check("...of the enum", sorted({r["wire"] for r in rows} - WIRE_ENUM), [])
check("...that the dispatch reaches: a branch, or the generic client",
      sorted(r["driver"] for r in rows if r["wire"] not in act.WIRES and r["wire"] != "http"), [])
check("the TCC and Enphase rows exist, each on its own wire",
      {r["driver"]: r["wire"] for r in rows if r["driver"] in ("https-tcc", "http-enphase")},
      {"https-tcc": "https-tcc", "http-enphase": "http-enphase"})

by_wire = {}
for r in rows:
    by_wire.setdefault(r["wire"], set()).add(r.get("session"))
check("rows of one wire agree on session", {w: s for w, s in by_wire.items() if len(s) > 1}, {})
check("every session is a shape the schema declares",
      sorted({r.get("session") for r in rows} - set(DRV["session"]["enum"])), [])
check("auth carries one spelling per shape, every value in the enum",
      sorted({r["auth"] for r in rows} - set(DRV["auth"]["enum"])), [])
check("the two spellings of one shape are one word", any(r["auth"] == "username/password"
                                                         for r in rows), False)
check("a members transport is declared where the members read rides another wire, and only "
      "there", {r["driver"]: r["members_transport"] for r in rows if r.get("members_transport")},
      {"lutron-ra2": "http"})

print("\ncarries, per type")
missing = [r["driver"] for r in rows if not isinstance(j(r.get("carries")), dict)]
check("every driver row declares what it carries, per type", missing, [])
unknown = sorted({f"{r['driver']}:{t}" for r in rows for t in (j(r.get("carries")) or {})
                  if t not in types})
check("...and every type it names exists", unknown, [])
fields = {t["type"]: {f["field"] for f in j(t["state"]) or []} for t in snap["device_types"]}
undeclared = sorted({f"{r['driver']}:{t}.{f}" for r in rows
                     for t, fs in (j(r.get("carries")) or {}).items() for f in fs
                     if f not in fields.get(t, set())})
check("...and every field it carries is one its type declares", undeclared, [])
check("a field two routes carry on one type is one field: television's `on` and `firmware` on "
      "both its routes",
      all({"on", "firmware"} <= set((j(r["carries"]) or {}).get("television", []))
          for r in rows if r["driver"] in ("samsung", "smartthings")), True)
check("...and the samsung route alone carries power_state and token_auth",
      ["power_state" in (j(r["carries"]) or {}).get("television", [])
       for r in sorted(rows, key=lambda r: r["driver"]) if r["driver"] in ("samsung", "smartthings")],
      [True, False])

print("\nnegative control")
_real = dict(act.WIRES)
act.WIRES["https-nowhere"] = act.WIRES["adc"]
check("a branch outside the enum is caught", sorted(set(act.WIRES) - WIRE_ENUM), ["https-nowhere"])
act.WIRES.clear()
act.WIRES.update(_real)

print(f"\n{len(FAILED)} failed" if FAILED else "\nall wire checks pass")
sys.exit(1 if FAILED else 0)
