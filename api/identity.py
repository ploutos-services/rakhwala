"""What a device IS — the owner's identity read, and the identity job's row.

TWO HALVES, AND ONLY ONE TOUCHES A DEVICE.

  The OWNER's half: `PROBES`. Three drivers serve their identity on the same wire as their
  state — the Bluesound nodes name their model in the document that reports what is playing,
  the Wall Connector serves its part number and serial as open JSON, the ScreenLogic adapter
  answers a version query — so the owner reads it once and holds it, and `state()` serves it
  as a `meta` field (readings.state_of). The owner is the only process that opens a gateway.

  The JOB's half: `row()`. `identity` reads `state()` at the front's door for every MAC
  device, and writes its own table's row — mac, model, serial, identity_note, as_of the time
  the front served the read, source `front` — through the row door. It probes nothing. A cell
  the front did not serve is carried from the row it read, so a device that stops answering
  keeps the identity it last gave.

AND WHERE NOTHING ANSWERS, THE RECORD IS THE DELIVERABLE. `identity_note` says what was
tried and why it did not answer. There are no unknowns in this estate — there are only
things an agent has not found, and that is a sentence with an owner and a fix rather than a
blank cell.
"""

import typing

import register

# WHAT A PROBE OF A DRIVER CAN SAY lives in the driver row, beside that driver's other wire
# facts, and not in this file. It is a property of the vendor's protocol rather than of the
# program that calls it, and the register must be able to explain a missing model without
# importing the prober -- which it could not do if the sentences lived here.


def no_probe(driver: str) -> typing.Any:
    for d in register.drivers():
        if d["driver"] == driver:
            return d.get("identity_note")
    return None


NO_ROUTE = ("no route: nothing in this estate speaks to this device, so its model and "
            "serial can only come from the box itself, its packaging or its invoice.")


# THE OWNER'S HALF lives on each driver's `identity` verb, on its kind's wire
# : bluos.identity, tesla.identity and the pool adapter's version on its held
# connection. These are the drivers that have one.
PROBES = ("bluos", "pentair", "tesla")


def row(device: dict[str, typing.Any], served: dict[str, typing.Any] | None, held: dict[str, typing.Any],
        served_at: str) -> dict[str, typing.Any] | None:
    """The identity job's row for one MAC device, or None for a device with no MAC.

    `served` is the front's `state()` answer for the device (None when the front refused it),
    `held` the row the table holds for its MAC ({} when none), `served_at` the time the front
    served this read. A cell the front did not serve is carried from `held`; the note says
    what is missing and why, from the driver's own account when a route exists.
    """
    mac = (device.get("ids") or {}).get("mac")
    if not mac:
        return None
    meta = ((served or {}).get("meta") or {})
    out = {"mac": mac,
           "model": (meta.get("model") or {}).get("value") or held.get("model"),
           "serial": (meta.get("serial") or {}).get("value") or held.get("serial"),
           "as_of": served_at, "source": "front"}
    gap = _missing(out)
    if not gap:
        out["identity_note"] = None
        return out
    routes = device.get("routes") or []
    if not routes:
        why = NO_ROUTE
    else:
        driver = ((served or {}).get("route") or {}).get("driver") or routes[0].get("driver")
        why = ((served or {}).get("meta_error") or no_probe(driver)
               or f"no identity call is built on the {driver!r} driver.")
        if served is None:
            why = f"the front did not serve this device's state, so nothing was asked — {why}"
    out["identity_note"] = f"missing {gap} — {why}"
    return out


def _missing(out: dict[str, typing.Any]) -> str:
    """Which half is still absent — so a note says what it is a note ABOUT.

    Written after the first live run: the Enphase gateway and the Rinnai heater carry a
    serial the estate recorded from the unit itself, and stamping "no route, so its model
    and serial can only come from the box" on top of a serial that is right there reads as
    the estate not knowing something it does know.
    """
    absent = [f for f in ("model", "serial") if not out.get(f)]
    return " and ".join(absent)
