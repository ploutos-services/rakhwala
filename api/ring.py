"""Ring — doorbells, chimes, and a garage opener that can appear in the account.

TWO THINGS THIS DRIVER EXISTS TO RECORD, both the kind of thing that gets rediscovered
expensively:

1. **Cloudflare blocks plain urllib.** The identical request that returns 200 from
   python-requests with `User-Agent: android:com.ringapp` answers `403 error code: 1010`
   from `urllib.request`. That is a CLIENT FINGERPRINT block and not a dead credential —
   it is easily read as an expired token. A 403 from oauth.ring.com means "we do not like
   your client", never "your token is gone".

2. **The refresh token ROTATES.** Every refresh returns a new one. The old one kept working
   for at least two further uses, so there is a grace window rather than an immediate kill —
   which is precisely why it decays quietly: nothing breaks on the day you stop persisting
   it. Whatever refreshes MUST write the new value back. The cache owns the current value;
   the secret store holds the seed. Same shape as Miele, and Miele has no grace window at all.

THE WRITES: a chime's volume and its test sound, and a doorbell's motion detection, each
on the endpoint python-ring-doorbell 0.11.2 uses. Ring's location modes are not built: the
library carries no endpoint for them, so none could be confirmed.

A GARAGE DOOR OPENER CAN APPEAR IN A RING ACCOUNT, kind `third_party_gdo`. It is not routed
and this driver does not command it.
"""


import collections.abc
import typing

import refusals
import seam
import token_cache
import web_address
import wire

if typing.TYPE_CHECKING:
    import wire_http


BASE = "https://api.ring.com/clients_api"
OAUTH = "https://oauth.ring.com/oauth/token"

DEVICES_API = "https://api.ring.com/devices/v1"

# The chime volume the register offers. The library allows 0..11; the register offers 0..10.
CHIME_VOLUME = (0, 10)

TEST_SOUND_KINDS = ("ding", "motion")


class WireError(Exception):
    """Ring did not answer, or refused."""


class CannotExpress(Exception):
    """Something this driver does not do."""


class TokenLost(Exception):
    """The rotation could not be persisted — the same class of failure as Miele's, and it
    is softer here only because Ring grants a grace window. It is still a decay."""


def _cache_read(path: str) -> dict:
    return token_cache.read(path, "Ring", WireError)


def _cache_write(path: str, value: dict[str, typing.Any]) -> None:
    try:
        token_cache.write(path, value)
    except OSError as e:
        raise TokenLost(
            f"Ring returned a NEW refresh token and it could not be written to {path}: {e}. "
            f"The old one still works for a short grace window, so nothing breaks today — "
            f"which is exactly how this credential decays unnoticed. Fix the path before "
            f"the window closes.") from e


class RefreshRefused(WireError):
    """Ring refused the refresh token itself — not its 403, which is a client block."""


def _refresh(w: 'wire_http.HttpWire', refresh_token: str) -> dict[str, typing.Any]:
    w.secrets.add(refresh_token, "{refresh_token}")
    r = w.send("sign-in", "POST", OAUTH,
               json={"client_id": w.kind.CLIENT_ID, "grant_type": "refresh_token",
                     "refresh_token": refresh_token},
               headers={"hardware_id": "rakhwala-estate", "2fa-support": "true",
                        "User-Agent": w.kind.USER_AGENT})
    if r.status == 403:
        # A CLIENT BLOCK, NOT A DEAD TOKEN: unanswered, sent again on the next cycle.
        raise wire.Unanswered(
            "Ring answered 403. If the body says 'error code: 1010' this is CLOUDFLARE "
            "refusing the client, NOT an expired token — the same request from a recognised "
            "User-Agent succeeds. Do not conclude the credential is dead from this.")
    if r.status >= 500:
        raise wire.Unanswered(f"the Ring refresh answered {r.status}")
    if r.status != 200:
        raise RefreshRefused(f"the Ring refresh was refused with {r.status}: "
                             f"{w.secrets(r.text())[:150]}")
    return r.json("the Ring refresh")


def access_token(w: 'wire_http.HttpWire', seed_refresh: str, cache_path: str, cause: str | None = None) -> str:
    """A usable access token, under the bound every token kind keeps, persisting the
    rotation whenever one is issued. The cache file is read first; the owner's mirror sends a
    rotation to storage behind the reach's loop and restores an absent cache at start — nothing here calls storage.

    The client id and the user agent are the kind's constants (`wire_https_ring.py`): Cloudflare
    refuses a request without a client it recognises."""
    state = _cache_read(cache_path)
    if not (state.get("refresh_token") or seed_refresh or state.get("access_token")):
        raise WireError(
            f"no Ring refresh token: the cache at {cache_path} holds none and "
            f"RING_REFRESH_TOKEN is not set to seed it.")
    token, _ = wire.bounded_token(
        w, state, cause, lambda rt: _refresh(w, rt), seed_refresh,
        lambda st: _cache_write(cache_path, st), "Ring", RefreshRefused, 3600)
    return token


def devices(w: 'wire_http.HttpWire', token: str) -> list[dict[str, typing.Any]]:
    """Every device on the account, flattened, with the kind Ring calls it — one listing on the
    reach's held bearer."""
    w.secrets.add(token, "{access_token}")
    try:
        r = w.send("read", "GET", BASE + "/ring_devices", bearer=token,
                   headers={"User-Agent": w.kind.USER_AGENT})
    except wire.Unanswered as e:
        raise WireError(f"the device list did not answer: {e}") from e
    if r.status == 401:
        raise wire.SessionLost("Ring refused the bearer (401) — the session is lost; the next "
                               "cycle signs in with a refreshed token")
    if r.status == 403:
        # Ring's 403 is a client block: unanswered, and the session is kept.
        raise wire.Unanswered("Ring answered 403 — a client block (Cloudflare), not a lost "
                              "session")
    if r.status != 200:
        raise WireError(f"the device list was refused with {r.status}: "
                        f"{w.secrets(r.text())[:150]}")
    out = []
    for group, items in (r.json("the Ring device list") or {}).items():
        if not isinstance(items, list):
            continue
        for x in items:
            out.append({"group": group, "id": x.get("id"), "name": x.get("description"),
                        "kind": x.get("kind"), "raw": x})
    return out


def read(w: 'wire_http.HttpWire', token: str, device_id: str) -> dict[str, typing.Any]:
    """One device's state, in the fields the register's type declares."""
    found = next((d for d in devices(w, token) if str(d["id"]) == str(device_id)), None)
    if found is None:
        raise CannotExpress(f"this Ring account has no device with id {device_id!r}")
    return reading_of(found)


def reading_of(found: dict[str, typing.Any]) -> dict[str, typing.Any]:
    """A device's row of the listing, in the fields the register's type declares."""
    x = found["raw"]
    health = x.get("health") or {}
    battery = x.get("battery_life")
    settings = x.get("settings") or {}
    return {
        "name": found["name"],
        "kind": found["kind"],
        # Ring reports battery as a STRING percentage on some models and null on wired ones.
        # Null here means "this device has no battery", not "we did not look".
        "battery_pct": int(battery) if str(battery).isdigit() else None,
        "wifi_rssi": health.get("latest_signal_strength"),
        "wifi_quality": health.get("latest_signal_category"),
        "firmware": x.get("firmware_version"),
        "connected": health.get("connected") if "connected" in health else None,
        "address": x.get("address"),
        # A CHIME'S VOLUME and A DOORBELL'S MOTION DETECTION, from the listing's `settings` — the
        # fields the two writes verify. Null on a device that carries no such setting.
        "volume": settings.get("volume") if found["group"] == "chimes" else None,
        "motion_detection": (settings.get("motion_detection_enabled")
                             if found["group"] == "doorbots" else None),
    }


# ── the writes ────────────────────────────────────────────────────────────────────────────────
#
# THE ENDPOINTS ARE python-ring-doorbell 0.11.2's (`chime.py`, `doorbot.py`, `const.py`): a
# chime's volume is a PUT on the chime with `chime[settings][volume]` in the QUERY and a JSON
# `null` body (Ring requires that null on a PUT); its test sound a POST to
# `play_sound` with `kind` ding or motion; motion detection a PATCH of the device's settings on
# the `/devices/v1` path. The refresh token rotates, and its
# cache is the owner's one live credential.


class OutOfRange(Exception):
    """A param this driver will not send as given: refused, never clamped."""


class DeviceCannot(Exception):
    """A device of another kind than the verb is for, or one that carries no such setting."""


def _the_device(w: 'wire_http.HttpWire', token: str, device_id: str, group: str) -> dict[str, typing.Any]:
    """The device by id from one listing, refused unless it is in `group` — a chime's verb on a
    doorbell would be a request for another family's endpoint with this id."""
    found = next((d for d in devices(w, token) if str(d["id"]) == str(device_id)), None)
    if found is None:
        raise CannotExpress(f"this Ring account has no device with id {device_id!r}")
    if found["group"] != group:
        raise DeviceCannot(f"{found['name']} is in Ring's {found['group']!r}, and this verb is "
                           f"for {group!r}")
    return found


def _answer(w: 'wire_http.HttpWire', token: str, what: str, send: collections.abc.Callable[..., typing.Any]) -> int:
    """One write exchange on the reach's bearer, `send` the verb's own `w.send` (each verb spells
    its method, so the write audit sees it): 401 is the lost session, 403 a client block, any
    other status outside 2xx the vendor's refusal."""
    w.secrets.add(token, "{access_token}")
    try:
        r = send()
    except wire.Unanswered as e:
        raise WireError(f"{what} did not answer: {e}") from e
    if r.status == 401:
        raise wire.SessionLost(f"Ring refused the bearer on {what} (401)")
    if r.status == 403:
        raise wire.Unanswered(f"Ring answered 403 on {what} — a client block (Cloudflare)")
    if not 200 <= r.status < 300:
        raise WireError(f"{what} was refused with {r.status}: {w.secrets(r.text())[:150]}")
    return r.status


def set_volume(w: 'wire_http.HttpWire', token: str, device_id: str, volume: int) -> dict[str, int]:
    """A chime's volume, CHIME_VOLUME. Refused out of range, never clamped."""
    # THE WRITE GATE, AT THE WIRE. Ownership, asked of the reach the door
    # named for this call (ownership.py): the owner writes only a reach it owns, and any other
    # process writes nothing — the logic acts at its door.
    import ownership
    ownership.assert_may_write(f"ring: set_volume volume={volume} device={device_id}")
    lo, hi = CHIME_VOLUME
    if isinstance(volume, bool) or not isinstance(volume, int) or not lo <= volume <= hi:
        raise OutOfRange(f"a chime's volume is a whole number {lo}..{hi}; got {volume!r}")
    found = _the_device(w, token, device_id, "chimes")
    _answer(w, token, "the chime volume", lambda: w.send(
        "write", "PUT", BASE + web_address.path("/chimes/{id}", id=found["id"]), bearer=token,
        query={"chime[description]": found["name"], "chime[settings][volume]": str(volume)},
        data=b"null", headers={"User-Agent": w.kind.USER_AGENT,
                               "Content-Type": "application/json"}))
    return {"volume": volume}


def test_sound(w: 'wire_http.HttpWire', token: str, device_id: str, kind: str) -> dict[str, str]:
    """The chime plays its ding or its motion sound once. Nothing reads back."""
    # THE WRITE GATE, AT THE WIRE: it makes a sound in the house.
    import ownership
    ownership.assert_may_write(f"ring: test_sound kind={kind} device={device_id}")
    if kind not in TEST_SOUND_KINDS:
        raise OutOfRange(f"a test sound is one of {', '.join(TEST_SOUND_KINDS)}; got {kind!r}")
    found = _the_device(w, token, device_id, "chimes")
    _answer(w, token, "the test sound", lambda: w.send(
        "write", "POST", BASE + web_address.path("/chimes/{id}/play_sound", id=found["id"]), bearer=token,
        query={"kind": kind}, headers={"User-Agent": w.kind.USER_AGENT}))
    return {"kind": kind}


def set_motion_detection(w: 'wire_http.HttpWire', token: str, device_id: str, enabled: bool | str) -> dict[str, bool]:
    """A doorbell's motion detection on or off. Refused on a doorbell whose listing carries no
    `motion_detection_enabled`, as the library refuses it."""
    # THE WRITE GATE, AT THE WIRE. Ownership, asked of the reach the door
    # named for this call (ownership.py): the owner writes only a reach it owns, and any other
    # process writes nothing — the logic acts at its door.
    import ownership
    ownership.assert_may_write(f"ring: set_motion_detection enabled={enabled} device={device_id}")
    if not isinstance(enabled, bool):
        raise OutOfRange(f"enabled is true or false; got {enabled!r}")
    found = _the_device(w, token, device_id, "doorbots")
    if (found["raw"].get("settings") or {}).get("motion_detection_enabled") is None:
        raise DeviceCannot(f"{found['name']} carries no motion_detection_enabled setting")
    _answer(w, token, "the motion detection setting", lambda: w.send(
        "write", "PATCH", DEVICES_API + web_address.path("/devices/{id}/settings", id=found["id"]), bearer=token,
        json={"motion_settings": {"motion_detection_enabled": enabled}},
        headers={"User-Agent": w.kind.USER_AGENT}))
    return {"motion_detection": enabled}


def arm(verb: str, address: str | None, values: dict[str, typing.Any], **_: object) -> tuple[int, dict[str, typing.Any]]:
    """Ring's cloud: the listing, and the chime and doorbell writes of
    design/rakhwala-every-command.md section 3 (api/ring.py)."""
    seed, cache = values["ring"]
    with seam.named({OutOfRange: "out-of-range",
                     DeviceCannot: "driver-cannot",
                     TokenLost: "credential-lost",
                     CannotExpress: "no-such-device",
                     WireError: "unreachable"}):
        held = values.get("session")
        w = held if held is not None else seam.wire_for("https-ring")
        if verb == "list":
            # THE ACCOUNT LISTING: one request, serving every device on the reach.
            token = held.bearer if held is not None else access_token(w, seed, cache)
            return 200, {"readings": {str(d["id"]): reading_of(d)
                                      for d in devices(w, token)}}
        if verb == "read":
            token = held.bearer if held is not None else access_token(w, seed, cache)
            return 200, read(w, token, values["gateway_id"])
        writes: dict[str, tuple[typing.Any, str]] = {"set_volume": (set_volume, "volume"),
                                                     "test_sound": (test_sound, "kind"),
                                                     "set_motion_detection": (set_motion_detection, "enabled")}
        if verb in writes:
            fn, param = writes[verb]
            token = held.bearer if held is not None else access_token(w, seed, cache)
            return 200, fn(w, token, values["gateway_id"], values[param])
        raise refusals.Refused(
            "driver-cannot",
            f"the ring driver has no wire call for {verb!r}. It reads, sets a chime's volume, "
            f"plays its test sound and turns a doorbell's motion detection on or off. Ring's "
            f"location modes are not built: no endpoint for them could be confirmed.")


def sign_in(values: dict[str, typing.Any]) -> 'wire_http.HttpWire':
    seed, cache = values["ring"]
    w = seam.wire_for("https-ring")
    return seam._bearer_session(w, access_token(w, seed, cache, values.get("cause")), cache,
                           _cache_read, _cache_write)
