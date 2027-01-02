#!/usr/bin/env python3
"""A command that may have reached a device leaves one row, whatever came back; one this program refused leaves none.

The real act path, with the one call to a driver replaced by what a device does: takes it, says no, is silent,
breaks. The garage and the speaker refuse through their own drivers, after the door has called them.

    python3 tests-unanswered-acts.py
"""
import asyncio
import contextlib
import io
import json
import os
import pathlib
import sys
import types

REPO = pathlib.Path(__file__).resolve().parent
sys.path[:0] = [str(REPO / "api"), str(REPO / "tests-fixtures")]
os.environ.update(RAKHWALA_ENVIRONMENT="production", RAKHWALA_REACH_DIRECTORY="{}",
                  RAKHWALA_OWNS_REACHES='["lan:cottage:hue", "cloud:alarm.com", "lan:cottage:bluos"]')

import act
import acts
import adc
import bluos
import calls
import compose
import entry
import exchanges
import ledger
import lookup
import ownership
import readings
import refusals
import register
import wire_adc
from verdicts import FAILED, check


def device(name, kind, driver, reach):
    return {"name": name, "type": kind, "key": f"{driver}:{name}", "ids": {"gateway_id": name}, "controllable": True,
            "routes": [{"kind": "direct", "driver": driver, "address": "192.0.2.1", "auth_env": None, "reach": reach,
                        "preferred": True}]}


def verb(name, params=(), verify=None):
    return {"verb": name, "effect": name, "reversible": True, "params": list(params), "verify": verify,
            "duration_seconds": 0}


DEVICES = [device("Test Lamp", "lamp", "hue", "lan:cottage:hue"), device("Door A", "garage-door", "adc", "cloud:alarm.com"),
           device("Test Speaker", "speaker", "bluos", "lan:cottage:bluos")]
compose.devices = lambda: DEVICES
register.device_types = lambda: [
    {"type": "lamp", "state": [], "actions": [verb("on", verify={"field": "on", "expect": True})]},
    {"type": "garage-door", "state": [], "actions": [verb("open")]},
    {"type": "speaker", "state": [], "actions": [
        verb("set_volume", [{"name": "volume", "datatype": "float", "required": True}])]}]
register.drivers = lambda: [
    {"driver": "hue", "wire": "http", "calls": [{"verb": "set_on"}]},
    {"driver": "adc", "wire": "adc", "calls": [{"verb": "open"}]},
    {"driver": "bluos", "wire": "http-bluos", "calls": [{"verb": "set_volume"}]}]
lookup.find_device = lambda name: next(d for d in DEVICES if d["name"] == name)
calls._wire_values = lambda _driver, dev, _route: {"gateway_id": dev["ids"]["gateway_id"]}
ownership.assert_may_write = lambda *_a, **_k: None
ownership.reset()
entry.pin("api")


def commanded(name, what, does, params=None, run=None):
    """(the rows, the caller's answer or what it was refused with, the journal, the journal as the driver saw it)."""
    rows, journal, seen = [], io.StringIO(), []
    ledger.WRITER = types.SimpleNamespace(enqueue=rows.append)

    def driver(_driver, _verb, _address, values, reach=None):
        seen.append(journal.getvalue())
        return does(values)
    calls._call = driver
    with contextlib.redirect_stderr(journal):
        try:
            got = (run or act.act)(name, what, params, by="drill")
        except (refusals.Refused, refusals.NotConfigured, KeyError, ValueError) as e:   # the caller's answer is graded
            got = e
    return rows, got, journal.getvalue(), seen


def says(e):
    def does(_values):
        raise e
    return does


def took(_values):
    return 200, [{"success": {}}]


def outcome(rows):
    return rows[0]["outcome"] if len(rows) == 1 else {}


print("what came back")
readings._state = lambda *_a, **_k: {"on": True}
rows, got, said, seen = commanded("Test Lamp", "on", took)
check("a command that was taken leaves one row, accepted true, and its caller has the reference",
      outcome(rows).get("accepted") is True and got["ledger_ref"] == rows[0]["ledger_ref"], f"{rows} {got}")
check("  ...and the row has the read-back", outcome(rows).get("verified") is True, str(rows))
check("the journal line comes before the driver is called, with the row's reference",
      len(seen) == 1 and "act sent" in seen[0] and bool(rows) and rows[0]["ledger_ref"] in seen[0], str(seen))
check("  ...and the device, the verb and who asked", all(w in seen[0] for w in ("'Test Lamp'", " on on ", "drill", "rakhwala@production")), seen[0])

for reason in ("unreachable", "session-lost", "locked-out", "token-refused"):
    rows, got, _said, _seen = commanded("Test Lamp", "on", says(refusals.Refused(reason, "no word from 192.0.2.1")))
    check(f"no answer, {reason}: one row, accepted null, the reason its name",
          "accepted" in outcome(rows) and outcome(rows)["accepted"] is None and outcome(rows)["reason"] == reason, str(rows))
    check("  ...and the caller is refused as before", isinstance(got, refusals.Refused) and got.reason == reason, repr(got))
    check("  ...and the row has every column, and the time of the command",
          len(rows) == 1 and set(rows[0]) == set(ledger.COLUMNS) and bool(rows[0]["at"]), str(rows))

rows, got, _said, _seen = commanded("Test Lamp", "on", says(refusals.Refused("device-declined", "the set said no")))
check("the device says no by a refusal: one row, accepted false, its answer with it",
      outcome(rows).get("accepted") is False and outcome(rows)["reason_means"] == "the set said no", str(rows))
rows, got, _said, _seen = commanded("Test Lamp", "on", lambda _v: (200, [{"error": {"type": 201, "description": "is off"}}]))
check("the device says no in its answer: one row, accepted false",
      outcome(rows).get("accepted") is False and "is off" in outcome(rows)["reason"], str(rows))
check("  ...and the caller's answer names no reference, as before", got["accepted"] is False and got["ledger_ref"] is None, str(got))

rows, got, said, _seen = commanded("Test Lamp", "on", says(KeyError("a-word-of-the-vendor")))
check("an unforeseen failure: one row, accepted null, the failure's type",
      "accepted" in outcome(rows) and outcome(rows)["accepted"] is None and outcome(rows)["reason"] == "KeyError", str(rows))
check("  ...and none of its text, in the row or the line", "a-word-of" not in json.dumps(rows) + said, str(rows))


def broken(*_a, **_k):
    raise ValueError("no such shape")


readings._state = broken
rows, got, _said, _seen = commanded("Test Lamp", "on", took)
check("a read-back that breaks after an accepted command: one row, accepted true, saying so",
      outcome(rows).get("accepted") is True and "ValueError" in str(outcome(rows)["verify_error"]), str(rows))

print("\nwhat this program refused")


def panel(alarm):
    """The garage's own driver and wire, over a controller whose update says `alarm`."""
    sent = []

    class Door:
        name = id_ = "Door A"
        state = types.SimpleNamespace(name="CLOSED")

        async def async_open(self):
            sent.append("open")

    class Controller:
        part = types.SimpleNamespace(name="House", state=types.SimpleNamespace(name=alarm))
        devices = types.SimpleNamespace(partitions={"p": part}, garage_doors={"Door A": Door()}, sensors={})

        async def async_update(self):
            return None

    owner = object.__new__(wire_adc.Owner)
    owner.controller, owner.lock = Controller(), asyncio.Lock()
    held = types.SimpleNamespace(owner=owner, run=lambda coro, timeout=None: asyncio.run(coro), call=lambda fn, *a: fn(*a))
    return sent, lambda values: adc.arm("open", None, {**values, "user": "u", "password": "p", "cookie": "c",  # pragma: allowlist secret
                                                       "type": "garage-door", "session": held})


sent, garage = panel("ARMED_AWAY")
rows, got, _said, seen = commanded("Door A", "open", garage)
check("the garage while the alarm is on: its driver refuses, and no row",
      rows == [] and sent == [] and len(seen) == 1 and getattr(got, "reason", "") == "precondition-unmet", f"{rows} {got!r}")
sent, garage = panel("DISARMED")
rows, got, _said, _seen = commanded("Door A", "open", garage)
check("  ...and with the alarm off it opens, and one row", sent == ["open"] and outcome(rows).get("accepted") is True, f"{rows} {got!r}")
rows, got, _said, seen = commanded("Test Speaker", "set_volume", lambda values: bluos.arm("set_volume", "192.0.2.1", {**values, "session": object()}),
                                   {"volume": 7})
check("a value the driver finds out of range: no row", rows == [] and len(seen) == 1 and getattr(got, "reason", "") == "out-of-range",
      f"{rows} {got!r}")
rows, got, _said, _seen = commanded("Test Lamp", "on", says(refusals.NotConfigured("HUE_KEY is not set")))
check("a key that is not set: no row", rows == [] and isinstance(got, refusals.NotConfigured), f"{rows} {got!r}")


def late(name, what, _params, by):
    """The door's own order with the lock taken after the deadline."""
    reach = types.SimpleNamespace(exchange=lambda run: run())
    with ledger.Command("rakhwala@production", by) as command:
        plan = act.prepare(name, what, command=command)
        try:
            return exchanges._on_reach(reach, act.write, plan, [], None, deadline=acts.Deadline(-1))
        except exchanges.DeadlinePassed:
            return acts._dropped(plan)


rows, got, said, seen = commanded("Test Lamp", "on", took, run=late)
check("a passed deadline: the driver is not called, no row and no line", rows == [] and seen == [] and said == ""
      and isinstance(got, dict) and got.get("reason") == "deadline", f"{rows} {got!r} {said}")

print("\nthe marks")
check("every refusal name has a mark", set(refusals.NAMES.values()) == {refusals.SENT, refusals.NEVER}, str(refusals.NAMES))
check("the names that may follow a command that was sent",
      {n for n, mark in refusals.NAMES.items() if mark == refusals.SENT}
      == {"unreachable", "session-lost", "locked-out", "token-refused", "device-declined"})
sys.exit(1 if FAILED else 0)
