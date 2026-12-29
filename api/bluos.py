"""BluOS — the Bluesound Node players on the LAN.

Local HTTP on port 11000, XML, no authentication. Like the Tesla Wall Connector this needs
no credential at all, and for the same reason: the vendor serves it openly to the LAN.

WHY XML AND NOT JSON. BluOS predates the JSON habit and has never moved; `/Status` returns
an XML document and there is no JSON endpoint. The parse below is stdlib ElementTree — this
driver adds no dependency, unlike smarthq which needed lxml for GE's HTML forms.

THE ONE FIELD THAT LIES BY OMISSION: `state`. It reports `stream`, `play`, `pause`, `stop`
or `connecting`, and a Node sitting on an HDMI input with nothing playing still says
`stream`. So "is music playing" cannot be read off `state` alone — the driver returns
`playing` derived from state AND the presence of a track, and keeps the raw state beside it
so a reader can disagree.

VOLUME IS 0..100 ON THE WIRE and the register speaks 0..1 for every other level in this
estate — Hue brightness, Lutron output, PowerView position. The conversion is the driver's,
not the caller's, exactly as it is for hue.

THE COMMANDS ARE THE VENDOR'S OWN (BluOS Custom Integration API v1.7): /Play, /Pause, /Stop,
/Skip, /Back, /Volume?mute= and /Preset?id=, each one GET with no body, each answered by a small
XML document. The type's action names the field the door reads back; skip, back and preset
verify nothing, because what plays next is the source's choice, not a field this read can grade.
Input selection is not built.
"""

import typing
import xml.etree.ElementTree
import xml.etree.ElementTree as ET

import refusals
import seam
import web_address
import wire

import fault_log

if typing.TYPE_CHECKING:
    import wire_http

went_on_logger = fault_log.went_on_logger


PORT = 11000
VOLUME_MAX = 100


class WireError(Exception):
    """The player did not answer, or answered something that is not its XML. `status` is the HTTP
    status when it answered one other than 200, else None."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class CannotExpress(Exception):
    """A value this player will not take."""


class Declined(Exception):
    """The player answered and refused the command: an `<error>` document (measured: /Back on a
    radio stream answers 200 `<error><message>back disabled</message></error>`), or 404 for a
    preset it does not have (measured: `/Preset?id=99` answers 404 `Preset Not Found`)."""


def _call(w: 'wire_http.HttpWire', address: str, path: str, cls: str = "read") -> xml.etree.ElementTree.Element:
    """One request on the player's wire (`wire_http_bluos.py`), its XML parsed here."""
    url = web_address.url("http", address, path, port=PORT)
    try:
        a = w.send(cls, "GET", url)
    except wire.Unanswered as e:
        raise WireError(
            f"{url} did not answer: {e}. There is no credential for this device — an "
            f"unreachable player is a network or a lease problem.") from e
    if a.status != 200:
        raise WireError(f"{path} refused with {a.status}", status=a.status)
    try:
        return ET.fromstring(a.body)
    except ET.ParseError as e:
        raise WireError(
            f"{url} answered something that is not BluOS XML: {e}. Port {PORT} is the BluOS "
            f"API; port 80 on these units is a 404 and is not it.") from e


def _text(root: xml.etree.ElementTree.Element, tag: str) -> str | None:
    el = root.find(tag)
    return el.text if el is not None and el.text is not None else None


def _int(root: xml.etree.ElementTree.Element, tag: str) -> int | None:
    v = _text(root, tag)
    try:
        return int(v or "")
    except ValueError:   # no number there, so none is given
        return None


def read(w: 'wire_http.HttpWire', address: str) -> dict[str, typing.Any]:
    """One player's state, in the fields the register's type declares."""
    s = _call(w, address, "/Status")
    state = _text(s, "state")
    vol = _int(s, "volume")
    # title1 is the source or the track depending on what is playing; title2 and title3 are
    # artist and album when there is one. A Node on an HDMI input fills title1 only.
    title1, title2, title3 = _text(s, "title1"), _text(s, "title2"), _text(s, "title3")
    return {
        # DERIVED, not read: a Node on an HDMI input with silence still reports state=stream.
        # See the module docstring — this is the field a person means by "is it playing".
        "playing": bool(state in ("play", "stream") and (title2 or title3)),
        "state": state,
        "volume": (vol / VOLUME_MAX) if vol is not None else None,
        "muted": _text(s, "mute") == "1",
        "source": _text(s, "service"),
        "now_playing": " — ".join(x for x in (title2, title3) if x) or None,
        "input": title1,
        "position_s": _int(s, "secs"),
        "length_s": _int(s, "totlen"),
        "model": _model(w, address),
    }


def _model(w: 'wire_http.HttpWire', address: str) -> str | None:
    """THE DRIVER CARRIES `model` FOR AN AUDIO DEVICE, so its read serves it. /Status has no model;
    /SyncStatus does, and a player's model does not change while the wire is held, so it is read
    once per held wire and per address. A /SyncStatus that does not answer is not held and
    leaves the field null for this read; the next read asks again."""
    held = w.__dict__.setdefault("_bluos_models", {})
    if address not in held:
        try:
            held[address] = identity(w, address)["model"]
        except (WireError, wire.Unanswered):
            went_on_logger.exception("bluos: model_of")
            return None
    return held[address]


def set_volume(w: 'wire_http.HttpWire', address: str, level: int) -> dict[str, typing.Any]:
    """Set volume, 0..1 in the register's language.

    Refused out of range rather than clamped: a caller that asks for 1.5 has a bug, and
    quietly giving them 1.0 hides it until the day the number matters.
    """
    # THE WRITE GATE, AT THE WIRE. Ownership, asked of the reach the door
    # named for this call (ownership.py): the owner writes only a reach it owns, and any other
    # process writes nothing — the logic acts at its door.
    # It is HERE, in the function that moves the thing, and not only at the door that calls it:
    # a gate a caller must remember is a gate with as many holes as there are callers, and this
    # application has two — /v1/act and the worker's own subcommands. Reads are untouched.
    import ownership
    ownership.assert_may_write(f"bluos: set_volume level={level} at {address}")
    if not isinstance(level, (int, float)) or not 0 <= level <= 1:
        raise CannotExpress(f"volume is 0..1 in this register's language; got {level!r}")
    level_on_wire = round(level * VOLUME_MAX)
    # ONE EXCHANGE: the door's verify is the read-back.
    _call(w, address, web_address.path("/Volume?level={level}", level=level_on_wire), cls="write")
    return {"volume": level}


def _command(w: 'wire_http.HttpWire', address: str, path: str) -> xml.etree.ElementTree.Element:
    """One command on the wire, and the player's answer. A command the player refuses comes back
    200 with an `<error>` root, so the status alone does not say it moved; that is Declined."""
    root = _call(w, address, path, cls="write")
    if root.tag == "error":
        raise Declined(f"{path} declined by the player: {_text(root, 'message') or 'no message'}")
    return root


def _transport(w: 'wire_http.HttpWire', address: str, path: str) -> str | None:
    """One transport command, and the player's own answer to it — the XML root's text, a state
    word (measured: /Play, /Pause, /Stop and /Skip answer `<state>`). An idle player with nothing
    queued answers /Play `<state>stop</state>` and moves nothing; the door's read-back says so."""
    root = _command(w, address, path)
    return (root.text or "").strip() or None


def play(w: 'wire_http.HttpWire', address: str) -> dict[str, str | None]:
    """Play what is loaded. The door reads `playing` back."""
    # THE WRITE GATE, AT THE WIRE — see set_volume.
    import ownership
    ownership.assert_may_write(f"bluos: play at {address}")
    return {"answer": _transport(w, address, "/Play")}


def pause(w: 'wire_http.HttpWire', address: str) -> dict[str, str | None]:
    """Pause. The door reads `state` back."""
    import ownership
    ownership.assert_may_write(f"bluos: pause at {address}")
    return {"answer": _transport(w, address, "/Pause")}


def stop(w: 'wire_http.HttpWire', address: str) -> dict[str, str | None]:
    """Stop. The door reads `state` back."""
    import ownership
    ownership.assert_may_write(f"bluos: stop at {address}")
    return {"answer": _transport(w, address, "/Stop")}


def skip(w: 'wire_http.HttpWire', address: str) -> dict[str, str | None]:
    """The next track. Nothing is verified: what plays next is the source's choice."""
    import ownership
    ownership.assert_may_write(f"bluos: skip at {address}")
    return {"answer": _transport(w, address, "/Skip")}


def back(w: 'wire_http.HttpWire', address: str) -> dict[str, str | None]:
    """The start of this track, or the previous one. Nothing is verified."""
    import ownership
    ownership.assert_may_write(f"bluos: back at {address}")
    return {"answer": _transport(w, address, "/Back")}


def set_mute(w: 'wire_http.HttpWire', address: str, muted: bool | int | str | None) -> dict[str, bool]:
    """Mute or unmute. The level is kept: a muted player keeps its volume."""
    import ownership
    ownership.assert_may_write(f"bluos: set_mute muted={muted} at {address}")
    if not isinstance(muted, bool):
        raise CannotExpress(f"muted is true or false; got {muted!r}")
    root = _command(w, address, "/Volume?mute=1" if muted else "/Volume?mute=0")
    return {"muted": root.get("mute") == "1" if root.get("mute") is not None else muted}


def preset(w: 'wire_http.HttpWire', address: str, preset_id: bool | float | str) -> dict[str, int]:
    """Load and play the player's own preset `preset_id`. Nothing is verified: the preset's
    source is the player's, and this read has no field that names a preset."""
    import ownership
    ownership.assert_may_write(f"bluos: preset id={preset_id} at {address}")
    if isinstance(preset_id, bool) or not isinstance(preset_id, int) or preset_id < 1:
        raise CannotExpress(f"a preset id is a whole number from 1; got {preset_id!r}")
    try:
        _command(w, address, web_address.path("/Preset?id={id}", id=preset_id))
    except WireError as e:
        if e.status == 404:
            raise Declined(f"the player has no preset {preset_id} (404 Preset Not Found)") from e
        raise
    return {"preset": preset_id}


def identity(w: 'wire_http.HttpWire', address: str) -> dict[str, typing.Any]:
    """The node's model, from its /SyncStatus document on the same wire."""
    root = _call(w, address, "/SyncStatus")
    brand = root.get("brand")
    model = root.get("model")           # the part number, e.g. N130
    name = root.get("modelName")        # the marketing name, e.g. NODE
    full = " ".join(x for x in (brand, name, f"({model})" if model else None) if x)
    return {
        "model": full or None,
        # BluOS serves no serial number on this endpoint. Its `mac` IS the identity the
        # register keys on and is already held, so an absent serial here is a property of
        # the vendor's document, not a gap in what was asked.
        "serial": None,
        "source": f"GET {address}:11000/SyncStatus",
        "serial_note": "BluOS serves no serial number on /SyncStatus; the MAC is its identity.",
    }


def arm(verb: str, address: str, values: dict[str, typing.Any], **_: object) -> tuple[int, dict[str, typing.Any]]:
    """BluOS players. No credential exists — the vendor serves port 11000 to the LAN."""
    w = seam._held_or_new("http-bluos", values)
    with seam.named({CannotExpress: "out-of-range",
                     Declined: "device-declined",
                     WireError: "unreachable"}):
        if verb == "read":
            return 200, read(w, address)
        if verb == "identity":
            return 200, identity(w, address)
        if verb == "set_volume":
            return 200, set_volume(w, address, values["volume"])
        if verb == "play":
            return 200, play(w, address)
        if verb == "pause":
            return 200, pause(w, address)
        if verb == "stop":
            return 200, stop(w, address)
        if verb == "skip":
            return 200, skip(w, address)
        if verb == "back":
            return 200, back(w, address)
        if verb == "set_mute":
            return 200, set_mute(w, address, values["muted"])
        if verb == "preset":
            return 200, preset(w, address, values["id"])
        raise refusals.Refused(
            "driver-cannot",
            f"the bluos driver has no wire call for {verb!r}. It reads, sets volume and mute, "
            f"plays, pauses, stops, skips, goes back and loads a preset; input selection exists "
            f"on the wire and is NOT built.")
