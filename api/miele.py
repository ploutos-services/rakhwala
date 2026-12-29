"""The Miele 3rd-party cloud wire: api.mcs3.miele.com.

WHY THIS EXISTS: a built-in coffee machine (CVA 7840) has no local path worth using —
commissioning the appliance's own `/Security/Commissioning` API breaks the owner's phone app and
buys nothing. So its driver is Miele's own cloud, reached directly.

THE OAUTH CLIENT is one created at developer.miele.com; its client id, secret and refresh token
are held in the secret store.

THE ONE THING THAT MAKES THIS DRIVER DIFFERENT FROM EVERY OTHER CLOUD HERE: **Miele rotates
the refresh token.** Every refresh returns a NEW refresh token and retires the one that was
sent, so a refresh token is not a credential that sits still — it is a baton. Two consequences
that are designed for rather than discovered:

  * The token cache is the OWNER of the current value, not the environment. `MIELE_TOKEN_CACHE`
    names a file; the environment seeds it once and never again. An env var could not hold
    this because the value changes without a human.
  * The new token is written BEFORE the old one is discarded, and a failed write is a hard
    error rather than a warning. If the rotation is lost there is no machine path back: the
    only recovery is the owner re-authorising in a browser.

HATEOAS, like nexia and for the same reason: `GET /v1/devices/<id>/actions` reports what the
appliance will accept RIGHT NOW, and it changes with the appliance's own state — `powerOn` is
true only while it is off, `powerOff` only while it is on. This module reads that list and
refuses a verb the appliance is not currently offering rather than sending it and reading the
vendor's 500 as an outage.

A WRITE THE WIRE CANNOT JUDGE IS ACCEPTED AND THE DOOR'S VERIFY DECIDES. The
appliance answers a write with an empty body, and Miele answers 5xx for commands it has in fact
forwarded (measured: a `powerOn` answered 500 and the machine turned on). So a write
returns its status and body — a 4xx or a 5xx included — and the driver keeps no sleep and no
re-read of its own: the door's verify is the read-back. 401 and 403 are the lost session.

ITS WIRE IS `wire_https_miele.py`: this module imports no network client.
"""

import typing

import refusals
import seam
import token_cache
import web_address
import wire

if typing.TYPE_CHECKING:
    import wire_http


BASE = "https://api.mcs3.miele.com"

# Miele's own numbering, from the state the appliance reports. Named here because a bare
# 1/2 in a state field is the kind of value that gets read as a boolean by the next person.
LIGHT_ENABLE = 1
LIGHT_DISABLE = 2

# The appliance reports status as a raw integer with a localised string beside it. The
# localisation follows the ACCOUNT's language, so the string is presentation and the raw
# number is the fact — this map is what the register's type declares against.
STATUS = {1: "off", 2: "on", 3: "programmed", 4: "waiting to start", 5: "running",
          6: "paused", 7: "end", 8: "failure", 9: "abort", 10: "idle",
          11: "rinse hold", 12: "service", 13: "superfreezing", 14: "supercooling",
          15: "superheating", 144: "default", 145: "locked", 146: "supercooling superfreezing"}


class WireError(Exception):
    """The cloud did not answer, or refused."""


class CannotExpress(Exception):
    """Something the appliance is not offering right now. NOT a transport fault — `arm`
    maps the two onto different refusals, and a caller told 'unreachable' will look at the
    network for a fault that is in their own request."""


class TokenLost(Exception):
    """The rotation could not be persisted. Deliberately its own class and deliberately
    loud: this is the one failure in this driver that no retry fixes and no machine can
    repair, because the refresh token Miele just retired is gone and the new one was not
    written down. Recovery is the owner re-authorising in a browser."""


# ------------------------------------------------------------------ the rotating token


def _cache_read(path: str) -> dict:
    return token_cache.read(path, "Miele", WireError)


def _cache_write(path: str, value: dict[str, typing.Any]) -> None:
    """Write the rotation, or raise TokenLost. Never a warning."""
    try:
        token_cache.write(path, value)
    except OSError as e:
        raise TokenLost(
            f"Miele returned a NEW refresh token and it could not be written to {path}: {e}. "
            f"The token that was just sent is now retired by Miele, so this is not "
            f"recoverable by retrying — its owner must re-authorise at developer.miele.com."
        ) from e


class RefreshRefused(WireError):
    """Miele answered the refresh with an HTTP error — the token itself was refused."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def _refresh(w: 'wire_http.HttpWire', client_id: str, client_secret: str, refresh_token: str) -> dict[str, typing.Any]:
    w.secrets.add(client_secret, "{client_secret}")
    w.secrets.add(refresh_token, "{refresh_token}")
    a = w.send("sign-in", "POST", BASE + "/thirdparty/token",
               form={"client_id": client_id, "client_secret": client_secret,
                     "refresh_token": refresh_token, "grant_type": "refresh_token"})
    if a.status >= 500:
        # A REFRESH LEFT UNANSWERED ROTATED NOTHING: kept, and sent on the next cycle.
        raise wire.Unanswered(f"the Miele token endpoint answered {a.status}")
    if a.status >= 400:
        raise RefreshRefused(
            a.status,
            f"Miele refused the refresh with {a.status}: {w.secrets(a.text())[:200]!r}. A 400 "
            f"here means the refresh token is dead — rotated by another holder, or a cache lost "
            f"— and only a re-authorisation in a browser mints a new one (keep it as the seed).")
    got = a.json("the Miele token endpoint")
    w.secrets.add(got.get("access_token"), "{access_token}")
    w.secrets.add(got.get("refresh_token"), "{refresh_token}")
    return got


def access_token(w: 'wire_http.HttpWire', client_id: str, client_secret: str, seed_refresh: str, cache_path: str,
                 cause: str | None = None) -> str:
    """A usable access token, under the bound every token kind keeps: the cache's
    while it holds one; past it after a lost session (the cached one is the one refused); a
    vendor-refused refresh red for an hour. The rotation is persisted before it is returned, its
    bypass mark and the wait's start in the same write.

    `seed_refresh` is tried only when it differs from the refresh token refused, and inside the
    one refresh — a re-authorisation arrives as a new seed, which the cache would otherwise shadow
    for ever; a timeout or an unreachable endpoint never spends it. After the first run
    the cache is the owner, because the value changes without a human."""
    state = _cache_read(cache_path)
    if not (state.get("refresh_token") or seed_refresh or state.get("access_token")):
        raise WireError(
            f"no Miele refresh token: the cache at {cache_path} holds none and "
            f"MIELE_REFRESH_TOKEN is not set to seed it.")
    token, _ = wire.bounded_token(
        w, state, cause, lambda rt: _refresh(w, client_id, client_secret, rt), seed_refresh,
        lambda st: _cache_write(cache_path, st), "Miele", RefreshRefused, 0,
        hint=" — only a re-authorisation in a browser mints a new refresh token (keep it as "
             "the seed)")
    return token


# ------------------------------------------------------------------------- the appliance


def _get(w: 'wire_http.HttpWire', token: str, path: str, cls: str = "read") -> typing.Any:
    w.secrets.add(token, "{access_token}")
    try:
        a = w.send(cls, "GET", BASE + path, bearer=token, headers={"Accept": "application/json"})
    except wire.Unanswered as e:
        raise WireError(f"{path} did not answer: {e}") from e
    if a.status in (401, 403):
        raise wire.SessionLost(f"Miele refused the bearer on {path} ({a.status}) — the session "
                               f"is lost; the next cycle signs in with a refreshed token")
    if a.status >= 400:
        raise WireError(f"{path} refused with {a.status}: {w.secrets(a.text())[:200]!r}")
    return a.json(path) if a.body else {}


def devices(w: 'wire_http.HttpWire', token: str) -> dict[str, typing.Any]:
    """Every appliance on the account, keyed by the vendor's device id."""
    return _get(w, token, "/v1/devices")


def actions_of(w: 'wire_http.HttpWire', token: str, device_id: str) -> dict[str, typing.Any]:
    """What this appliance says it will accept RIGHT NOW. Read, never assumed — the write's own
    first exchange, at the read class's timeout."""
    return _get(w, token, web_address.path("/v1/devices/{id}/actions", id=device_id))


def state_of(device: dict[str, typing.Any]) -> dict[str, typing.Any]:
    """The fields the register's type declares, named. Nothing here is computed.

    `power` is derived from the status because the appliance has no separate power field:
    status 1 is off and everything else is some flavour of on. That derivation is stated
    rather than hidden, since it is the field a caller will write against.
    """
    s = device.get("state") or {}
    raw: typing.Any = (s.get("status") or {}).get("value_raw")
    light = s.get("light")
    return {
        "on": (raw is not None and raw != 1),
        "status": STATUS.get(raw, f"unknown ({raw})"),
        "status_raw": raw,
        "light": (None if light in (None, 0) else light == LIGHT_ENABLE),
        "program": ((s.get("ProgramID") or {}).get("value_localized")) or None,
        # Carried because a coffee machine that has stopped for a reason says so here and
        # nowhere else; a caller reading only `on` would see a machine that looks awake.
        "signals": {"door": s.get("signalDoor"), "info": s.get("signalInfo"),
                    "failure": s.get("signalFailure")},
    }


def programs_of(w: 'wire_http.HttpWire', token: str, device_id: str) -> dict[int, str | None]:
    """The programmes this appliance lists RIGHT NOW, as {programId: name}. Read, never assumed —
    a start's own first exchange, at the read class's timeout, as `actions_of` is for power."""
    got = _get(w, token, web_address.path("/v1/devices/{id}/programs", id=device_id))
    out = {}
    for p in got if isinstance(got, list) else []:
        if isinstance(p, dict) and isinstance(p.get("programId"), int):
            out[p["programId"]] = p.get("program")
    return out


def _put_action(w: 'wire_http.HttpWire', token: str, device_id: str, body: dict[str, typing.Any], leaf: str = "actions") -> tuple[int, str]:
    """Send one action and return (status, body text). The appliance answers a write with an
    EMPTY BODY, and Miele answers 5xx for a command it has forwarded, so neither is raised here:
    the miele acceptance arm accepts a 5xx and refuses a 4xx by its body, and the door's verify
    decides. 401 and 403 are the lost session."""
    path = web_address.path("/v1/devices/{id}/{leaf}", id=device_id, leaf=leaf)
    try:
        a = w.send("write", "PUT", BASE + path, json=body, bearer=token,
                   headers={"Accept": "application/json"})
    except wire.Unanswered as e:
        raise WireError(f"the action did not reach Miele: {e}") from e
    if a.status in (401, 403):
        raise wire.SessionLost(f"Miele refused the bearer on the action ({a.status})")
    return a.status, w.secrets(a.text())[:400]


def set_power(w: 'wire_http.HttpWire', token: str, device_id: str, on: bool) -> tuple[int, str]:
    """Power the appliance on or off, if it is currently offering that.

    The offered list is read first and a verb it does not carry is refused HERE rather than
    sent. Miele reports `powerOn: true` only while the appliance is off and `powerOff: true`
    only while it is on, so sending the wrong one is not a no-op — it is a 500 that reads
    like the cloud being down.
    """
    # THE WRITE GATE, AT THE WIRE. Ownership, asked of the reach the door
    # named for this call (ownership.py): the owner writes only a reach it owns, and any other
    # process writes nothing — the logic acts at its door.
    # It is HERE, in the function that moves the thing, and not only at the door that calls it:
    # a gate a caller must remember is a gate with as many holes as there are callers, and this
    # application has two — /v1/act and the worker's own subcommands. Reads are untouched.
    import ownership
    ownership.assert_may_write(f"miele: set_power on={on} device={device_id}")
    key = "powerOn" if on else "powerOff"
    offered = actions_of(w, token, device_id)
    if not offered.get(key):
        raise CannotExpress(
            f"the appliance is not offering {key} right now — it offers "
            + ", ".join(sorted(k for k, v in offered.items() if v is True)
                        or ["nothing"])
            + ". Miele reports powerOn only while it is off and powerOff only while it is "
              "on, so this usually means it is already in the state you asked for.")
    return _put_action(w, token, device_id, {key: True})


def set_light(w: 'wire_http.HttpWire', token: str, device_id: str, on: bool) -> typing.Any:
    """Enable or disable the appliance light, if it is currently offering that.

    The offered list carries only the transition the light is NOT already in — [2] while
    it is enabled, [1] while it is disabled, and [] while the machine is powered down. So
    an unoffered value means one of two different things, and this says which by reading
    rather than guessing: an earlier version of this message asserted "the machine is off,
    turn it on first" and was wrong the first time it fired, on a machine that was on with
    the light already enabled.
    """
    # THE WRITE GATE, AT THE WIRE. Ownership, asked of the reach the door
    # named for this call (ownership.py): the owner writes only a reach it owns, and any other
    # process writes nothing — the logic acts at its door.
    # It is HERE, in the function that moves the thing, and not only at the door that calls it:
    # a gate a caller must remember is a gate with as many holes as there are callers, and this
    # application has two — /v1/act and the worker's own subcommands. Reads are untouched.
    import ownership
    ownership.assert_may_write(f"miele: set_light on={on} device={device_id}")
    want = LIGHT_ENABLE if on else LIGHT_DISABLE
    offered = actions_of(w, token, device_id)
    allowed = offered.get("light") or []
    if want not in allowed:
        if not allowed:
            raise CannotExpress(
                "the appliance is not offering the light at all right now, which is what "
                "it reports while it is powered down — turn it on first.")
        raise CannotExpress(
            f"the appliance is not offering light={want}; it offers {allowed}. It lists "
            f"only the transition it is not already in, so the light is already "
            f"{'enabled' if on else 'disabled'}.")
    return _put_action(w, token, device_id, {"light": want})


def start_program(w: 'wire_http.HttpWire', token: str, device_id: str, program: int) -> tuple[int, str]:
    """Start one programme: PUT /v1/devices/<id>/programs {"programId": n}. It brews at once.

    THE RANGE IS THE APPLIANCE'S OWN LIST. The programmes are read first and an id the appliance
    does not list is refused HERE, naming the ones it lists, rather than sent. An appliance that
    lists none is powered down or not under remote control, and says so the same way."""
    # THE WRITE GATE, AT THE WIRE: the owner writes only a reach it owns,
    # and any other process writes nothing. Reads are untouched.
    import ownership
    ownership.assert_may_write(f"miele: start_program program={program} device={device_id}")
    if isinstance(program, bool) or not isinstance(program, int):
        raise CannotExpress(f"a programme is the appliance's programId, a whole number; got "
                            f"{program!r}")
    listed = programs_of(w, token, device_id)
    if program not in listed:
        raise CannotExpress(
            f"the appliance does not list programme {program} right now; it lists "
            + (", ".join(f"{k} ({v})" for k, v in sorted(listed.items())) or "none")
            + ". It lists none while it is powered down or not under remote control.")
    return _put_action(w, token, device_id, {"programId": program}, leaf="programs")


def _miele_token(w: 'wire_http.HttpWire', values: dict[str, typing.Any], cause: str | None = None) -> str:
    client_id, client_secret, seed, cache = values["miele"]
    return access_token(w, client_id, client_secret, seed, cache, cause)


def arm(verb: str, address: str | None, values: dict[str, typing.Any], **_: object) -> tuple[int, dict[str, typing.Any]]:
    """Miele's third-party cloud — see api/miele.py. HELD: the session is the wire with its
    bearer. A write answers its status and body, 4xx and 5xx included: the miele
    acceptance arm reads them, and the door's verify decides."""
    device_id = str(values.get("gateway_id"))
    try:
        held = values.get("session")
        w = held if held is not None else seam.wire_for("https-miele")
        token = held.bearer if held is not None else _miele_token(w, values)
        if verb == "list":
            # THE ACCOUNT LISTING: one request, serving every appliance on the reach.
            return 200, {"readings": {k: state_of(v)
                                      for k, v in (devices(w, token) or {}).items()}}
        if verb == "read":
            known = devices(w, token)
            found = known.get(device_id)
            if found is None:
                raise refusals.Refused(
                    "no-such-device",
                    f"the Miele account has no appliance with id {device_id!r}. It knows "
                    + (", ".join(sorted(known)) or "none") + ". The id is the fabrication "
                    "number and it does not change, so this means the appliance was removed "
                    "from the account rather than renumbered.")
            return 200, state_of(found)
        if verb == "set_on":
            status, body = set_power(w, token, device_id, bool(values["on"]))
            return status, {"body": body}
        if verb == "set_light":
            status, body = set_light(w, token, device_id, bool(values["light"]))
            return status, {"body": body}
        if verb == "start_program":
            status, body = start_program(w, token, device_id, values["program"])
            return status, {"body": body}
        raise refusals.Refused("driver-cannot",
                               f"the miele driver has no wire call for {verb!r}")
    except TokenLost as e:
        # Its own refusal reason on purpose. Every other failure here is something a retry
        # or a human can fix; this one has destroyed the only machine-usable credential,
        # and reporting it as `unreachable` would send somebody to look at the network.
        raise refusals.Refused("credential-lost", str(e)) from e
    except CannotExpress as e:
        raise refusals.Refused("out-of-range", str(e)) from e
    except WireError as e:
        raise refusals.Refused("unreachable", str(e)) from e
    except wire.WireFailure as e:
        raise seam._refuse(e) from e


# THE TOKEN KINDS' SIGN-IN AFTER A LOST SESSION REFRESHES PAST THE CACHE: the owner's drop
# carries its cause to the reach, which hands it here as `cause`; a first sign-in serves the cache.
def sign_in(values: dict[str, typing.Any]) -> 'wire_http.HttpWire':
    w = seam.wire_for("https-miele")
    return seam._bearer_session(w, _miele_token(w, values, values.get("cause")), values["miele"][3],
                           _cache_read, _cache_write)
