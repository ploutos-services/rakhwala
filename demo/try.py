#!/usr/bin/env python3
"""The README's first steps against the demo, each answer checked:   python3 demo/try.py"""
import json
import sys
import typing
import urllib.error
import urllib.request

RAKHWALA, SIGN_IN = "http://127.0.0.1:18090", "http://127.0.0.1:18094"


def ask(path: str, body: typing.Any = None, token: str | None = None, status: int = 200) -> typing.Any:
    h = {"content-type": "application/json", **({"authorization": f"Bearer {token}"} if token else {})}
    r = urllib.request.Request(RAKHWALA + path, json.dumps(body).encode() if body else None, h)
    try:
        with urllib.request.urlopen(r, timeout=60) as a:
            got, said = a.status, json.load(a)
    except urllib.error.HTTPError as e:
        got, said = e.code, json.load(e)
    if got != status:
        sys.exit(f"{path} {body or ''}: expected {status}, got {got} {json.dumps(said)}")
    return said


def signed_in(who: typing.Any) -> typing.Any:
    with urllib.request.urlopen(f"{SIGN_IN}/token/{who}", timeout=10) as r:
        return json.load(r)["token"]


print("a read from nobody is refused")
print("  " + json.dumps(ask("/v1/register/devices", status=409))[:200])
print("\nthe devices of the home, from its bridge, its gateway and devices.json, for a resident")
said = ask("/v1/register/devices", token=signed_in("resident"))
devices = said if isinstance(said, list) else said.get("devices") or said.get("data")
for d in devices:
    print(f"  {d['name']:16} {d['type']:12} {d.get('room') or ''}")
assert {"Hall lamp", "Study shade", "Kitchen player", "Car charger"} <= {d["name"] for d in devices}

lamp = {"device": "Hall lamp", "verb": "on", "params": {}, "by": "the demo"}
print("\na command from nobody is refused")
print("  " + json.dumps(ask("/v1/act", lamp, status=409))[:200])
print("a visitor, who may not command, is refused")
print("  " + json.dumps(ask("/v1/act", lamp, signed_in("visitor"), 409))[:200])
print("a resident's is taken, and the lamp is read again to see that it is on")
done = ask("/v1/act", lamp, signed_in("resident"))
print(f"  accepted {done['accepted']}, verified {done['verified']}")
assert done["accepted"] and done["verified"]
print("a level no shade has is refused before anything is sent")
print("  " + json.dumps(ask("/v1/act", {**lamp, "device": "Study shade", "verb": "set_position", "params": {"primary": 7}},
                            signed_in("resident"), 409))[:200])
print("\nrakhwala works")
