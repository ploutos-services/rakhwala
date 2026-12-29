"""Samsung Tizen sets — the TVs, read over the local HTTP door on port 8001.

Like the Tesla Wall Connector and the BluOS players this needs no credential, and for the same
reason: the vendor serves it openly to the LAN. `GET /api/v2/` returns a JSON document describing
the set and its power state, unauthenticated, from any address on the segment.

THE WRITES, AS TESTED ON ONE SET:

    on     one Wake-on-LAN packet for the set's MAC      PowerState `on` read within 5 s
    off    KEY_POWER over the websocket on 8002, with     PowerState `standby` read within 5 s
           the pairing token the set issued to `rakhwala`
    play   POST :8080/ws/apps/YouTube, body `v=<id>`,     201, and the video plays; without the
           header `Origin: https://www.youtube.com`       origin the set answers 403
    keys   one remote key over the same websocket as     nothing to read back: 8001 serves no
           off: volume, mute, channel, and any key in    volume, mute or input, so these verify
           KEYS (an input is `key` KEY_HDMI1..4)         nothing

A KEY SENT TOO SOON AFTER A WAKE IS DROPPED. The wire closes the socket straight after the key;
measured: KEY_POWER sent 60 s after a wake lands, and a key sent about 16 s after one is dropped.

The token is the set's answer to an on-screen prompt a person accepted once (`TokenAuthSupport`
below is the set saying it wants one); it is a secret and reaches this driver by its route's
`auth_env`.

THE FIELD THAT IS NOT WHAT IT LOOKS LIKE: `PowerState`. It reads `on` when the panel is lit, and
when the set is in standby the door does not answer AT ALL — no ping, no 8001, no 8002. A Tizen
set drops its network interface in standby, so "off" is not a value this driver reads, it is the
absence of an answer. That is why the register's row for such a set says its no-route reason is
"off" rather than "unreachable": it can be silent all afternoon, then answer every port within
seconds of being woken.

    a set that answers          is on, and says so
    a set that does not answer  is in standby, or unplugged, or gone. This driver cannot tell
                                those apart and does not pretend to — the caller gets the
                                unreachable refusal and the reason names all three.

WHY firmwareVersion IS OFTEN "Unknown". One set reports it as the literal string `Unknown`
while a soundbar of the same make reports a real version. It is passed through as the
set gives it: inventing `null` there would lose the distinction between "the set does not know"
and "this driver did not ask".
"""

import re
import typing

import refusals
import seam
import web_address
import wire

if typing.TYPE_CHECKING:
    import wire_http_samsung


PORT = 8001

DIAL_PORT = 8080

YOUTUBE_ORIGIN = "https://www.youtube.com"

POWER_KEY = "KEY_POWER"

CONNECTED = "ms.channel.connect"

VIDEO_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")

# The type's verbs that are one fixed key each.
VERB_KEYS = {
    "volume_up": "KEY_VOLUP",
    "volume_down": "KEY_VOLDOWN",
    "mute": "KEY_MUTE",          # a toggle: the set says nothing of which way it went
    "channel_up": "KEY_CHUP",
    "channel_down": "KEY_CHDOWN",
}

# The keys `key` takes: the set's remote, less KEY_POWER, which is `set_on` and reads back. The type's
# `key` param declares the same list as its range. An input is KEY_HDMI1..4 here: the type's set_input
# verifies `input`, which this set's local door cannot read, so this driver has no set_input.
KEYS = (
    "KEY_HOME", "KEY_RETURN", "KEY_EXIT", "KEY_MENU", "KEY_SOURCE", "KEY_GUIDE", "KEY_INFO",
    "KEY_UP", "KEY_DOWN", "KEY_LEFT", "KEY_RIGHT", "KEY_ENTER",
    "KEY_PLAY", "KEY_PAUSE", "KEY_STOP", "KEY_FF", "KEY_REWIND",
    "KEY_0", "KEY_1", "KEY_2", "KEY_3", "KEY_4", "KEY_5", "KEY_6", "KEY_7", "KEY_8", "KEY_9",
    "KEY_VOLUP", "KEY_VOLDOWN", "KEY_MUTE", "KEY_CHUP", "KEY_CHDOWN",
    "KEY_HDMI1", "KEY_HDMI2", "KEY_HDMI3", "KEY_HDMI4",
)


class WireError(Exception):
    """The set did not answer, or answered something that is not its JSON."""


def _call(w: 'wire_http_samsung.SamsungWire', address: str, path: str = "/api/v2/") -> dict[str, dict[str, str]]:
    url = web_address.url("http", address, path, port=PORT)
    try:
        a = w.send("read", "GET", url)
    except wire.Unanswered as e:
        raise WireError(
            f"no answer from {address}:{PORT} — a Tizen set drops its network interface in "
            f"standby, so this is 'off, or unplugged, or gone' and cannot be narrowed from "
            f"here ({e})") from e
    if a.status != 200:
        raise WireError(f"{address}:{PORT} answered {a.status}")
    try:
        return a.json()
    except wire.Unanswered as e:
        raise WireError(f"{address}:{PORT} answered something that is not Tizen JSON") from e


def read(w: 'wire_http_samsung.SamsungWire', address: str) -> dict[str, typing.Any]:
    """One set's state, in the fields the register's type declares."""
    d = _call(w, address)
    dev = d.get("device") or {}
    power = dev.get("PowerState")
    return {
        # DERIVED, and the derivation is the whole point: the door answering AT ALL is most of
        # the signal. PowerState is carried beside it raw so a reader can disagree.
        "on": power == "on" if power is not None else True,
        "power_state": power,
        "model": dev.get("modelName") or None,
        "display_name": dev.get("name") or None,
        "resolution": dev.get("resolution") or None,
        "os": dev.get("OS") or None,
        "firmware": dev.get("firmwareVersion") or None,
        "network": dev.get("networkType") or None,
        # Not a secret and worth having: it says the set's control needs a pairing token.
        "token_auth": (dev.get("TokenAuthSupport") == "true"),
    }


# ── the writes ────────────────────────────────────


class CannotExpress(Exception):
    """A value this set will not take."""


class Declined(WireError):
    """The set is awake and did not take the key: its websocket refused the paired token, or
    stayed silent while 8001 says the set is on. Never 'unreachable': a rule counts an unreachable
    off as done, and an awake set refusing its token is not off."""


def _declined(w: 'wire_http_samsung.SamsungWire', address: str, why: str) -> 'Declined | WireError':
    """`why` as Declined when 8001 says the set is on; as WireError (unreachable) otherwise."""
    try:
        power = (_call(w, address).get("device") or {}).get("PowerState")
    except WireError:   # the first refusal is the one given
        return WireError(why)
    if power == "on":
        return Declined(f"{why}; 8001 answers PowerState 'on', so the set is awake and refused it")
    return WireError(why)


def set_on(w: 'wire_http_samsung.SamsungWire', address: str, token: str | None, mac: str | None, on: bool) -> dict[str, str]:
    """Power. On is one Wake-on-LAN packet for the set's MAC: a set in standby has no network
    interface for anything else to reach. Off is the remote's power key over the paired websocket.
    Neither carries state, so the door reads back."""
    # THE WRITE GATE, AT THE WIRE.
    import ownership
    ownership.assert_may_write(f"samsung: set_on on={on} at {address}")
    if on:
        if not mac:
            raise WireError(f"the set at {address} has no MAC in the register; a wake names one")
        try:
            sent = w.wake("write", mac, address)
        except wire.Unanswered as e:
            raise WireError(str(e)) from e
        return {"sent": f"wake {mac} via {sent}"}
    if not token:
        raise WireError(f"the set at {address} has no pairing token; its power key needs one")
    try:
        event = w.remote_key("write", address, token, POWER_KEY)
    except wire.Unanswered as e:
        raise _declined(w, address,
                        f"no answer from {address}:8002 — the set is already in standby, or "
                        f"unplugged ({e})") from e
    if event != CONNECTED:
        raise Declined(
            f"the set did not admit the paired token: it answered {event!r} — a person must accept "
            f"the prompt on the set again, and the new token is kept as its secret")
    return {"sent": POWER_KEY}


def play(w: 'wire_http_samsung.SamsungWire', address: str, video: str | None) -> dict[str, typing.Any]:
    """One YouTube video on the set, by its DIAL door: the YouTube app starts if it is not running.
    The set answers 201 when it takes the request; without the YouTube origin it refuses 403."""
    import ownership
    ownership.assert_may_write(f"samsung: play {video} at {address}")
    if not isinstance(video, str) or not VIDEO_ID.match(video):
        raise CannotExpress(f"{video!r} is not a YouTube video id (11 of A-Z a-z 0-9 _ -)")
    url = web_address.url("http", address, "/ws/apps/YouTube", port=DIAL_PORT)
    try:
        a = w.send("write", "POST", url, data=f"v={video}".encode(),
                   headers={"Origin": YOUTUBE_ORIGIN,
                            "Content-Type": "text/plain; charset=utf-8"})
    except wire.Unanswered as e:
        raise WireError(f"no answer from {address}:{DIAL_PORT} — the set is in standby ({e})") from e
    if a.status not in (200, 201):
        raise WireError(f"{address}:{DIAL_PORT} answered {a.status} to the YouTube request")
    return {"sent": f"youtube {video}", "status": a.status}


# ── the remote keys ─────────────────────────────────────────────────────────────────────


def _press(w: 'wire_http_samsung.SamsungWire', address: str, token: str | None, key: str) -> dict[str, str]:
    """One key over the paired websocket; the set's first event must admit the token."""
    if not token:
        raise WireError(f"the set at {address} has no pairing token; a remote key needs one")
    try:
        event = w.remote_key("write", address, token, key)
    except wire.Unanswered as e:
        raise _declined(w, address,
                        f"no answer from {address}:8002 — the set is in standby, or unplugged "
                        f"({e})") from e
    if event != CONNECTED:
        raise Declined(
            f"the set did not admit the paired token: it answered {event!r} — a person must accept "
            f"the prompt on the set again, and the new token is kept as its secret")
    return {"sent": key}


def remote(w: 'wire_http_samsung.SamsungWire', address: str, token: str | None, verb: str) -> dict[str, str]:
    """One of the type's fixed-key verbs (VERB_KEYS): volume, mute, channel."""
    import ownership
    ownership.assert_may_write(f"samsung: {verb} at {address}")
    if verb not in VERB_KEYS:
        raise CannotExpress(f"{verb!r} is not one of {', '.join(VERB_KEYS)}")
    return _press(w, address, token, VERB_KEYS[verb])


def key(w: 'wire_http_samsung.SamsungWire', address: str, token: str | None, name: str | None) -> dict[str, str]:
    """Any one key of KEYS, by its name."""
    import ownership
    ownership.assert_may_write(f"samsung: key {name} at {address}")
    if name not in KEYS:
        raise CannotExpress(f"{name!r} is not one of the set's keys this driver sends")
    return _press(w, address, token, name)


def arm(verb: str, address: str, values: dict[str, typing.Any], **_: object) -> tuple[int, dict[str, typing.Any]]:
    """Samsung Tizen sets. No credential exists for
    the READ — the vendor serves 8001 to the LAN. Power off needs the pairing token the set issued
    on its on-screen prompt; the wire substitutes it in every refusal. An act is the write and the
    door's read-back: the ack carries no state."""
    token = values.get("token")
    w = seam._held_or_new("http-samsung", values)
    if token:
        w.secrets.add(token, "{samsung_token}")
    with seam.named({CannotExpress: "out-of-range",
                     Declined: "device-declined",
                     WireError: "unreachable"}):
        if verb == "read":
            return 200, read(w, address)
        if verb == "set_on":
            return 200, set_on(w, address, token, values.get("mac"), bool(values["on"]))
        if verb == "play":
            return 200, play(w, address, values.get("video"))
        if verb in VERB_KEYS:
            return 200, remote(w, address, token, verb)
        if verb == "key":
            return 200, key(w, address, token, values.get("button"))
        raise refusals.Refused("driver-cannot", f"the samsung driver has no wire call for {verb!r}")
