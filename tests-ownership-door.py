"""The write gate is ownership, at the act door, graded with a counting stub.

What this proves, each against the real act module with `calls._call` replaced by a stub that
counts every call by verb (reads included, since every driver call passes `_call`):

  zero an act from another world is refused `wrong-world`, an act on a reach this instance does
       not own is refused `not-owner` — the refusal its outcome and a journal line — and the
       write count stays at ZERO; no command-ledger row is written for a refusal
  sel  the selector's two arms, every process handed the owned set as one shared env file hands
       it: entry `api` gated by ownership and writing a ledger row; every other entry — each logic
       entry, which acts at its instance's door, and a relay — refused before any
       wire
  req  a `requires` reading that disagrees is refused `precondition-unmet` naming the device,
       the field and the reading; a `set_and_hold` on a TCC unit whose answer lacks
       `deviceLive` is refused `stale-precondition` — never admitted, never `reachable: false`;
       the Trane's `set_mode` is admitted with `reachable` outside nexia's `carries`, the
       outcome carrying `requires: not-carried`
  led  with the store stubbed down, an act is accepted, verified and answered with a
       `ledger_ref` the door minted; the row lands ONCE when the stub answers, and `--check`'s
       source reports `ledger-behind` in between; the row carries the caller's `by`; a queue
       past its depth journals its oldest row whole and counts it `ledger-lost`
  wall the fresh read admits `rakhwala@<own world>` and `<the owning agent>@<any world>`; never `rakhwala@dev`
       at production; an act admits `rakhwala@<own world>` alone

    python3 tests-ownership-door.py
"""
import contextlib
import io
import json
import os
import pathlib
import sys

REPO = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(REPO / "api"))

import act
import calls
import compose
import entry
import ledger
import lookup
import ownership
import refusals
import register
import seam

fail = 0


def check(label, ok, detail=""):
    global fail
    print(f"{'ok  ' if ok else 'FAIL'}  {label}" + (f"\n          {detail}" if detail and not ok
                                                    else ""))
    if not ok:
        fail = 1


# ── a register of three devices on three reaches ─────────────────────────────────────────────
LAMP = {"name": "Test Lamp", "type": "lamp", "key": "hue:7", "ids": {"gateway_id": "7"},
        "controllable": True,
        "routes": [{"kind": "direct", "driver": "hue", "address": "192.0.2.1",
                    "auth_env": "HUE_KEY", "reach": "lan:cottage:hue", "preferred": True}]}
TCC_UNIT = {"name": "Test Thermostat", "type": "thermostat", "key": "tcc:1",
            "ids": {"gateway_id": "1"}, "controllable": True,
            "routes": [{"kind": "direct", "driver": "https-tcc", "address": "tcc",
                        "gateway_id": "1", "auth_env": "TCC_CABIN", "reach": "cloud:tcc",
                        "preferred": True}]}
TRANE = {"name": "Test Trane", "type": "thermostat", "key": "nexia:2",
         "ids": {"gateway_id": "2"}, "controllable": True,
         "routes": [{"kind": "direct", "driver": "nexia", "address": "nexia",
                     "gateway_id": "2", "auth_env": "NEXIA_COTTAGE", "reach": "cloud:nexia",
                     "preferred": True}]}
DEVICES = [LAMP, TCC_UNIT, TRANE]
TYPES = [
    {"type": "lamp", "state": [], "actions": [
        {"verb": "on", "effect": "turns it on", "reversible": True, "params": [],
         "verify": {"field": "on", "expect": True}, "duration_seconds": 0}]},
    {"type": "thermostat", "state": [], "actions": [
        {"verb": "set_mode", "effect": "sets the mode", "reversible": True,
         "params": [{"name": "mode", "datatype": "string", "range": "off|cool|heat",
                     "required": True}],
         "requires": [{"device": "self", "field": "reachable", "equals": True}],
         "verify": {"field": "mode", "expect_from_param": "mode"}, "duration_seconds": 0},
        {"verb": "set_and_hold", "effect": "holds a setpoint", "reversible": True,
         "params": [{"name": "temperature", "datatype": "float", "range": "50..90",
                     "required": True}],
         "requires": [{"device": "self", "field": "reachable", "equals": True}],
         "verify": {"field": "setpoint", "expect_from_param": "temperature"},
         "duration_seconds": 0}]},
]
DRIVERS = [
    {"driver": "hue", "transport": "http", "wire": "http",
     "carries": {"lamp": ["on", "brightness", "reachable"]},
     "calls": [{"verb": "read", "method": "GET", "path": "/api/{key}/lights/{light_id}"},
               {"verb": "set_on", "method": "PUT", "path": "/api/{key}/lights/{light_id}/state",
                "body": {"on": "{on}"}}]},
    {"driver": "https-tcc", "transport": "https", "wire": "https-tcc",
     "carries": {"thermostat": ["mode", "setpoint", "reachable"]},
     "calls": [{"verb": "read"}]},
    {"driver": "nexia", "transport": "https", "wire": "https-nexia",
     "carries": {"thermostat": ["mode", "setpoint"]},
     "calls": [{"verb": "read"}, {"verb": "set_mode"}]},
]

READINGS = {
    "hue": {"on": True, "brightness": 1.0, "reachable": True},
    "https-tcc": {"mode": "cool", "setpoint": 74, "reachable": None},   # deviceLive absent
    "nexia": {"mode": "cool", "setpoint": 74},
}
CALLS = []


def counting_call(driver, verb, address, values, reach=None):
    """The counting stub at calls._call: every call, counted by verb; a read answers the
    canned reading, a write lands."""
    CALLS.append((driver["driver"], verb, reach))
    if verb == "read":
        got = dict(READINGS[driver["driver"]])
        if driver["driver"] == "hue":            # the bridge's own shape; act's reader reshapes it
            return 200, {"state": {"on": got["on"], "bri": 254, "reachable": got["reachable"]}}
        return 200, got
    if driver["driver"] == "nexia" and verb == "set_mode":
        READINGS["nexia"]["mode"] = values.get("mode")
    return 200, {}


def writes():
    return [c for c in CALLS if c[1] not in seam.READ_VERBS]


saved = [(m, n, getattr(m, n)) for m, n in (
    (compose, "devices"), (register, "device_types"), (register, "drivers"), (lookup, "find_device"))]
saved_act = (calls._call, calls._wire_values)
compose.devices = lambda: DEVICES
register.device_types = lambda: TYPES
register.drivers = lambda: DRIVERS
lookup.find_device = lambda name: next(d for d in DEVICES if d["name"] == name)
calls._call = counting_call
calls._wire_values = lambda driver, device, route: {"gateway_id": device["ids"]["gateway_id"]}

ENV_KEYS = ("RAKHWALA_ENVIRONMENT", "RAKHWALA_OWNS_REACHES", "RAKHWALA_REACH_DIRECTORY")


@contextlib.contextmanager
def world(env, owns, role):
    """One shared env file, as every unit on a ground reads it, and one entry."""
    kept = {k: os.environ.get(k) for k in ENV_KEYS}
    os.environ["RAKHWALA_ENVIRONMENT"] = env
    os.environ["RAKHWALA_OWNS_REACHES"] = json.dumps(sorted(owns))
    os.environ["RAKHWALA_REACH_DIRECTORY"] = "{}"
    ownership.reset()
    entry.pin(role)
    try:
        yield
    finally:
        for k, v in kept.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        ownership.reset()
        entry.reset()


class StoreStub:
    """The owner's door: down until told otherwise, then it takes rows by key."""

    def __init__(self):
        self.up = False
        self.rows = {}
        self.puts = 0

    def put(self, row):
        self.puts += 1
        if not self.up:
            raise ledger.StoreUnavailable("stub: the store is down")
        self.rows[row["ledger_ref"]] = row


def fresh_writer(stub, depth=ledger.QUEUE_DEPTH):
    w = ledger.Writer(put=stub.put, depth=depth, retry_seconds=3600)
    w._start = lambda: None          # the suite drives the writer by hand, no thread
    ledger.WRITER = w
    return w


ALL = {"lan:cottage:hue", "cloud:tcc", "cloud:nexia"}

try:
    # ── ANOTHER WORLD, AND A REACH NOT OWNED: refused, zero writes ──────────────────────
    stub = StoreStub()
    w = fresh_writer(stub)
    with world("production", ALL, "api"):
        CALLS.clear()
        err = None
        try:
            act.act("Test Lamp", "on", identity="CN=rakhwala@dev")
        except refusals.Refused as e:
            err = e
        check("an act from another world is refused `wrong-world`",
              err is not None and err.reason == "wrong-world", repr(err))
        check("  ...and nothing was called at all — not even a read", CALLS == [], str(CALLS))
    with world("development", set(), "api"):
        CALLS.clear()
        out = io.StringIO()
        err = None
        with contextlib.redirect_stderr(out):
            try:
                act.act("Test Lamp", "on", by="drill")
            except refusals.Refused as e:
                err = e
        check("an act on an unowned reach is refused `not-owner`",
              err is not None and err.reason == "not-owner", repr(err))
        check("  ...the refusal names the reach", err is not None and "lan:cottage:hue" in err.detail,
              getattr(err, "detail", ""))
        check("  ...and a journal line says so", "not-owner" in out.getvalue()
              and "Test Lamp" in out.getvalue(), out.getvalue()[:200])
        check("  ...and the write count stays at zero", writes() == [], str(writes()))
        check("  ...and no precondition read paid a vendor either", CALLS == [], str(CALLS))
        check("  ...and no command-ledger row was queued", w.behind() == 0 and stub.puts == 0)

    # ── THE SELECTOR'S TWO ARMS, the owned set handed to every process alike ────────────────
    with world("production", ALL, "api"):
        CALLS.clear()
        r = act.act("Test Lamp", "on", by="drill")
        check("entry `api`, owning the reach: the act is accepted and written",
              r.get("accepted") is True and len(writes()) == 1, str(writes()))
        check("  ...the write was dispatched with the route's reach",
              writes() and writes()[0][2] == "lan:cottage:hue", str(writes()))
        check("  ...and its row is QUEUED for the ledger, not written to a file",
              w.behind() == 1)
    # THE LOGIC WRITES NO DEVICE ITSELF: each logic entry acts at its instance's door, so
    # in its own process it is refused before any wire like every entry that is not the owner.
    for role in ("presence", "arrive", "shades", "command-check", "relay", None, "sweep"):
        with world("production", ALL, role):
            CALLS.clear()
            err = None
            with contextlib.redirect_stderr(io.StringIO()):
                try:
                    act.act("Test Lamp", "on")
                except refusals.Refused as e:
                    err = e
            check(f"entry {role!r}: refused before any wire", err is not None
                  and err.reason == "not-owner" and CALLS == [], f"{err!r} {CALLS}")

    # ── THE GATE INSIDE _call, past act(): a direct call is asked the same question ───────────
    calls._call = saved_act[0]
    try:
        with world("production", {"cloud:tcc"}, "api"):
            err = None
            with contextlib.redirect_stderr(io.StringIO()):
                try:
                    calls._call(DRIVERS[0], "set_on", "192.0.2.1", {"on": True}, reach="lan:cottage:hue")
                except refusals.Refused as e:
                    err = e
            check("`_call` refuses a write to an unowned reach `not-owner` before dispatch",
                  err is not None and err.reason == "not-owner", repr(err))
            err = None
            with contextlib.redirect_stderr(io.StringIO()):
                try:
                    calls._call(DRIVERS[0], "set_on", "192.0.2.1", {"on": True})
                except refusals.Refused as e:
                    err = e
            check("  ...and a write that names no reach", err is not None
                  and err.reason == "not-owner", repr(err))
    finally:
        calls._call = counting_call

    # ── REQUIRES: unmet, stale, not-carried ──────────────────────────────────────────────────
    with world("production", ALL, "api"):
        CALLS.clear()
        READINGS["hue"]["reachable"] = False
        TYPES[0]["actions"][0]["requires"] = [{"device": "self", "field": "reachable",
                                               "equals": True}]
        err = None
        try:
            act.act("Test Lamp", "on")
        except refusals.Refused as e:
            err = e
        check("a `requires` reading that disagrees is refused `precondition-unmet`",
              err is not None and err.reason == "precondition-unmet", repr(err))
        check("  ...naming the device, the field and the reading",
              err is not None and "Test Lamp" in err.detail and "reachable" in err.detail
              and "False" in err.detail, getattr(err, "detail", ""))
        check("  ...read before the write, and nothing written", writes() == []
              and any(c[1] == "read" for c in CALLS), str(CALLS))
        TYPES[0]["actions"][0].pop("requires")
        READINGS["hue"]["reachable"] = True

        CALLS.clear()
        err = None
        try:
            act.act("Test Thermostat", "set_and_hold", {"temperature": 74})
        except refusals.Refused as e:
            err = e
        check("set_and_hold on a TCC unit whose answer lacks deviceLive: `stale-precondition`",
              err is not None and err.reason == "stale-precondition", repr(err))
        check("  ...never admitted (no write), never served as reachable:false",
              writes() == [] and "null" in (getattr(err, "detail", "") or ""),
              getattr(err, "detail", ""))

        CALLS.clear()
        r = act.act("Test Trane", "set_mode", {"mode": "heat"})
        check("the Trane's set_mode is ADMITTED with reachable outside nexia's carries",
              r.get("accepted") is True and len(writes()) == 1, str(r)[:200])
        check("  ...the outcome carries `requires: not-carried`",
              [x.get("verdict") for x in r.get("requires") or []] == ["not-carried"],
              str(r.get("requires")))
        check("  ...and no read was paid for the field nexia does not carry",
              [c for c in CALLS if c[1] == "read"] == [("nexia", "read", "cloud:nexia")],
              str(CALLS))
        TYPES[1]["actions"][0]["physical_access"] = True
        CALLS.clear()
        err = None
        try:
            act.act("Test Trane", "set_mode", {"mode": "cool"})
        except refusals.Refused as e:
            err = e
        check("  ...and on an action marked physical_access, not-carried REFUSES by name",
              err is not None and err.reason == "not-carried" and writes() == [], repr(err))
        TYPES[1]["actions"][0].pop("physical_access")

    # ── THE LEDGER: behind the act, landing once, `by`, and the lost ──────────────────────────
    stub = StoreStub()
    w = fresh_writer(stub)
    with world("production", ALL, "api"):
        r = act.act("Test Lamp", "on", by="presence-drill")
        ref = r.get("ledger_ref")
        check("with the store down, the act is accepted and verified",
              r.get("accepted") is True and r.get("verified") is True, str(r)[:160])
        check("  ...and answered with a ledger_ref the door minted", bool(ref) and len(ref) == 32,
              str(ref))
        check("  ...every outcome key is on the answer",
              all(k in r for k in ("accepted", "reason", "verified", "verify_error",
                                   "ledger_ref", "state")), sorted(r))
        w.flush_once()
        check("  ...the row did not land, and the writer says ledger-behind 1",
              stub.rows == {} and w.health()["ledger-behind"] == 1, str(w.health()))
        stub.up = True
        w.flush_once()
        w.flush_once()
        check("when the stub answers, the row lands ONCE", list(stub.rows) == [ref]
              and w.behind() == 0, f"{list(stub.rows)} behind={w.behind()}")
        row = stub.rows.get(ref) or {}
        check("  ...carrying the caller's `by` and the admitted identity",
              row.get("by") == "presence-drill" and row.get("identity") == "rakhwala@production",
              str({k: row.get(k) for k in ("by", "identity")}))
        check("  ...and `at`, the act's own time, minted with the reference",
              bool(row.get("at")), str(row.get("at")))
        check("  ...every column of the row is sent (a partial row blanks a re-send)",
              set(row) == set(ledger.COLUMNS), str(sorted(row)))
        check("  ...the verify read's time is what verified it",
              row.get("verified_by") == r.get("verified_at") and row.get("verified_by"),
              str(row.get("verified_by")))
        before = stub.puts
        w.flush_once()
        check("  ...and an empty queue sends nothing more", stub.puts == before)

    stub = StoreStub()
    w = fresh_writer(stub, depth=2)
    with world("production", ALL, "api"):
        out = io.StringIO()
        refs = []
        with contextlib.redirect_stderr(out):
            for _ in range(3):
                refs.append(act.act("Test Lamp", "on", by="drill")["ledger_ref"])
        check("a queue past its named depth loses its OLDEST row", w.behind() == 2
              and w.lost == 1, str(w.health()))
        check("  ...writes it WHOLE to the journal", f'"ledger_ref": "{refs[0]}"' in out.getvalue()
              and "ledger-lost" in out.getvalue(), out.getvalue()[:200])
        check("  ...and the health body counts it `ledger-lost`", w.health()["ledger-lost"] == 1)
        check("the named depth is 1,000", ledger.QUEUE_DEPTH == 1000)

    # ── wait: false ───────────────────────────────────────────────────────────────────────────
    stub = StoreStub()
    w = fresh_writer(stub)
    with world("production", ALL, "api"):
        r = act.act("Test Lamp", "on", wait=False)
        check("`wait: false` is accepted, verified null, verify_error `not-waited`",
              r.get("accepted") is True and r.get("verified") is None
              and r.get("verify_error") == "not-waited", str(r)[:160])
        stub.up = True
        w.flush_once()
        check("  ...and its row carries verified_by `not-waited`",
              (stub.rows.get(r["ledger_ref"]) or {}).get("verified_by") == "not-waited")

    # ── THE WORLD WALL ────────────────────────────────────────────────────────────────────────
    ownership.OWNING_AGENT = ownership.OWNING_AGENT or "reader"      # a home may name none
    A, AGENT = ownership.admit, ownership.OWNING_AGENT
    check("fresh read: rakhwala@production at production is admitted",
          A("fresh", "CN=rakhwala@production", "production") is None)
    check("fresh read: the owning agent @dev at production is admitted — a person reads live",
          A("fresh", f"CN={AGENT}@dev", "production") is None)
    check("fresh read: rakhwala@dev at production is refused — never a process's own",
          A("fresh", "CN=rakhwala@dev", "production") is not None)
    check("act: the owning agent @dev at production is refused — the owning agent never commands",
          A("act", f"CN={AGENT}@dev", "production") is not None)
    check("act: the owning agent @production is refused too — admitted to reads alone",
          A("act", f"CN={AGENT}@production", "production") is not None)
    check("act: rakhwala@production at production is admitted",
          A("act", "CN=rakhwala@production", "production") is None)
    check("act: monitoring@production is refused — act is rakhwala's alone",
          A("act", "CN=monitoring@production", "production") is not None)
    check("no identity presented: refused, with no world compared",
          all(A(v, "", "production") for v in ("act", "fresh", "credentials")))
    ROWS = "credentials"        # the credential rows' admission verb
    check("the credential rows: rakhwala@<own world> alone",
          A(ROWS, "CN=rakhwala@production", "production") is None
          and A(ROWS, f"CN={AGENT}@development", "production") is not None
          and A(ROWS, "CN=rakhwala@development", "production") is not None)
finally:
    for m, n, f in saved:
        setattr(m, n, f)
    calls._call, calls._wire_values = saved_act
    entry.reset()
    ownership.reset()

print("\nstatus:", "ok" if not fail else "FAILED")
sys.exit(fail)
