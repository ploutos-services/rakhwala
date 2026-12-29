"""LG ThinQ Connect — the washer and dryer through LG's own open API.

THE WIRE IS pythinqconnect's (github.com/thinq-connect/pythinqconnect, `thinq_api.py`,
`devices/washer.py`, `devices/dryer.py`), LG's Apache-2.0 client:

    read     GET  /devices/<id>/state     -> the live values; a washer's is a list, one per location
    profile  GET  /devices/<id>/profile   -> every property, its `r`/`w` mode and its permitted values
    write    POST /devices/<id>/control   header x-conditional-control: true
             washer {"location": {"locationName": "MAIN"}, "operation": {"washerOperationMode": V}}
             dryer  {"operation": {"dryerOperationMode": V}}

Every request carries the personal access token as its bearer and the five headers LG's client
sends (`_generate_headers`): x-country, a fresh x-message-id, x-client-id, the published
x-api-key and x-service-phase. A 401 from this API has an empty body.

THE ROUTE'S ADDRESS IS THE DEVICE'S PATH, `/devices/<id>`. A WRITE READS THE PROFILE FIRST: the
operation key, the location and the permitted values are the machine's own, so a verb is sent
only when the profile offers it (measured: both machines tested offer START, STOP, POWER_OFF,
POWER_ON; neither offers PAUSE; the washer's delay is `relativeHourToStart` 1..19, the dryer has
no writable timer).

A COMMAND NEEDS REMOTE START ON. LG refuses a control while the machine's `remoteControlEnabled`
is false (2301), which a person sets at the machine; the type's `requires` refuses first, by name.
"""

import base64
import typing
import uuid

import refusals
import seam
import web_address
import wire

import fault_log
import homes

went_on_logger = fault_log.went_on_logger

BASE = "https://api-aic.lgthinq.com"
# The key of LG's own client: the vendor's, so a home's settings supply it.
API_KEY = homes.app("thinq", "api_key")
COUNTRY = "US"
CLIENT_ID = "rakhwala-thinq"
PHASE = "OP"

OPERATIONS = {"start": "START", "stop": "STOP"}

# pythinqconnect's ThinQAPIErrorCodes, the ones a command meets.
ERRORS = {
    "1103": "the personal access token is invalid",
    "1218": "the personal access token is invalid",
    "1222": "the machine is not connected to LG's cloud",
    "2205": "the machine's state does not allow it",
    "2207": "the command is not valid for this machine",
    "2208": "the machine did not carry out the command",
    "2209": "the machine answered late",
    "2301": "remote start is off at the machine",
    "2302": "the machine's current state does not take this command",
    "2303": "the machine is in an error state",
    "2304": "the machine is powered off",
    "2305": "the machine's mode does not take this command",
}


class WireError(Exception):
    """LG's cloud did not answer, refused, or answered something that is not its envelope."""


class SessionLost(WireError):
    """LG refused the personal access token: a person mints a new one."""


class CannotExpress(Exception):
    """A value the machine's own profile does not offer: refused, never sent."""


def _headers(token: str) -> dict[str, str]:
    return {"Authorization": "Bearer " + token, "x-country": COUNTRY,
            "x-message-id": base64.urlsafe_b64encode(uuid.uuid4().bytes)[:-2].decode(),
            "x-client-id": CLIENT_ID, "x-api-key": API_KEY, "x-service-phase": PHASE}


def _device_id(address: str) -> str:
    parts = str(address or "").strip("/").split("/")
    if len(parts) != 2 or parts[0] != "devices" or not parts[1]:
        raise WireError(f"{address!r} is not a ThinQ route address (/devices/<id>)")
    return parts[1]


def _call(w: typing.Any, cls: str, method: str, path: str, token: str, json: dict[str, dict[str, str]] | None = None,
          headers: dict[str, str] | None = None) -> typing.Any:
    """One exchange: the envelope's `response`, or WireError naming LG's own error code."""
    try:
        a = w.send(cls, method, BASE + path, headers=dict(_headers(token), **(headers or {})),
                   json=json)
    except wire.Unanswered as e:
        raise WireError(f"LG's cloud did not answer {method} {path} ({e})") from e
    try:
        got = a.json(path)
    except wire.Unanswered:
        went_on_logger.exception("thinq: an answer that is no JSON")
        got = None
    if a.status == 401:
        raise SessionLost("LG's cloud refused the personal access token (401, no body): a person "
                        "mints a new one at LG's developer console")
    error = (got or {}).get("error") if isinstance(got, dict) else None
    if a.status != 200 or error:
        code = str((error or {}).get("code") or "")
        why = ERRORS.get(code) or (error or {}).get("message") or "no error body"
        raise WireError(f"LG's cloud answered {a.status} to {method} {path}: {code} {why}".strip())
    if not isinstance(got, dict) or "response" not in got:
        raise WireError(f"LG's cloud answered {method} {path} with no envelope")
    return got["response"]


def _main(state: typing.Any) -> dict[str, dict[str, typing.Any]]:
    """A washer answers one object per location; the MAIN tub is the machine."""
    if isinstance(state, list):
        return next((s for s in state if (s.get("location") or {}).get("locationName") == "MAIN"),
                    state[0] if state else {})
    return state or {}


def _minutes(timer: dict[str, int], hour: str, minute: str) -> int | None:
    h, m = timer.get(hour), timer.get(minute)
    if h is None and m is None:
        return None
    return int(h or 0) * 60 + int(m or 0)


def state_of(state: typing.Any) -> dict[str, typing.Any]:
    """The machine's state in the fields the register's `laundry` type declares."""
    s = _main(state)
    timer = s.get("timer") or {}
    return {
        "run_state": (s.get("runState") or {}).get("currentState"),
        "remote_control": (s.get("remoteControlEnable") or {}).get("remoteControlEnabled"),
        "remaining_minutes": _minutes(timer, "remainHour", "remainMinute"),
        "total_minutes": _minutes(timer, "totalHour", "totalMinute"),
    }


def read(w: typing.Any, address: str, token: str) -> dict[str, typing.Any]:
    return state_of(_call(w, "read", "GET", web_address.path("/devices/{id}/state", id=_device_id(address)), token))


def _operation(profile: dict[str, typing.Any]) -> tuple[str | None, str, list[str]]:
    """(location or None, the writable operation key, the values it offers) from the profile."""
    props = profile.get("property")
    entries = props if isinstance(props, list) else [props or {}]
    entry = next((p for p in entries if (p.get("location") or {}).get("locationName") == "MAIN"),
                 entries[0] if entries else {})
    for key, spec in (entry.get("operation") or {}).items():
        if "w" in (spec.get("mode") or []):
            location = (entry.get("location") or {}).get("locationName")
            return location, key, list((spec.get("value") or {}).get("w") or [])
    raise CannotExpress("the machine's profile offers no writable operation")


def operate(w: typing.Any, address: str, token: str, verb: str) -> dict[str, dict[str, dict[str, typing.Any]]]:
    """Send one operation the profile offers (start, stop)."""
    import ownership
    value = OPERATIONS.get(verb)
    if value is None:
        raise CannotExpress(f"the ThinQ driver has no operation for {verb!r}")
    ownership.assert_may_write(f"thinq: {verb} at {address}")
    device_id = _device_id(address)
    profile = _call(w, "write", "GET", web_address.path("/devices/{id}/profile", id=device_id), token)
    location, key, offered = _operation(profile)
    if value not in offered:
        raise CannotExpress(f"the machine's profile offers {key} " + ", ".join(offered)
                            + f", not {value}")
    body = {"operation": {key: value}}
    if location:
        body = {"location": {"locationName": location}, **body}
    _call(w, "write", "POST", web_address.path("/devices/{id}/control", id=device_id), token, json=body,
          headers={"x-conditional-control": "true"})
    return {"sent": body}


def arm(verb: str, address: str, values: dict[str, typing.Any], **_: object) -> tuple[int, dict[str, typing.Any]]:
    """The LG washer and dryer through ThinQ Connect (api/thinq.py, after pythinqconnect). The
    personal access token is the bearer and does not rotate; a write reads the machine's profile
    and sends only an operation it offers."""
    token = values["token"]   # a name, no value — pragma: allowlist secret
    w = seam._held_or_new("https-thinq", values)
    w.secrets.add(token, "{thinq_token}")
    with seam.named({CannotExpress: "out-of-range",
                     SessionLost: "session-lost",
                     WireError: "unreachable"}):
        if verb == "read":
            return 200, read(w, address, token)
        if verb in OPERATIONS:
            return 200, operate(w, address, token, verb)
        raise refusals.Refused("driver-cannot", f"the thinq driver has no wire call for {verb!r}")
