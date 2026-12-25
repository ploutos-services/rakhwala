"""The route's one list and the driver's one list.

The columns of a route and of a driver are one list each, read from the schema's table section, so
no reader holds a copy that can drift from the others or from the store's model. This grades the
property wherever it lives rather than hunting a marker in one file:

    the schema's two halves agree   $defs.route / $defs.driver name exactly the table's
                                    columns the publish sends (device_key is the row's own)
    the flatteners                  emit exactly those columns, no more, no fewer
    the store readers               read back exactly those columns
    a column added to the table     reaches every reader — the negative control adds one

    python3 tests-one-list.py
"""

import json
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "api"))

import register_publish as rp  # noqa: E402
import register_store as rs  # noqa: E402

FAILED = []


def check(what, got, want=True):
    ok = got == want
    print(("ok   " if ok else "FAIL ") + what + ("" if ok else f"   got {got!r}, want {want!r}"))
    if not ok:
        FAILED.append(what)


schema = json.loads((HERE / "api" / "data" / "register" / "schema.json").read_text())
tables = schema["tables"]


def sent(table):
    return {c for c, v in tables[table]["columns"].items() if v.get("class") != "store-assigned"}


def props(name):
    return {k for k in schema["$defs"][name]["properties"] if not k.startswith("$")}


check("ROUTE_COLUMNS is the route table's sent columns", set(rp.ROUTE_COLUMNS), sent("ha_device_route"))
check("DRIVER_COLUMNS is the driver table's sent columns", set(rp.DRIVER_COLUMNS), sent("ha_driver"))
check("$defs.route names the route table's columns (device_key is the row's own)",
      props("route") | {"device_key"}, sent("ha_device_route"))
check("$defs.driver names the driver table's columns", props("driver"), sent("ha_driver"))
check("no route kind is the retired app's", schema["$defs"]["route"]["properties"]["kind"]["enum"],
      ["direct"])

dropped = {}
row, routes = rp.flatten_device(
    {"key": "k1", "routes": [{"kind": "direct", "driver": "x", "address": "a", "reach": "lan:cottage:x",
                              "preferred": True, "bogus": 1}]}, dropped)
check("flatten_device's route row is exactly ROUTE_COLUMNS", set(routes[0]), set(rp.ROUTE_COLUMNS))
check("and carries the reach it was given", routes[0]["reach"], "lan:cottage:x")
check("an undeclared route key is named, not sent", dropped.get("routes"), {"bogus"})

dropped = {}
drow = rp.flatten_driver({"driver": "x", "transport": "http", "auth": "none", "calls": {"a": 1},
                          "wire": "http", "bogus": 1}, dropped)
check("flatten_driver's row is exactly DRIVER_COLUMNS", set(drow), set(rp.DRIVER_COLUMNS))
check("calls still travels as JSON text", drow["calls"], '{"a": 1}')
check("an undeclared driver key is named, not sent", dropped.get("drivers"), {"bogus"})

real = rs._rows
try:
    rs._rows = lambda fresh=False: {
        # Listed whole, as a person's insert lists it: the overlay reads listed cells alone.
        "routes": [{"deviceKey": "k1", "kind": "direct", "driver": "x", "reach": "lan:cottage:x",
                    "curatedColumns": [c for c in rp.ROUTE_COLUMNS if c != "device_key"]}],
        "devices": [{"key": "k1", "name": "n"}],
        "drivers": [{"driver": "x", "calls": '{"a": 1}', "wire": "http"}],
    }
    ov = rs.overlay(fresh=True)
    r = ov["devices"]["k1"]["routes"][0]
    check("the store reader's route is ROUTE_COLUMNS less the row's own key",
          set(r), set(rp.ROUTE_COLUMNS) - {"device_key"})
    check("and reads the reach back", r["reach"], "lan:cottage:x")
    d = rs.drivers(fresh=True)[0]
    check("the store reader's driver is exactly DRIVER_COLUMNS", set(d), set(rp.DRIVER_COLUMNS))
    check("with calls parsed back to an object", d["calls"], {"a": 1})

    # Negative control: a column the table gains reaches every reader with no other edit.
    tables["ha_driver"]["columns"]["zz_new"] = {"type": "string", "class": "discovered"}
    real_cols = rp.DRIVER_COLUMNS
    rp.DRIVER_COLUMNS = tuple(c for c, v in tables["ha_driver"]["columns"].items()
                              if v.get("class") != "store-assigned")
    try:
        check("negative control: a new table column reaches the flattener",
              "zz_new" in rp.flatten_driver({"driver": "x"}, {}), True)
        check("and the store reader", "zz_new" in rs.drivers(fresh=True)[0], True)
    finally:
        rp.DRIVER_COLUMNS = real_cols
finally:
    rs._rows = real

print()
if FAILED:
    print(f"{len(FAILED)} FAILED: {FAILED}")
    sys.exit(1)
print("all one-list cases passed")
