"""The write paths tell the truth about what happened.

Three separately-graded properties:

  a refusal never carries the FILLED url — for a key-in-path driver the filled path IS the
    credential, and a refusal is served on the open /v1/state and /v1/grid doors
  a verify-read failure AFTER an accepted write returns accepted:true, never a refusal — a 409 for
    a command that physically fired makes a retrying caller re-fire it
  a dark gateway family RAISES; it never returns [] and shrinks the register silently

    python3 tests-write-safety.py
"""
import os
import sys

REPO = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(REPO, "api"))
os.environ["RAKHWALA_ENVIRONMENT"] = "production"   # the gate is not what is under test here
# ...nor is ownership (tests-ownership-door.py grades it): this process is the owner of the two
# reaches below.
os.environ["RAKHWALA_OWNS_REACHES"] = '["lan:cottage:hue", "lan:cottage:bluos:test"]'
os.environ["RAKHWALA_REACH_DIRECTORY"] = "{}"

import act
import calls
import entry
import gateway_keys
import listed
import lookup
import readings
import refusals
import register

import homes

entry.pin("api")

fail = 0


def check(label, ok, detail=""):
    global fail
    print(f"{'ok  ' if ok else 'FAIL'}  {label}" + (f"\n          {detail}" if detail else ""))
    if not ok:
        fail = 1


# ── A REFUSAL CARRIES THE TEMPLATE, NEVER THE KEY ─────────────────────────────────────────────
HUE = {"driver": "hue", "transport": "http", "wire": "http",
       "calls": [{"verb": "set_on", "method": "PUT", "path": "/api/{key}/lights/{light_id}/state",
                  "query": None, "body": {"on": "{on}"}}]}
SECRET = "ZZZ-bridge-" + "key" + "-placeholder-ZZZ"  # pragma: allowlist secret
# Fail the WIRE, not _http itself — the redaction lives inside _http's except clause and
# that is exactly what is under test. The wire's own failure names the FILLED url, key and all,
# so the stub's refusal is what must keep it out.
import wire
import wire_http

_real_send = wire_http.HttpWire._send_urllib
wire_http.HttpWire._send_urllib = lambda self, method, url, *a: (_ for _ in ()).throw(
    wire.Unanswered(f"{url} did not answer: bridge down"))
try:
    refused = None
    try:
        calls._call(HUE, "set_on", "192.0.2.53",
                  {"key": SECRET, "light_id": "7", "on": True}, reach="lan:cottage:hue")
    except refusals.Refused as e:
        refused = str(e)
    check("a hue write refusal is raised when the bridge is down", refused is not None)
    check("  ...and the key is NOWHERE in the served detail",
          refused is not None and SECRET not in refused, refused)
    check("  ...and the template path IS there, so the refusal still says which door",
          refused is not None and "{key}" in refused, refused)
finally:
    wire_http.HttpWire._send_urllib = _real_send

# CONTROL: a refusal with the url filled into the detail must be catchable.
old_detail = f"http://192.0.2.53/api/{SECRET}/lights did not answer: bridge down"
check("CONTROL: a refusal carrying the filled url DOES leak the key (so the check above can fail)",
      SECRET in old_detail)

# ── A VERIFY-READ FAILURE IS NOT A REFUSAL ───────────────────────────────────────────────────
# act() with a driver whose write is ACCEPTED and whose verify READ raises. The result must be
# accepted:true with verified:null and a named verify_error — never a raised Refused.
BULB = {"driver": "bluos", "transport": "http-bluos", "wire": "http-bluos",
        "calls": [{"verb": "set_volume", "method": "GET", "path": "/Volume",
                   "query": {"level": "{wire}"}, "body": None},
                  {"verb": "read", "method": "GET", "path": "/Status", "query": None,
                   "body": None}]}
real_state, real_call = readings._state, calls._call
def fake_call(driver, verb, address, values, reach=None):
    return 200, {}   # the WRITE lands
def fake_state(driver, address, device, route=None):
    raise refusals.Refused("unreachable", "the verify read timed out")

# a device row + type with a verify block, minimal
DEV = {"name": "test lamp", "type": "audio-test", "key": "x",
       "routes": [{"kind": "direct", "driver": "bluos", "address": "10.0.0.9", "preferred": True,
                   "reach": "lan:cottage:bluos:test"}]}
_types = register.device_types
register.device_types = lambda: [{"type": "audio-test",
    "actions": [{"verb": "set_volume", "effect": "sets volume", "reversible": True,
                 "params": [{"name": "level", "datatype": "float", "range": "0..1"}],
                 "verify": {"field": "volume", "expect_from_param": "level"}}],
    "state": []}]
_find = lookup.find_device
lookup.find_device = lambda n: DEV
_drivers = register.drivers
register.drivers = lambda: [BULB]
_wire = calls._wire_values
calls._wire_values = lambda driver, device, route: {"level": 0.2, "wire": 20}
calls._call = fake_call
readings._state = fake_state
try:
    raised = None
    result = None
    try:
        result = act.act("test lamp", "set_volume", {"level": 0.2})
    except refusals.Refused as e:
        raised = e
    check("a verify-read failure after an accepted write does NOT raise", raised is None,
          f"raised {raised}")
    check("  ...it returns accepted:true", result and result.get("accepted") is True, str(result)[:120])
    check("  ...verified is null and a verify_error NAMES the failed read",
          result and result.get("verified") is None and "verify read" in (result.get("verify_error") or ""),
          result.get("verify_error") if result else "no result")
finally:
    readings._state, calls._call, calls._wire_values = real_state, real_call, _wire
    register.device_types, lookup.find_device, register.drivers = _types, _find, _drivers

# ── A DARK GATEWAY FAMILY RAISES, NEVER RETURNS [] ────────────────────────────────────────────
# The gateway's members read is its driver's `members` verb on its wire; a dark gateway is the read
# refused, which the register names as that family's loss. The two gateways are the suite's own, so
# both families are graded whatever homes.json names.
real_members = calls.members
calls.members = lambda route, overlay=None: (_ for _ in ()).throw(
    refusals.Refused("unreachable", f"{route.get('address')} down"))
_st = gateway_keys.somfy_token
gateway_keys.somfy_token = lambda env: "x"  # pragma: allowlist secret
try:
    GATEWAYS = tuple({"family": family, "home": homes.NAMES[0], "template": f"suite_{family}",
                      "key_prefix": f"{family}:"} for family in ("lutron", "somfy"))
    overlays = {
        "lutron": {"devices": {}, "defaults": {"suite_lutron":
                   {"routes": [{"address": "10.0.0.1", "auth_env": "X"}]}}},
        "somfy": {"devices": {}, "defaults": {"suite_somfy":
                  {"routes": [{"address": "10.0.0.2", "auth_env": "X"}]}}},
    }
    for fn_name, composer, _templates in listed._gateway_families(GATEWAYS):
        if fn_name not in overlays:
            continue
        raised = None
        try:
            composer(overlays[fn_name])
        except refusals.Unreachable:
            raised = True
        except refusals.NotConfigured:
            raised = "notconfigured"
        check(f"a dark {fn_name} gateway RAISES Unreachable, never returns a silent []",
              raised is True, f"got {raised}")
finally:
    calls.members, gateway_keys.somfy_token = real_members, _st  # pragma: allowlist secret

print("\nstatus:", "ok" if not fail else "FAILED")
sys.exit(fail)
