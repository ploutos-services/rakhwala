#!/usr/bin/env python3
"""THE GARAGE OPENS ON WHAT THE PANEL SAYS NOW, not on what the held session last heard.

The driver and the wire's own `command`, over a controller whose update brings the panel's news:

  * held DISARMED, the update ARMED_AWAY: refused `precondition-unmet`, the door untouched;
  * the update brings no state at all: refused the same;
  * held ARMED_AWAY, the update DISARMED: opened;
  * `close` is sent while armed.

    python3 tests-garage-fresh.py
"""
import asyncio
import pathlib
import sys
import types

REPO = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(REPO / "api"))

import act  # noqa: E402
import adc  # noqa: E402
import ownership  # noqa: E402
import register  # noqa: E402
import wire_adc  # noqa: E402

ownership.assert_may_write = lambda *_a, **_k: None
FAILURES = []


def check(label, ok, detail=""):
    print(f"{'ok  ' if ok else 'FAIL'}  {label}" + (f"  — {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(label)


def state(name):
    return None if name is None else types.SimpleNamespace(name=name)


class Door:
    name = id_ = "Door A"

    def __init__(self):
        self.state, self.sent = state("CLOSED"), []

    async def async_open(self):
        self.sent.append("open")

    async def async_close(self):
        self.sent.append("close")


def ask(verb, held_state, fresh_state):
    door, part = Door(), types.SimpleNamespace(name="House", state=state(held_state))

    class Controller:
        devices = types.SimpleNamespace(partitions={"p": part}, garage_doors={door.id_: door}, sensors={})

        async def async_update(self):
            part.state = state(fresh_state)

    owner = object.__new__(wire_adc.Owner)
    owner.controller, owner.lock = Controller(), asyncio.Lock()
    held = types.SimpleNamespace(owner=owner, run=lambda coro, timeout=None: asyncio.run(coro),
                                 call=lambda fn, *a: fn(*a))
    try:
        act._adc(verb, None, {"user": "u", "password": "p", "cookie": "c",      # pragma: allowlist secret
                              "gateway_id": door.name, "type": "garage-door", "session": held})
    except register.Refused as e:
        return e.reason, door.sent
    return None, door.sent


for held_state, fresh_state, verb, want in (
        ("DISARMED", "ARMED_AWAY", "open", ("precondition-unmet", [])),
        ("DISARMED", "ARMED_STAY", "open", ("precondition-unmet", [])),
        ("DISARMED", None, "open", ("precondition-unmet", [])),
        ("ARMED_AWAY", "DISARMED", "open", (None, ["open"])),
        ("DISARMED", "DISARMED", "open", (None, ["open"])),
        ("ARMED_AWAY", "ARMED_AWAY", "close", (None, ["close"]))):
    got = ask(verb, held_state, fresh_state)
    check(f"{verb}, held {held_state}, now {fresh_state}: {want[0] or 'sent'}", got == want, repr(got))

print(f"\n{len(FAILURES)} failure(s)")
sys.exit(1 if FAILURES else 0)
