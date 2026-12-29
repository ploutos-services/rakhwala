"""The Tesla Wall Connector's LOCAL API — no cloud, no account, no token.

The odd one out among this estate's cloud devices: a Wall Connector Gen 3 serves plain JSON
on port 80 to anything on its LAN, with no authentication at all. That is Tesla's design and
not a misconfiguration, and it is why this driver has no `auth_ref` — there is nothing to
hold. The register's route carries `auth: none` and means it.

READ ONLY, AND HERE IT IS NOT A JUDGEMENT — IT IS THE HARDWARE. The local API exposes
`/api/1/vitals`, `/api/1/lifetime` and `/api/1/version` and NOTHING that writes. Charging is
commanded through the car, not the charger; the Wall Connector is a meter and a relay that
the vehicle negotiates with. So unlike the oven, where a write exists and was declined, here
a write verb would be a fiction.

WHY THE FIELDS THAT ARE HERE ARE HERE. `vitals` returns forty values and most are
engineering telemetry — per-phase currents, thermopile microvolts, relay coil voltages. The
type declares the handful a person would ask about and the driver drops the rest rather than
passing a wall of numbers through the register: a register that returns everything is a
register nobody reads.

TWO FIELDS THAT LOOK LIKE ONE AND ARE NOT:

  * `vehicle_connected` — a car is plugged in.
  * `contactor_closed`  — current is actually flowing.

A car can be connected for days without charging: connected, contactor open, session days old.
Reporting either alone as "charging" would be wrong half the time.
"""

import typing

import refusals
import seam
import web_address
import wire

import fault_log

if typing.TYPE_CHECKING:
    import wire_http

went_on_logger = fault_log.went_on_logger


# What `evse_state` means. Tesla publishes no table; these are the values this estate has
# observed, and an unseen one is reported as its number rather than guessed at.
EVSE_STATE = {
    1: "booting", 2: "ready", 3: "negotiating", 4: "connected, not charging",
    6: "charging", 7: "reduced current", 8: "fault", 11: "charging complete",
}


class WireError(Exception):
    """The charger did not answer, or answered something that is not JSON."""


class CannotExpress(Exception):
    """A verb this hardware has no endpoint for."""


def _get(w: 'wire_http.HttpWire', address: str, path: str) -> dict[str, typing.Any]:
    url = web_address.url("http", address, path)
    try:
        a = w.send("read", "GET", url)
    except wire.Unanswered as e:
        raise WireError(
            f"{url} did not answer: {e}. The Wall Connector serves its local API on port 80 "
            f"with no authentication; an unreachable one is a network or a lease problem, "
            f"never a credential problem — there is no credential.") from e
    if a.status != 200:
        raise WireError(f"{path} refused with {a.status}")
    try:
        return a.json() or {}
    except wire.Unanswered as e:
        raise WireError(f"{url} answered something that is not JSON") from e


def read(w: 'wire_http.HttpWire', address: str) -> dict[str, typing.Any]:
    """The charger's state, in the fields the register's type declares."""
    v = _get(w, address, "/api/1/vitals")
    life = _get(w, address, "/api/1/lifetime")
    state = v.get("evse_state")
    return {
        # The two that must not be collapsed. See the module docstring.
        "vehicle_connected": v.get("vehicle_connected"),
        "charging": v.get("contactor_closed"),
        "state": EVSE_STATE.get(state, f"unknown ({state})") if state is not None else None,
        "vehicle_current_a": v.get("vehicle_current_a"),
        "grid_v": v.get("grid_v"),
        "grid_hz": v.get("grid_hz"),
        "session_energy_wh": v.get("session_energy_wh"),
        "session_s": v.get("session_s"),
        "handle_temp_c": v.get("handle_temp_c"),
        # An empty list is the healthy state and is reported as an empty list rather than as
        # null: "no alerts" and "we did not look" are different answers.
        "alerts": v.get("current_alerts"),
        "uptime_s": v.get("uptime_s"),
        "lifetime_energy_wh": life.get("energy_wh"),
        "lifetime_charge_starts": life.get("charge_starts"),
        **_identity_held(w, address),
    }


def _identity_held(w: 'wire_http.HttpWire', address: str) -> dict[str, typing.Any]:
    """THE DRIVER CARRIES `model` AND `serial` FOR AN EV CHARGER, so its read serves them. Neither
    is on /vitals; /version has both, and neither changes while the wire is held, so /version is
    read once per held wire and per address. A /version that does not answer is not held and
    leaves both null for this read; the next read asks again."""
    held = w.__dict__.setdefault("_tesla_identity", {})
    if address not in held:
        try:
            v = identity(w, address)
        except (WireError, wire.Unanswered):
            went_on_logger.exception("tesla: identity")
            return {"model": None, "serial": None}
        held[address] = {"model": v.get("model"), "serial": v.get("serial")}
    return held[address]


def identity(w: 'wire_http.HttpWire', address: str) -> dict[str, str | None]:
    """Part number and serial, from /api/1/version on the same wire."""
    v = _get(w, address, "/api/1/version")
    return {"model": v.get("part_number"), "serial": v.get("serial_number"),
            "firmware": v.get("firmware_version"),
            "source": f"GET http://{address}/api/1/version"}


def arm(verb: str, address: str, values: dict[str, str], **_: object) -> tuple[int, dict[str, typing.Any]]:
    """The Wall Connector's local API. READ ONLY because the hardware has no write.

    No credentials are fetched here and none exist: the unit serves JSON on port 80 to
    anything on its LAN. That is Tesla's design, and a driver that pretended to hold a
    secret for it would be inventing one.
    """
    w = seam._held_or_new("http-tesla", values)
    with seam.named({CannotExpress: "out-of-range", WireError: "unreachable"}):
        if verb == "read":
            return 200, read(w, address)
        if verb == "identity":
            return 200, identity(w, address)
        raise refusals.Refused(
            "driver-cannot",
            f"the tesla driver has no wire call for {verb!r}, and it is the HARDWARE that "
            f"has none: the Wall Connector's local API exposes vitals, lifetime and version "
            f"and nothing that writes. Charging is commanded through the CAR — the charger "
            f"is a meter and a relay the vehicle negotiates with.")
