"""Rinnai Control-R — a tankless water heater (RXP199iN, RWM200 Wi-Fi module) through Rinnai's
cloud.

THE WIRE IS aiorinnai's (github.com/explosivo22/aiorinnai, `api.py`, `device.py`, `const.py`):

    sign-in  AWS Cognito USER_SRP_AUTH, the app's pool and public client (no secret):
             InitiateAuth, then RespondToAuthChallenge PASSWORD_VERIFIER -> IdToken, ExpiresIn
    read     POST <appsync>/graphql  getDevice(id)      -> the device, its `shadow` and its `info`
    write    PATCH <execute-api>/Prod/thing/<thing_name>/shadow  a JSON object of shadow keys
             -> the text "success"

Each request carries the id token as its bearer; the GraphQL one also carries the app's published
AppSync key. The Cognito calls are unsigned JSON-1.1 posts (aiorinnai builds its client with
`signature_version=UNSIGNED`); the SRP arithmetic is pycognito's `aws_srp.py`, written here so the
driver needs no AWS library. The id token lives an hour: the reach holds it and signs in again at
its expiry, and a 401 or 403 from either door is the kind's lost session.

THE ROUTE'S ADDRESS IS THE DEVICE'S PATH, `/device/<id>`, the id getDevice takes. The device's
answer names its `thing_name`, which the shadow write needs, so a write reads the device first.

THE SHADOW KEYS, each from aiorinnai's `device.py`:

    set_temperature       {"set_priority_status": true, "set_domestic_temperature": <F>}
    start_recirculation   {"recirculation_duration": "<minutes>", "set_recirculation_enabled": true}
    stop_recirculation    {"set_recirculation_enabled": false}
    set_vacation on/off   {"schedule_holiday": true} / {"schedule_holiday": false, "schedule_enabled": true}
    set_heater on/off     {"set_operation_enabled": true|false}

aiorinnai's range is 100..140 F and 1..60 minutes. The step of 5 F is the Control-R app's.
"""

import base64
import datetime
import hashlib
import hmac
import json
import os
import time
import typing

import refusals
import seam
import web_address
import wire

import fault_log
import homes

went_on_logger = fault_log.went_on_logger

COGNITO = "https://cognito-idp.us-east-1.amazonaws.com/"
POOL_ID = homes.app("rinnai", "pool_id")
CLIENT_ID = homes.app("rinnai", "client_id")
GRAPHQL = "https://s34ox7kri5dsvdr43bfgp6qh6i.appsync-api.us-east-1.amazonaws.com/graphql"
SHADOW = "https://698suy4zs3.execute-api.us-east-1.amazonaws.com/Prod/thing"
# The app's own key, which every Control-R app carries: the vendor's, so a home's settings supply it.
APPSYNC_KEY = homes.app("rinnai", "api_key")
GRAPHQL_HEADERS = {"x-amz-user-agent": "aws-amplify/3.4.3 react-native", "x-api-key": APPSYNC_KEY}
SHADOW_HEADERS = {"User-Agent": "okhttp/3.12.1",
                  "Content-Type": "application/x-www-form-urlencoded",
                  "Accept": "application/json, text/plain, */*"}

SETPOINT_F = (100, 140, 5)
RECIRCULATION_MINUTES = (1, 60)

GET_DEVICE = """query GetDevice($id: ID!) { getDevice(id: $id) { id thing_name device_name model
 firmware vacation shadow { set_domestic_temperature recirculation_enabled set_recirculation_enabled
 operation_enabled set_operation_enabled schedule_holiday schedule_enabled
 maximum_domestic_temperature minimum_domestic_temperature updatedAt }
 info { domestic_temperature m02_outlet_temperature m08_inlet_temperature domestic_combustion
 recirculation_capable updatedAt } } }"""

N_HEX = (
    "FFFFFFFFFFFFFFFFC90FDAA22168C234C4C6628B80DC1CD129024E088A67CC74020BBEA63B139B22514A08798E3404DD"
    "EF9519B3CD3A431B302B0A6DF25F14374FE1356D6D51C245E485B576625E7EC6F44C42E9A637ED6B0BFF5CB6F406B7ED"
    "EE386BFB5A899FA5AE9F24117C4B1FE649286651ECE45B3DC2007CB8A163BF0598DA48361C55D39A69163FA8FD24CF5F"
    "83655D23DCA3AD961C62F356208552BB9ED529077096966D670C354E4ABC9804F1746C08CA18217C32905E462E36CE3B"
    "E39E772C180E86039B2783A2EC07A28FB5C55DF06F4C52C9DE2BCBF6955817183995497CEA956AE515D2261898FA0510"
    "15728E5A8AAAC42DAD33170D04507A33A85521ABDF1CBA64ECFB850458DBEF0A8AEA71575D060C7DB3970F85A6E1E4C7"
    "ABF5AE8CDB0933D71E8C94E04A25619DCEE3D2261AD2EE6BF12FFA06D98A0864D87602733EC86A64521F2B18177B200C"
    "BBE117577A615D6C770988C0BAD946E208E24FA074E5AB3143DB5BFCE0FD108E4B82D120A93AD2CAFFFFFFFFFFFFFFFF")

G = 2

BIG_N = int(N_HEX, 16)


class WireError(Exception):
    """The cloud did not answer, refused, or answered something that is not its data."""


class CannotExpress(Exception):
    """A value the heater does not take: refused, never clamped."""


# ── the sign-in: Cognito USER_SRP_AUTH (pycognito aws_srp.py) ───────────────────────────────


def _hex_hash(hex_string: str) -> str:
    return hashlib.sha256(bytes.fromhex(hex_string)).hexdigest().rjust(64, "0")


def _pad_hex(value: int | str) -> str:
    h = value if isinstance(value, str) else f"{value:x}"
    if len(h) % 2 == 1:
        return "0" + h
    return "00" + h if h[0] in "89ABCDEFabcdef" else h


K = int(_hex_hash("00" + N_HEX + "0" + f"{G:x}"), 16)


def _hkdf(ikm: bytes, salt: bytes) -> bytes:
    prk = hmac.new(salt, ikm, hashlib.sha256).digest()
    return hmac.new(prk, b"Caldera Derived Key\x01", hashlib.sha256).digest()[:16]


def srp_a(small_a: int) -> int:
    return pow(G, small_a, BIG_N)


def password_claim(small_a: int, user_id: str, password: str, salt_hex: str, srp_b_hex: str, secret_block: str, timestamp: str,
                   pool_id: str = POOL_ID) -> str:
    """PASSWORD_VERIFIER's signature: pycognito's get_password_authentication_key and
    process_challenge, line for line."""
    big_a = srp_a(small_a)
    big_b = int(srp_b_hex, 16)
    u = int(_hex_hash(_pad_hex(big_a) + _pad_hex(big_b)), 16)
    if u == 0:
        raise WireError("Cognito's SRP_B gives u = 0: refused")
    pool = pool_id.split("_")[1]
    up_hash = hashlib.sha256(f"{pool}{user_id}:{password}".encode()).hexdigest().rjust(64, "0")
    x = int(_hex_hash(_pad_hex(salt_hex) + up_hash), 16)
    s = pow(big_b - K * pow(G, x, BIG_N), small_a + u * x, BIG_N)
    key = _hkdf(bytes.fromhex(_pad_hex(s)), bytes.fromhex(_pad_hex(f"{u:x}")))
    msg = pool.encode() + user_id.encode() + base64.standard_b64decode(secret_block) + timestamp.encode()
    return base64.standard_b64encode(hmac.new(key, msg, hashlib.sha256).digest()).decode()


def _timestamp(now: datetime.datetime | None = None) -> str:
    d = now or datetime.datetime.now(datetime.UTC)
    return d.strftime("%a %b ") + f"{d.day:d} " + d.strftime("%H:%M:%S UTC %Y")


def _cognito(w: typing.Any, target: str, body: dict[str, typing.Any]) -> dict[str, typing.Any]:
    try:
        a = w.send("sign-in", "POST", COGNITO, data=json.dumps(body).encode(),
                   headers={"Content-Type": "application/x-amz-json-1.1",
                            "X-Amz-Target": f"AWSCognitoIdentityProviderService.{target}"})
    except wire.Unanswered as e:
        raise WireError(f"Cognito did not answer {target} ({e})") from e
    try:
        got = a.json(f"Cognito {target}")
    except wire.Unanswered:
        went_on_logger.exception("rinnai: an answer that is no JSON")
        got = None
    if a.status != 200 or not isinstance(got, dict):
        kind = (got or {}).get("__type") if isinstance(got, dict) else None
        message = (got or {}).get("message") if isinstance(got, dict) else None
        if kind in ("NotAuthorizedException", "UserNotFoundException"):
            raise WireError(f"Rinnai's Cognito refused the account ({kind}): the login handed in is not "
                            f"the account's. Nothing is retried; a refused password repeated is a lockout.")
        raise WireError(f"Cognito answered {a.status} to {target}: {kind or ''} {message or ''}".strip())
    return got


def session(w: typing.Any, user: str, password: str, now: typing.Any = None) -> typing.Any:
    """Sign in on the wire the reach holds: the id token becomes its bearer, with its clock."""
    w.secrets.add(user, "{user}")
    w.secrets.add(password, "{password}")
    small_a = int.from_bytes(os.urandom(128), "big") % BIG_N
    big_a = srp_a(small_a)
    got = _cognito(w, "InitiateAuth", {
        "AuthFlow": "USER_SRP_AUTH", "ClientId": CLIENT_ID,
        "AuthParameters": {"USERNAME": user, "SRP_A": f"{big_a:x}"}})
    if got.get("ChallengeName") != "PASSWORD_VERIFIER":
        raise WireError(f"Cognito answered the SRP start with {got.get('ChallengeName')!r}, "
                        f"not PASSWORD_VERIFIER")
    p = got.get("ChallengeParameters") or {}
    # The SRP exchange's own values are the session's: the recorder serves the answer substituted
    # with every value its wire knows by then, so they are added before anything is recorded.
    w.secrets.add(f"{big_a:x}", "{srp_a}")
    for name in ("SECRET_BLOCK", "SRP_B", "SALT", "USER_ID_FOR_SRP"):
        w.secrets.add(p.get(name), "{" + name.lower() + "}")
    ts = _timestamp(now)
    claim = password_claim(small_a, p["USER_ID_FOR_SRP"], password, p["SALT"], p["SRP_B"],
                           p["SECRET_BLOCK"], ts)
    w.secrets.add(claim, "{password_claim_signature}")
    done = _cognito(w, "RespondToAuthChallenge", {
        "ChallengeName": "PASSWORD_VERIFIER", "ClientId": CLIENT_ID,
        "ChallengeResponses": {"USERNAME": p.get("USERNAME") or user, "TIMESTAMP": ts,
                               "PASSWORD_CLAIM_SECRET_BLOCK": p["SECRET_BLOCK"],
                               "PASSWORD_CLAIM_SIGNATURE": claim}})
    result = done.get("AuthenticationResult") or {}
    token = result.get("IdToken")
    if not token:
        raise WireError(f"Cognito answered the password claim with "
                        f"{done.get('ChallengeName') or 'no token'}: a challenge this driver "
                        f"does not meet (MFA or a password change) is a person's to clear")
    w.secrets.add(token, "{id_token}")
    for other in ("AccessToken", "RefreshToken"):
        w.secrets.add(result.get(other), "{" + other.lower() + "}")
    w.bearer = token
    w.expires_at = time.time() + float(result.get("ExpiresIn") or 3600)
    return w


# ── the read ─────────────────────────────────────────────────────────────────────────────────

def _lost(a: 'wire.Answer', what: str) -> None:
    if a.status in (401, 403):
        raise wire.SessionLost(f"Rinnai refused the held id token on {what} ({a.status})")


def device(w: typing.Any, address: str, cls: str = "read") -> dict[str, typing.Any]:
    """The device as getDevice answers it, by the route's `/device/<id>`."""
    device_id = _device_id(address)
    body = json.dumps({"query": GET_DEVICE, "variables": {"id": device_id}}).encode()
    try:
        a = w.send(cls, "POST", GRAPHQL, data=body,
                   headers=dict(GRAPHQL_HEADERS, **{"Content-Type": "application/json"}))
    except wire.Unanswered as e:
        raise WireError(f"Rinnai's GraphQL did not answer getDevice ({e})") from e
    _lost(a, "getDevice")
    if a.status != 200:
        raise WireError(f"Rinnai's GraphQL answered {a.status} to getDevice")
    got = a.json("getDevice")
    if not isinstance(got, dict):
        raise WireError("Rinnai's GraphQL answered getDevice with no JSON object")
    if got.get("errors"):
        raise WireError("Rinnai's GraphQL refused getDevice: "
                        + "; ".join(str(e.get("message")) for e in got["errors"]))
    d = (got.get("data") or {}).get("getDevice")
    if not isinstance(d, dict) or not d.get("thing_name"):
        raise WireError(f"Rinnai's cloud has no device {device_id}")
    return d


def _device_id(address: str) -> str:
    parts = str(address or "").strip("/").split("/")
    if len(parts) != 2 or parts[0] != "device" or not parts[1]:
        raise WireError(f"{address!r} is not a Rinnai route address (/device/<id>)")
    return parts[1]


def _bool(v: bool | str | None) -> bool | None:
    """The shadow answers booleans, and some firmware answers the strings "true"/"false"."""
    if isinstance(v, bool) or v is None:
        return v
    s = str(v).strip().lower()
    return True if s == "true" else False if s == "false" else None


def _int(v: typing.Any) -> int | None:
    try:
        return int(float(v))
    except (TypeError, ValueError):   # no number there, so none is given
        return None


def state_of(d: dict[str, typing.Any]) -> dict[str, typing.Any]:
    """The device's state in the fields the register's `water-heater` type declares."""
    # THE SETPOINT IS THE HEATER'S OWN REPORT, `info.domestic_temperature`: the shadow's
    # `set_domestic_temperature` is what was last asked, and reads null on a heater set only at its
    # panel (measured).
    shadow, info = d.get("shadow") or {}, d.get("info") or {}
    return {
        "setpoint_f": _int(info.get("domestic_temperature")),
        "outlet_temp_f": _int(info.get("m02_outlet_temperature")),
        "recirculating": _bool(shadow.get("recirculation_enabled")),
        "operating": _bool(shadow.get("operation_enabled")),
        "vacation": _bool(shadow.get("schedule_holiday")),
    }


def read(w: typing.Any, address: str) -> dict[str, typing.Any]:
    return state_of(device(w, address))


# ── the writes ───────────────────────────────────────────────────────────────────────────────

def _patch(w: typing.Any, address: str, settings: dict[str, typing.Any], action: str) -> dict[str, typing.Any]:
    import ownership
    ownership.assert_may_write(f"rinnai: {action} at {address}")
    thing = device(w, address, "write")["thing_name"]
    try:
        a = w.send("write", "PATCH", SHADOW + web_address.path("/{thing}/shadow", thing=thing), data=json.dumps(settings).encode(),
                   headers=SHADOW_HEADERS)
    except wire.Unanswered as e:
        raise WireError(f"Rinnai's shadow did not answer {action} ({e})") from e
    _lost(a, action)
    text = a.text().strip()
    if a.status != 200:
        raise WireError(f"Rinnai's shadow answered {a.status} to {action}: {w.secrets(text)[:200]!r}")
    return {"sent": settings, "answer": "success" if text.strip('"') == "success" else w.secrets(text)[:200]}


def _whole(value: bool | float, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != int(value):
        raise CannotExpress(f"{name} must be a whole number, got {value!r}")
    return int(value)


def set_temperature(w: typing.Any, address: str, fahrenheit: bool | float) -> dict[str, typing.Any]:
    lo, hi, step = SETPOINT_F
    f = _whole(fahrenheit, "fahrenheit")
    if not lo <= f <= hi or (f - lo) % step:
        raise CannotExpress(f"the setpoint is {lo}..{hi} F in steps of {step}; {f} is refused")
    return _patch(w, address, {"set_priority_status": True, "set_domestic_temperature": f},
                  f"set_temperature {f}")


def start_recirculation(w: typing.Any, address: str, minutes: int) -> dict[str, typing.Any]:
    lo, hi = RECIRCULATION_MINUTES
    m = _whole(minutes, "minutes")
    if not lo <= m <= hi:
        raise CannotExpress(f"recirculation runs {lo}..{hi} minutes; {m} is refused")
    return _patch(w, address, {"recirculation_duration": str(m), "set_recirculation_enabled": True},
                  f"start_recirculation {m}")


def stop_recirculation(w: typing.Any, address: str) -> dict[str, typing.Any]:
    return _patch(w, address, {"set_recirculation_enabled": False}, "stop_recirculation")


def _flag(on: bool | str, name: str) -> bool:
    if not isinstance(on, bool):
        raise CannotExpress(f"{name} must be true or false, got {on!r}")
    return on


def set_vacation(w: typing.Any, address: str, on: bool) -> dict[str, typing.Any]:
    on = _flag(on, "on")
    settings = ({"schedule_holiday": True} if on
                else {"schedule_holiday": False, "schedule_enabled": True})
    return _patch(w, address, settings, f"set_vacation {on}")


def set_heater(w: typing.Any, address: str, on: bool | str) -> dict[str, typing.Any]:
    on = _flag(on, "on")
    return _patch(w, address, {"set_operation_enabled": on}, f"set_heater {on}")


def arm(verb: str, address: str, values: dict[str, typing.Any], **_: object) -> tuple[int, dict[str, typing.Any]]:
    """The Rinnai water heater through Control-R (api/rinnai.py, after aiorinnai). HELD
: the reach's session is the wire carrying the Cognito id token; a process that
    holds no reach signs in per call."""
    with seam.named({CannotExpress: "out-of-range", WireError: "unreachable"}):
        w = values.get("session") or session(seam.wire_for("https-rinnai"), values["user"],
                                                    values["password"])
        if verb == "read":
            return 200, read(w, address)
        if verb == "set_temperature":
            return 200, set_temperature(w, address, values["fahrenheit"])
        if verb == "start_recirculation":
            return 200, start_recirculation(w, address, values["minutes"])
        if verb == "stop_recirculation":
            return 200, stop_recirculation(w, address)
        if verb == "set_vacation":
            return 200, set_vacation(w, address, values["on"])
        if verb == "set_heater":
            return 200, set_heater(w, address, values["on"])
        raise refusals.Refused("driver-cannot", f"the rinnai driver has no wire call for {verb!r}")


def sign_in(values: dict[str, typing.Any]) -> typing.Any:
    return session(seam.wire_for("https-rinnai"), values["user"], values["password"])
