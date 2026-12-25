#!/usr/bin/env python3
"""The health body's `composition` field, which a deploy's gate reads.

The composition has no hold of its own: its verdict is derived from its inputs — the three store
holds and, per routed gateway reach, the loop's members reading.

    warming   an input with nothing held and no failure yet
    held      every store input held; a gateway whose members reading failed, aged or passed
              its first cycle's timeout is named in `composition_lost` and holds nothing back
              `status` DEGRADED naming it
    failed    a store hold whose attempt ended with nothing held — named, and `status`
              DEGRADED beside it

and the gate's window floor, re-termed from the loops' first-cycle bound and the store holds'
chains.

    python3 tests-composition-field.py
"""
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "api"))

import actuator  # noqa: E402

FAILED = []


def check(what, got, want=True):
    ok = got == want
    print(("ok   " if ok else "FAIL ") + what + ("" if ok else f"   got {got!r}, want {want!r}"))
    if not ok:
        FAILED.append(what)


HELD = {"held": True, "last_error": None}
WARM = {"held": False, "last_error": None}
DEAD = {"held": False, "last_error": "PowerView gateway did not answer"}
AGED = {"held": True, "aged": True, "last_error": "Hue bridge did not answer"}
TIMED_OUT = {"held": False, "last_error": None, "failed": True}
GW = "lan:cottage:powerview"
ALL = actuator.STORE_INPUTS + (GW,)


def state(**over):
    s = {n: dict(HELD) for n in ALL}
    s.update(over)
    return s


f = actuator.composition_field
check("every input held: held", f(state()), {"composition": "held"})
check("an input still on its first attempt: warming, naming it",
      f(state(**{"estate-store": WARM})),
      {"composition": "warming", "composition_warming": ["estate-store"]})
# A GATEWAY HOLDS NOTHING BACK: its loss is named in `composition_lost` and the
# composition is held, its family served from the store's last publish.
got = f(state(**{GW: DEAD}))
check("a gateway whose attempt failed with nothing held: held, the gateway and its sentence "
      "named in composition_lost",
      (got["composition"], [x["gateway"] for x in got.get("composition_lost") or []],
       "PowerView" in (got.get("composition_lost") or [{}])[0].get("detail", ""),
       "composition_failed" in got),
      ("held", [GW], True, False))
check("a gateway's members reading aged past its max_age_seconds: held, named",
      (f(state(**{GW: AGED}))["composition"],
       [x["gateway"] for x in f(state(**{GW: AGED})).get("composition_lost") or []]),
      ("held", [GW]))
check("a gateway whose first cycle passed its timeout: held, named, never warming",
      (f(state(**{GW: TIMED_OUT}))["composition"],
       [x["gateway"] for x in f(state(**{GW: TIMED_OUT})).get("composition_lost") or []]),
      ("held", [GW]))
check("a dark gateway beside a failed store hold: failed on the store",
      (f(state(**{GW: DEAD, "register-store": DEAD}))["composition"],
       f(state(**{GW: DEAD, "register-store": DEAD}))["composition_failed"]),
      ("failed", "register-store"))
check("rows in date whose last refresh failed are still held",
      f(state(**{"register-store": dict(HELD, last_error="blip")}))["composition"], "held")
check("a failure outranks a warm-up",
      f(state(**{"estate-store": WARM, "register-store": DEAD}))["composition"], "failed")
check("a store hold whose first attempt failed is failed, never warming",
      f(state(**{"estate-store": DEAD}))["composition"], "failed")

print("\nstatus beside the field")
_real_state, _real_build = actuator._composition_state, actuator.catalog.build
try:
    actuator.catalog.build = lambda: {}
    actuator._composition_state = lambda: state(**{"register-store": DEAD})
    h = actuator.health()
    check("failed: DEGRADED, the register broken, the input named",
          (h["status"], h["broken"], h["composition"]), ("DEGRADED", ["register"], "failed"))
    actuator._composition_state = lambda: state(**{GW: DEAD})
    h = actuator.health()
    check("a dark gateway: DEGRADED naming the gateway, the composition held",
          (h["status"], h["broken"], h["composition"], GW in h.get("detail", "")),
          ("DEGRADED", [GW], "held", True))
    actuator._composition_state = lambda: state(**{"estate-store": WARM})
    h = actuator.health()
    check("warming: UP", (h["status"], h["composition"]), ("UP", "warming"))
    actuator._composition_state = lambda: state()
    h = actuator.health()
    check("held: UP", (h["status"], h["composition"]), ("UP", "held"))
finally:
    actuator._composition_state, actuator.catalog.build = _real_state, _real_build

print("\nthe window floor")
floor, chains = actuator.gate_window_floor()
check("a maximum over the chains, never a sum", floor, max(chains.values()))
check("the chains are the register's (with the loops' members reads), the estate's and the "
      "lease hold's", sorted(chains), ["estate", "leases", "register"])
check("every term is positive", all(v > 0 for v in chains.values()))

print(f"\n{len(FAILED)} failed" if FAILED else "\nall composition-field checks pass")
sys.exit(1 if FAILED else 0)
