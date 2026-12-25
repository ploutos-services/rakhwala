#!/usr/bin/env python3
"""Where a route with no address of its own sends (act._address).

  * a null-address route resolves from the register: the device's network name, else its lease
  * the network name is the PREFERRED route's address, so when that route goes through another
    reach it is not this route's endpoint: a television whose preferred route is the vendor's cloud
    has the cloud's host for its network name, and its LAN route reads the lease instead
  * a route's own address always wins

    python3 tests-route-address.py
"""
import pathlib
import sys

REPO = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(REPO / "api"))

import act  # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print(f"{'ok  ' if ok else 'FAIL'}  {label}" + (f"\n          {detail}" if detail and not ok
                                                    else ""))
    if not ok:
        FAILED.append(label)


LAN = {"kind": "direct", "driver": "samsung", "address": None, "preferred": False,
       "reach": "lan:cottage:samsung"}
CLOUD = {"kind": "direct", "driver": "smartthings", "address": "api.smartthings.com",
         "preferred": True, "reach": "cloud:smartthings"}
tv = {"name": "Samsung TV", "routes": [LAN, CLOUD],
       "network": {"name": "api.smartthings.com", "ip": "192.0.2.83"}}
got = act._address({"driver": "samsung"}, tv, LAN)
check("a LAN route on a device whose preferred route is the cloud reads the lease, not the cloud "
      "host", got == "192.0.2.83", got)

named = {"name": "Gree unit", "routes": [dict(LAN, driver="gree", reach="lan:cottage:gree")],
         "network": {"name": "gree-1.cottage.example", "ip": "192.0.2.5"}}
got = act._address({"driver": "gree"}, named, named["routes"][0])
check("a network name no other reach's route carries is still preferred to the lease",
      got == "gree-1.cottage.example", got)

same = {"name": "two LAN routes", "routes": [
    dict(LAN, address="192.0.2.7", preferred=True),
    dict(LAN, driver="samsung-identity")], "network": {"name": "192.0.2.7", "ip": "192.0.2.8"}}
got = act._address({"driver": "samsung-identity"}, same, same["routes"][1])
check("a name the same reach's preferred route carries is this route's endpoint too",
      got == "192.0.2.7", got)

got = act._address({"driver": "smartthings"}, tv, CLOUD)
check("a route's own address wins", got == "api.smartthings.com", got)

print("\nstatus:", "ok" if not FAILED else "FAILED")
sys.exit(1 if FAILED else 0)
