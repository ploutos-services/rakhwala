"""SmartThings — Samsung's cloud, which is how the phone app reaches these devices.

WHY A CLOUD DRIVER FOR A DEVICE ON THE LAN. A Tizen set serves an unauthenticated READ
on port 8001 (api/samsung.py) and shuts everything else: /api/v2/applications 401, /ms/1.0/ 401,
the UPnP renderer on 9197 a SOAP fault carrying 401. Control is the websocket on 8002 behind a
pairing token, and THAT SET WILL NOT ISSUE ONE — measured on every documented path and both ports,
with Access Notification on Always and then First Time Only and the Device List cleared:
`{"event":"ms.channel.timeOut"}` in 0.1 seconds every time. A real prompt holds the socket open
for about thirty seconds, so no prompt is raised.

The vendor's phone app does not use the local websocket at all — it goes to Samsung's cloud and the
cloud pushes to the set. So the cloud is not a workaround for a closed local door; it is the door
the vendor actually uses.

    api/samsung.py       LOCAL, unauthenticated, read only, and only while the set is awake —
                         a Tizen set drops its NIC in standby
    this file            CLOUD, authenticated, reads a set that is in standby, and carries the
                         command channel the local door refuses

THE TOKEN is an OAuth refresh token (below). A SmartThings Personal Access Token is short-lived by
Samsung's design: it expires in 24 HOURS, so nothing is built on one. A 401 from here means the
token died, not that the device went away, and the refusal says so rather than reporting the device
unreachable.

ADDRESSING. SmartThings does not address by MAC or by IP: every device is a `deviceId` uuid, and
the register carries it as `gateway_id` on the route — the same shape Ring's numeric device id
already uses. The MAC is only how the register row was matched to it.

WHAT IS PROVEN, and nothing else is claimed. Reading the TV: 27 capabilities including switch,
audioVolume, audioMute, picture mode, input sources and playback. Commanding: `setVolume` was
accepted on a device (status COMPLETED) and REFUSED on the television with
`ConflictError: invalid device state`, because that set's own volume is disabled while its audio
is routed out over HDMI — its audioVolume timestamp was a year stale. So a command here can be
accepted by the cloud and still not reach the hardware, and the two outcomes are reported
differently on purpose.
"""

import json
import os

import web_address
import wire

BASE = "https://api.smartthings.com/v1"
OAUTH = "https://api.smartthings.com/oauth/token"


class WireError(Exception):
    """The cloud did not answer, or answered something that is not its JSON."""


class NotAuthorised(Exception):
    """The token was refused. Says nothing about the device."""


class Refused(Exception):
    """The cloud took the request and the DEVICE would not do it."""


class TokenLost(Exception):
    """A rotation was issued and could not be persisted. The next refresh will fail."""


# ─────────────────────────────────────────────────────────── the credential, and its rotation
#
# TWO CREDENTIALS EXIST FOR THIS API AND ONLY ONE OF THEM SURVIVES THE NIGHT.
#
#   Personal Access Token   one string, and it expires 24 HOURS after it is minted. It is not a
#                           credential anything can be built on.
#   OAuth refresh token     from one browser approval, and it renews itself for ever. This is
#                           what the driver runs on.
#
# THE REFRESH TOKEN ROTATES. Every refresh returns a NEW one and invalidates the old, which is
# the same trap Ring's driver already carries a warning about: whatever refreshes MUST write the
# new value back, or the credential decays at the next call and looks like an outage. The cache
# current value; the secret store's item is the seed and the disaster copy.
#
# A FAILURE TO PERSIST IS RAISED, NEVER SWALLOWED. The old token keeps working for a short grace
# window, so a broken cache path costs nothing today and everything on some later morning — the
# exact shape of slow decay that goes unnoticed.


def _cache_read(path):
    try:
        with open(path) as fh:
            return json.load(fh)
    except FileNotFoundError:
        return {}
    except (ValueError, OSError) as e:
        raise WireError(f"the SmartThings token cache at {path} is unreadable: {e}") from e


def _cache_write(path, value):
    tmp = f"{path}.new"
    try:
        d = os.path.dirname(path)
        if d:
            os.makedirs(d, exist_ok=True)
        # 0600 AT CREATION, not after the rename: between replace and chmod
        # the live token sat at the umask's mercy — and the manifest promises the cache is
        # written 0600 through a rename. os.open carries the mode into creation itself.
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as fh:
            json.dump(value, fh)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except OSError as e:
        raise TokenLost(
            f"SmartThings returned a NEW refresh token and it could not be written to {path}: "
            f"{e}. The old one still works for a short grace window, so nothing breaks today — "
            f"which is exactly how this credential decays unnoticed. Fix the path before the "
            f"window closes.") from e


def access_token(w, seed_refresh, cache_path, client_id, client_secret, cause=None):
    """A usable access token, under the bound every token kind keeps, persisting the
    rotation whenever one is issued.

    `seed_refresh` is the value from the secret store. The cache is tried first and the seed is the
    fallback inside the one refresh, only when it differs from the token refused: a rejected cache
    token falls through to the seed once, so re-placing the seed in the secret store heals the
    ground on its next read. The owner's mirror sends a rotation to storage
    behind the reach's loop and restores an absent cache at start — nothing
    here calls storage."""
    state = _cache_read(cache_path)
    if not state.get("refresh_token") and not seed_refresh:
        raise NotAuthorised(
            f"no SmartThings refresh token: the cache at {cache_path} holds none and no seed "
            f"was handed in.")
    token, _ = wire.bounded_token(
        w, state, cause, lambda rt: _refresh(w, rt, client_id, client_secret), seed_refresh,
        lambda st: _cache_write(cache_path, st), "SmartThings", NotAuthorised, 86400,
        hint=". The app's authorisation was revoked, or the seed is stale — re-mint it with one "
             "browser approval. NOT a device fault.")
    return token


def _refresh(w, refresh_token, client_id, client_secret):
    """One refresh POST. Raises NotAuthorised on an HTTP refusal, WireError on a wire fault. The
    wire builds the `Basic` header from the raw pair."""
    w.secrets.add(refresh_token, "{refresh_token}")
    w.secrets.add(client_secret, "{client_secret}")
    a = w.send("sign-in", "POST", OAUTH, basic=(client_id, client_secret),
               form={"grant_type": "refresh_token", "refresh_token": refresh_token,
                     "client_id": client_id})
    if a.status >= 500:
        # A REFRESH LEFT UNANSWERED ROTATED NOTHING: kept, and sent on the next cycle.
        raise wire.Unanswered(f"the SmartThings refresh answered {a.status}")
    if a.status >= 400:
        raise NotAuthorised(f"the SmartThings refresh was refused with {a.status}")
    got = a.json("the SmartThings refresh")
    w.secrets.add(got.get("access_token"), "{access_token}")
    w.secrets.add(got.get("refresh_token"), "{refresh_token}")
    return got


def _call(w, path, token, method="GET", body=None):
    w.secrets.add(token, "{access_token}")
    try:
        a = w.send("read" if method == "GET" else "write", method, BASE + path, bearer=token,
                   json=body)
    except wire.Unanswered as e:
        raise WireError(f"{path}: {e}") from e
    raw = w.secrets(a.text())
    if a.status in (401, 403):
        raise wire.SessionLost(
            f"SmartThings refused the token ({a.status}) — the session is lost and the next "
            f"cycle signs in with a refreshed token. NOT a device fault.")
    if a.status == 409:
        # The cloud understood and the device declined. This is the interesting case and it
        # must never read as "unreachable": the TV refuses setVolume while its audio is
        # routed out over HDMI, which is a true statement about the hardware's state.
        raise Refused(f"the device declined: {raw[:200]}")
    if a.status >= 400:
        raise WireError(f"{path}: HTTP {a.status} {raw[:160]}")
    return a.json(path)


def devices(w, token):
    """Every device this token can see, as (deviceId, label, type)."""
    d = _call(w, "/devices", token)
    return [(x.get("deviceId"), x.get("label") or x.get("name"), x.get("deviceTypeName") or "")
            for x in (d.get("items") or [])]


def read(w, device_id, token):
    """One device's state, flattened to the fields the register's type declares.

    The cloud returns a capability map with a value AND a timestamp per attribute. The timestamps
    matter here and are not thrown away: SmartThings keeps reporting the last value it ever saw,
    so a stale attribute is indistinguishable from a current one WITHOUT them. The TV's volume
    read 0 with a timestamp from the previous year.
    """
    d = _call(w, web_address.path("/devices/{id}/status", id=device_id), token)
    main = (d.get("components") or {}).get("main") or {}

    def val(cap, attr):
        return ((main.get(cap) or {}).get(attr) or {}).get("value")

    def at(cap, attr):
        return ((main.get(cap) or {}).get(attr) or {}).get("timestamp")

    inputs = val("samsungvd.mediaInputSource", "supportedInputSourcesMap") or []
    return {
        "on": val("switch", "switch") == "on",
        "volume": val("audioVolume", "volume"),
        "volume_as_of": at("audioVolume", "volume"),
        "muted": val("audioMute", "mute") == "muted",
        "input": val("samsungvd.mediaInputSource", "inputSource"),
        "inputs": [i.get("name") for i in inputs if isinstance(i, dict)],
        "picture_mode": val("custom.picturemode", "pictureMode"),
        "sound_mode": val("custom.soundmode", "soundMode"),
        "playback": val("mediaPlayback", "playbackStatus"),
        "channel_name": val("tvChannel", "tvChannelName"),
        "firmware": val("ocf", "mnfv"),
        "category": val("samsungvd.deviceCategory", "category"),
    }


# command() IS DELETED, DELIBERATELY. It was a fully built actuating POST
# (/devices/{id}/commands) with zero callers, sitting outside every gate site — dead
# capability whose first future caller would have bypassed the environment gate, and whose
# new URL no marker-based scan could see. The repo's own rule cuts both ways: a verb this
# register claims is a verb somebody proved, and a built-but-unclaimed write is the mirror
# image. When a SmartThings write is wanted, it returns as a `calls` row on the driver,
# dispatched by act._call behind the gate — and what its drill already taught is kept on
# that driver row's errors: the commands endpoint answers COMPLETED when the CLOUD accepts
# the order (measured: setVolume 20 COMPLETED against a switched-off device, nothing moved),
# and 409 ConflictError means the DEVICE declined.
