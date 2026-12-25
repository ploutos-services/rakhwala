#!/usr/bin/env python3
"""`register --check`'s address:names resolves the route addresses that name a host, and passes over
a cloud unit's path at its vendor (an eero's `/2.2/eeros/<id>`), which names none.

    python3 tests-route-host-names.py
"""
import importlib.util
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "api"))
spec = importlib.util.spec_from_file_location("rk", str(ROOT / "rakhwala.py"))
rk = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rk)

FAILED = []


def check(what, got, want):
    ok = got == want
    print(("ok   " if ok else "FAIL ") + what + ("" if ok else f"   got {got!r}, want {want!r}"))
    if not ok:
        FAILED.append(what)


devices = [
    {"routes": [{"address": "lighting.cottage.example"}, {"address": None}]},
    {"routes": [{"address": "/2.2/eeros/10000001"}]},
    {"routes": [{"address": "192.0.2.15"}, {"address": "lighting.cottage.example"}]},
    {"routes": None},
]
check("host names and ips are resolved, once each, sorted",
      rk.route_host_names(devices), ["192.0.2.15", "lighting.cottage.example"])
check("an eero's path at the cloud is not a name",
      "/2.2/eeros/10000001" in rk.route_host_names(devices), False)
check("no routes, no names", rk.route_host_names([]), [])

print(f"\n{len(FAILED)} failed" if FAILED else "\nall checks pass")
sys.exit(1 if FAILED else 0)
