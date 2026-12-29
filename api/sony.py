"""Sony BRAVIA sets — Sony's documented IP control on port 80.

Each set holds a PRE-SHARED KEY a person typed on the set (Settings > Network & Internet > Home network >
IP control); the key travels in the `X-Auth-PSK` header and nowhere else. Power status and the set's remote
codes answer with no key; identity, power off and the remote keys need it.

THE WIRE, AS TESTED ON TWO SETS:

    read     POST /sony/system  getPowerStatus            -> {"status": "active" | "standby"}
             POST /sony/audio   getVolumeInformation      -> per output: volume 0..100, mute (awake only)
             POST /sony/avContent getPlayingContentInfo   -> the source's uri (awake only)
    on       POST /sony/IRCC    X_SendIRCC <WakeUp code>  -> HTTP 200; `active` read within 3 s
    off      POST /sony/system  setPowerStatus false      -> {"result": []}; `standby` within 3 s
    volume   POST /sony/audio   setAudioVolume            speaker, "0".."100" as a string; at 0 the set mutes itself
    mute     POST /sony/audio   setAudioMute              {"status": true | false}
    input    POST /sony/avContent setPlayContent          uri extInput:hdmi?port=1..4, extInput:composite?port=1
    device   POST /sony/avContent setPlayContent          the `cec` uri of a named device behind an HDMI port
    key      POST /sony/IRCC    X_SendIRCC <code>         HTTP 200, no state; the code is the set's own
    app      POST /sony/appControl setActiveApp           the uri of a title in getApplicationList; no call tells
                                                          which app is open
    close    POST /sony/appControl terminateApps
    text     POST /sony/appControl setTextForm            only while a text field is open, else [7, "Illegal State"]
    picture  POST /sony/video   setPictureQualitySettings `target` and `value` from the set's own candidates
    sound    POST /sony/audio   setSoundSettings 1.1, setSpeakerSettings
    saving   POST /sony/system  setPowerSavingMode        off, low, high, pictureOff (the panel dark, the sound on)
    light    POST /sony/system  setLEDIndicatorStatus 1.1
    restart  POST /sony/system  requestReboot

IN STANDBY THE SET REFUSES the audio and content reads, `[40005, "Display Is Turned off"]`, so the read
asks them only of an awake set and serves `volume`, `muted` and `input`
State"]`: no input is selected, and `input` is null.

`setPowerStatus true` IS REFUSED FROM STANDBY, `[7, "Illegal State"]`: on is the set's own WakeUp remote
key, never that call. The WakeUp code is the set's answer to `getRemoteControllerInfo`, not a constant.

A SET IN STANDBY ANSWERS only with its Remote start at "On (networked standby)". A set that does not answer
is unplugged, off its Ethernet, or has Remote start off; this driver cannot tell those apart and says all
three.

EVERY JSON CALL GOES TO THE SAME PATH. The recording key (design/rakhwala.md, section 7.8) is the method,
path, query and headers, never the body, so each call carries its method name in `X-Sony-Method`, a header
the set ignores: without it `getPowerStatus` and `setPowerStatus` would
be one recording.
"""

import html
import typing

import web_address
import wire

PORT = 80
PSK_HEADER = "X-Auth-PSK"
METHOD_HEADER = "X-Sony-Method"

_IRCC_BODY = (
    '<?xml version="1.0"?><s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
    's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body>'
    '<u:X_SendIRCC xmlns:u="urn:schemas-sony-com:service:IRCC:1"><IRCCCode>{code}</IRCCCode>'
    '</u:X_SendIRCC></s:Body></s:Envelope>')
_IRCC_ACTION = '"urn:schemas-sony-com:service:IRCC:1#X_SendIRCC"'


class WireError(Exception):
    """The set did not answer, refused, or answered something that is not its JSON. `code` is the set's own
    error number when it refused a call, else None."""
    code: int | None = None


class Declined(WireError):
    """The set answered and did not take the command: never `unreachable`, which would send a person to a set
    that is awake and well."""


class CannotExpress(Exception):
    """A value this set will not take: refused, never clamped."""


VOLUME_MAX = 100              # the wire's 0..100, which is the television type's own `volume` range
SPEAKER = "speaker"
COMPOSITE = "extInput:composite?port=1"
INPUTS = {**{f"hdmi{n}": f"extInput:hdmi?port={n}" for n in (1, 2, 3, 4)}, "composite": COMPOSITE}
NO_CONTENT = (7, 40005)       # Illegal State (an app, the home screen); Display Is Turned off


def _unanswered(address: str, e: 'wire.Unanswered') -> 'WireError':
    return WireError(
        f"no answer from {address}:{PORT} — the set is unplugged, off its Ethernet, or its Remote "
        f"start is not 'On (networked standby)'; this cannot be narrowed from here ({e})")


def _rpc(w: typing.Any, cls: str, address: str, method: str, params: list[typing.Any] | None = None, psk: str | None = None,
         service: str = "system", version: str = "1.0") -> typing.Any:
    """One JSON-RPC call: the `result` list, or WireError naming the set's own error."""
    headers = {METHOD_HEADER: method}
    if psk is not None:
        headers[PSK_HEADER] = psk
    url = web_address.url("http", address, "/sony/{service}", port=PORT, service=service)
    body = {"method": method, "id": 1, "params": params or [], "version": version}
    try:
        a = w.send(cls, "POST", url, headers=headers, json=body)
    except wire.Unanswered as e:
        raise _unanswered(address, e) from e
    if a.status != 200:
        raise WireError(f"{address}:{PORT} answered {a.status} to {method}")
    try:
        got = a.json(method)
    except wire.Unanswered as e:
        raise WireError(f"{address}:{PORT} answered {method} with something that is not JSON") from e
    if not isinstance(got, dict):
        raise WireError(f"{address}:{PORT} answered {method} with {type(got).__name__}, not an object")
    if got.get("error"):
        code, why = (list(got["error"]) + [None, None])[:2]
        err = WireError(f"the set refused {method}: [{code}, {why!r}]"
                        + (" — the pre-shared key is wrong or IP control is off" if code in (401, 403) else ""))
        err.code = code
        raise err
    return got.get("result") or []


def read(w: typing.Any, address: str, psk: str) -> dict[str, typing.Any]:
    """One set's state, in the fields the register's `television` type declares and this driver carries:
    power (no key), the set's own identity and its network interface (with the key), and on an awake set its
    mute and its input (with the key) — five exchanges at most."""
    result = _rpc(w, "read", address, "getPowerStatus")
    status = (result[0] or {}).get("status") if result else None
    if status is None:
        raise WireError(f"{address}:{PORT} answered getPowerStatus with no status")
    info = _rpc(w, "read", address, "getSystemInformation", psk=psk)
    info = (info[0] or {}) if info else {}
    nets = _rpc(w, "read", address, "getNetworkSettings", [{"netif": ""}], psk=psk)
    ifaces = [n.get("netif") for n in (nets[0] if nets and isinstance(nets[0], list) else [])
              if isinstance(n, dict) and n.get("ipAddrV4")]
    out = {
        # DERIVED from the set's own word, which is carried raw beside it so a reader can disagree.
        "on": status == "active",
        "power_state": status,
        "model": info.get("model") or None,
        "display_name": info.get("name") or None,
        # The interface that holds an address, in the type's range: `eth*` is wired, `wlan*`
        # wireless; one outside both is kept as the set names it, and the range grade names it.
        "network": _medium([i for i in ifaces if i]),
        "volume": None,
        "muted": None,
        "input": None,
    }
    if status == "active":
        out.update(_audio(w, address, psk))
        out["input"] = _input(w, address, psk)
    return out


def _audio(w: typing.Any, address: str, psk: str) -> dict[str, typing.Any]:
    """The speaker output's volume (0..100) and mute, from getVolumeInformation; null when the set has no
    picture to serve."""
    try:
        result = _rpc(w, "read", address, "getVolumeInformation", psk=psk, service="audio")
    except WireError as e:
        if e.code in NO_CONTENT:
            return {"volume": None, "muted": None}
        raise
    outputs = [o for o in (result[0] if result and isinstance(result[0], list) else []) if isinstance(o, dict)]
    speaker = next((o for o in outputs if o.get("target") == SPEAKER), outputs[0] if outputs else {})
    mute, volume = speaker.get("mute"), speaker.get("volume")
    return {"volume": int(volume) if isinstance(volume, (int, float)) and not isinstance(volume, bool) else None,
            "muted": bool(mute) if mute is not None else None}


def _input(w: typing.Any, address: str, psk: str) -> str | None:
    """The selected input: `hdmi1`..`hdmi4` for an HDMI port, `composite`, the set's own source name or uri
    for any other (`tv:atsct`, a `cec` device), null when an app or the home screen is showing."""
    try:
        result = _rpc(w, "read", address, "getPlayingContentInfo", psk=psk, service="avContent")
    except WireError as e:
        if e.code in NO_CONTENT:
            return None
        raise
    playing = (result[0] or {}) if result and isinstance(result[0], dict) else {}
    uri = playing.get("uri") or ""
    for name, known in INPUTS.items():
        if uri == known:
            return name
    if uri.startswith("extInput:hdmi?port="):
        return uri
    return playing.get("source") or uri or None


def _medium(ifaces: list[str]) -> str | None:
    kinds = {"wired" if i.startswith("eth") else "wireless" if i.startswith("wlan") else i
             for i in ifaces}
    return ",".join(sorted(kinds)) or None


def _codes(w: typing.Any, address: str) -> dict[str, str]:
    """The set's own remote codes by name, from `getRemoteControllerInfo` (no key)."""
    result = _rpc(w, "write", address, "getRemoteControllerInfo")
    codes = result[1] if len(result) > 1 and isinstance(result[1], list) else []
    return {c["name"]: c["value"] for c in codes if isinstance(c, dict) and c.get("name") and c.get("value")}


def wake_code(w: typing.Any, address: str) -> str:
    """The set's own WakeUp remote code."""
    codes = _codes(w, address)
    if "WakeUp" not in codes:
        raise WireError(f"{address}:{PORT} lists no WakeUp code among its {len(codes)} remote codes")
    return codes["WakeUp"]


def _press(w: typing.Any, address: str, psk: str, name: str, code: str) -> dict[str, str]:
    """One remote code over IRCC. The answer carries no state."""
    url = web_address.url("http", address, "/sony/IRCC", port=PORT)
    headers = {PSK_HEADER: psk, METHOD_HEADER: "X_SendIRCC", "SOAPACTION": _IRCC_ACTION,
               "Content-Type": "text/xml; charset=UTF-8"}
    try:
        a = w.send("write", "POST", url, headers=headers,
                   data=_IRCC_BODY.format(code=html.escape(str(code))).encode())
    except wire.Unanswered as e:
        raise _unanswered(address, e) from e
    if a.status != 200:
        raise WireError(f"{address}:{PORT} answered {a.status} to the {name} key"
                        + (" — the pre-shared key is wrong or IP control is off" if a.status in (401, 403) else ""))
    return {"sent": name}


def set_on(w: typing.Any, address: str, psk: str, on: bool) -> dict[str, str]:
    """Power: on is the WakeUp remote key, off is `setPowerStatus false`. The ack carries no state, so the
    door reads back."""
    # THE WRITE GATE, AT THE WIRE: the owner writes only a reach it owns,
    # and any other process writes nothing. Reads are untouched.
    import ownership
    ownership.assert_may_write(f"sony: set_on on={on} at {address}")
    if not on:
        _rpc(w, "write", address, "setPowerStatus", [{"status": False}], psk=psk)
        return {"sent": "setPowerStatus false"}
    return _press(w, address, psk, "WakeUp", wake_code(w, address))


def set_volume(w: typing.Any, address: str, psk: str, volume: typing.Any) -> dict[str, typing.Any]:
    """The speaker volume, 0..100 as the television type declares it and as the wire takes it. Refused out
    of range, never clamped. The ack carries no state, so the door reads back."""
    import ownership
    ownership.assert_may_write(f"sony: set_volume volume={volume} at {address}")
    if isinstance(volume, bool) or not isinstance(volume, int) or not 0 <= volume <= VOLUME_MAX:
        raise CannotExpress(f"volume is a whole number 0..{VOLUME_MAX}; got {volume!r}")
    _rpc(w, "write", address, "setAudioVolume", [{"target": SPEAKER, "volume": str(volume)}],
         psk=psk, service="audio")
    return {"sent": f"setAudioVolume {volume}", "volume": volume}


def set_mute(w: typing.Any, address: str, psk: str, muted: bool | str | None) -> dict[str, str]:
    """Mute on or off. The ack carries no state, so the door reads back."""
    import ownership
    ownership.assert_may_write(f"sony: set_mute muted={muted} at {address}")
    if not isinstance(muted, bool):
        raise CannotExpress(f"muted is true or false; got {muted!r}")
    _rpc(w, "write", address, "setAudioMute", [{"status": muted}], psk=psk, service="audio")
    return {"sent": f"setAudioMute {str(muted).lower()}"}


def set_input(w: typing.Any, address: str, psk: str, input: str | None) -> dict[str, str]:
    """One input, by setPlayContent on its uri. The ack carries no state, so the door reads back."""
    import ownership
    ownership.assert_may_write(f"sony: set_input input={input} at {address}")
    if input not in INPUTS:
        raise CannotExpress(f"input is one of {', '.join(INPUTS)}; got {input!r}")
    uri = INPUTS[input]
    _rpc(w, "write", address, "setPlayContent", [{"uri": uri}], psk=psk, service="avContent")
    return {"sent": f"setPlayContent {uri}"}


# ── the remote's keys ───────────────────────────────────────────────────────────────────

# The type's verbs that are one fixed key each.
VERB_KEYS = {
    "volume_up": "VolumeUp",
    "volume_down": "VolumeDown",
    "mute": "Mute",              # a toggle; `set_mute` is the one that says which way
    "channel_up": "ChannelUp",
    "channel_down": "ChannelDown",
}
# Power is `on` and `off`, which read back: no key here turns the set on or off.
POWER_KEYS = ("TvPower", "WakeUp", "PowerOff", "Sleep")
# The keys `key` takes. The type's `button` param declares the same names in its range.
KEYS = (
    "Home", "Return", "Exit", "Up", "Down", "Left", "Right", "Confirm", "Enter", "Options", "ActionMenu",
    "Display", "Help", "Input", "Tv", "GGuide", "EPG", "Jump",
    "Play", "Pause", "Stop", "Rewind", "Forward", "Prev", "Next",
    "Num0", "Num1", "Num2", "Num3", "Num4", "Num5", "Num6", "Num7", "Num8", "Num9", "DOT",
    "VolumeUp", "VolumeDown", "Mute", "ChannelUp", "ChannelDown",
    "Hdmi1", "Hdmi2", "Hdmi3", "Hdmi4", "SyncMenu",
    "ClosedCaption", "SubTitle", "Audio", "MediaAudioTrack", "Wide", "PictureMode", "PictureOff", "SleepTimer",
    "Red", "Green", "Yellow", "Blue", "YouTube", "Netflix", "GooglePlay",
)


def key(w: typing.Any, address: str, psk: str, name: str | None) -> dict[str, str]:
    """One key of KEYS, by the set's own code for it."""
    import ownership
    ownership.assert_may_write(f"sony: key {name} at {address}")
    if name not in KEYS:
        raise CannotExpress(f"{name!r} is not one of the keys this driver sends"
                            + ("; power is `on` and `off`" if name in POWER_KEYS else ""))
    code = _codes(w, address).get(name)
    if code is None:
        raise Declined(f"the set at {address} lists no {name} key")
    return _press(w, address, psk, name, code)


def remote(w: typing.Any, address: str, psk: str, verb: str) -> dict[str, str]:
    """One of the type's fixed-key verbs (VERB_KEYS)."""
    if verb not in VERB_KEYS:
        raise CannotExpress(f"{verb!r} is not one of {', '.join(VERB_KEYS)}")
    return key(w, address, psk, VERB_KEYS[verb])


# ── what the set runs and how it looks and sounds ───────────────────────────────────────

def _ask(w: typing.Any, address: str, method: str, params: list[typing.Any] | None, psk: str, service: str = "system",
         version: str = "1.0") -> list[typing.Any]:
    """One write whose refusal by an awake set is `Declined`, with the set's own words. A wrong key and
    silence stay WireError."""
    try:
        return _rpc(w, "write", address, method, params, psk=psk, service=service, version=version)
    except WireError as e:
        if e.code is None or e.code in (401, 403):
            raise
        no = Declined(str(e))
        no.code = e.code
        raise no from e


def _named(what: str, name: typing.Any, titles: dict[str, str]) -> tuple[str, str]:
    """The one entry of `titles` ({title: uri}) a caller's name means, whatever its case; refused by name."""
    if isinstance(name, str):
        for title, uri in titles.items():
            if title.casefold() == name.strip().casefold():
                return title, uri
    raise CannotExpress(f"the set has no {what} {name!r}; it has {', '.join(titles) or 'none'}")


def open_app(w: typing.Any, address: str, psk: str, app: str | None) -> dict[str, str]:
    """One app, by its title on the set. No call tells which app is open, so nothing is read back."""
    import ownership
    ownership.assert_may_write(f"sony: open_app {app} at {address}")
    result = _ask(w, address, "getApplicationList", None, psk, "appControl")
    titles: dict = {}
    for a in result[0] if result and isinstance(result[0], list) else []:
        if isinstance(a, dict) and a.get("title") and a.get("uri"):
            titles.setdefault(html.unescape(a["title"]), a["uri"])
    title, uri = _named("app", app, titles)
    _ask(w, address, "setActiveApp", [{"uri": uri}], psk, "appControl")
    return {"sent": f"setActiveApp {title}"}


def close_apps(w: typing.Any, address: str, psk: str) -> dict[str, str]:
    """Every app the set lets a caller close."""
    import ownership
    ownership.assert_may_write(f"sony: close_apps at {address}")
    _ask(w, address, "terminateApps", None, psk, "appControl")
    return {"sent": "terminateApps"}


def enter_text(w: typing.Any, address: str, psk: str, text: str | None) -> dict[str, str]:
    """Text into the field that is open on the set's screen; with none open the set declines."""
    import ownership
    ownership.assert_may_write(f"sony: enter_text ({len(text) if isinstance(text, str) else '?'} characters) at {address}")
    if not isinstance(text, str) or not text:
        raise CannotExpress("text is a line of one character or more")
    _ask(w, address, "setTextForm", [text], psk, "appControl")
    return {"sent": f"setTextForm, {len(text)} characters"}


def select_device(w: typing.Any, address: str, psk: str, name: str | None) -> dict[str, str]:
    """A player behind an HDMI port, by the name it gives the set (HDMI-CEC), read back."""
    import ownership
    ownership.assert_may_write(f"sony: select_device {name} at {address}")
    result = _ask(w, address, "getCurrentExternalInputsStatus", None, psk, "avContent", "1.1")
    devices: dict = {}
    for i in result[0] if result and isinstance(result[0], list) else []:
        if isinstance(i, dict) and str(i.get("uri", "")).startswith("extInput:cec") and i.get("title"):
            devices.setdefault(html.unescape(i["title"]), i["uri"])
    title, uri = _named("connected device", name, devices)
    _ask(w, address, "setPlayContent", [{"uri": uri}], psk, "avContent")
    return {"sent": f"setPlayContent {title}"}


# The settings each verb changes: name -> (service, write, version, read).
SOUND = {
    "outputTerminal": ("setSoundSettings", "getSoundSettings", "1.1"),
    **{t: ("setSpeakerSettings", "getSpeakerSettings", "1.0")
       for t in ("tvPosition", "subwooferLevel", "subwooferFreq", "subwooferPhase", "subwooferPower")},
}
PICTURE = ("pictureMode", "autoPictureMode", "brightness", "contrast", "color", "hue", "sharpness",
           "colorTemperature", "colorSpace", "lightSensor", "autoLocalDimming", "xtendedDynamicRange", "hdrMode")


def _setting(w: typing.Any, address: str, psk: str, service: str, setter: str, getter: str, version: str, target: str,
             value: typing.Any) -> dict[str, str]:
    """One setting written and read back by its own name: the set takes some values and keeps the old one."""
    if not isinstance(value, str) or not value:
        raise CannotExpress(f"the value of {target} is text, as the set spells it; got {value!r}")
    _ask(w, address, setter, [{"settings": [{"target": target, "value": value}]}], psk, service, version)
    result = _ask(w, address, getter, [{"target": target}], psk, service, version)
    rows = result[0] if result and isinstance(result[0], list) else []
    held = next((r.get("currentValue") for r in rows if isinstance(r, dict) and r.get("target") == target), None)
    if held != value:
        raise Declined(f"the set answered {target}={value} and reads back {held!r}")
    return {"sent": f"{setter} {target}={value}", "setting": target, "value": held}


def set_picture(w: typing.Any, address: str, psk: str, setting: str | None, value: int | str | None) -> dict[str, str]:
    """One picture setting, to a value the set offers for it, read back."""
    import ownership
    ownership.assert_may_write(f"sony: set_picture {setting}={value} at {address}")
    if setting not in PICTURE:
        raise CannotExpress(f"setting is one of {', '.join(PICTURE)}; got {setting!r}")
    return _setting(w, address, psk, "video", "setPictureQualitySettings", "getPictureQualitySettings", "1.0",
                    setting, value)


def set_sound(w: typing.Any, address: str, psk: str, setting: str | None, value: str | None) -> dict[str, str]:
    """One sound setting — where the sound goes, and the speaker's own — read back."""
    import ownership
    ownership.assert_may_write(f"sony: set_sound {setting}={value} at {address}")
    if setting not in SOUND:
        raise CannotExpress(f"setting is one of {', '.join(SOUND)}; got {setting!r}")
    setter, getter, version = SOUND[setting]
    return _setting(w, address, psk, "audio", setter, getter, version, setting, value)


SAVING = ("off", "low", "high", "pictureOff")


def set_power_saving(w: typing.Any, address: str, psk: str, mode: str | None) -> dict[str, str]:
    """The set's power saving; `pictureOff` darkens the panel and keeps the sound. Read back."""
    import ownership
    ownership.assert_may_write(f"sony: set_power_saving {mode} at {address}")
    if mode not in SAVING:
        raise CannotExpress(f"mode is one of {', '.join(SAVING)}; got {mode!r}")
    _ask(w, address, "setPowerSavingMode", [{"mode": mode}], psk)
    result = _ask(w, address, "getPowerSavingMode", None, psk)
    held = (result[0] or {}).get("mode") if result else None
    if held != mode:
        raise Declined(f"the set answered power saving {mode} and reads back {held!r}")
    return {"sent": f"setPowerSavingMode {mode}", "mode": held}


LIGHTS = {True: "SimpleResponse", False: "Off"}


def set_led(w: typing.Any, address: str, psk: str, on: bool | str | None) -> dict[str, str]:
    """The light on the set's frame: on answers the remote, off stays dark. Read back."""
    import ownership
    ownership.assert_may_write(f"sony: set_led on={on} at {address}")
    if not isinstance(on, bool):
        raise CannotExpress(f"on is true or false; got {on!r}")
    want = LIGHTS[on]
    _ask(w, address, "setLEDIndicatorStatus", [{"mode": want, "status": str(on).lower()}], psk, version="1.1")
    result = _ask(w, address, "getLEDIndicatorStatus", None, psk)
    held = (result[0] or {}).get("mode") if result else None
    if held != want:
        raise Declined(f"the set answered light {want} and reads back {held!r}")
    return {"sent": f"setLEDIndicatorStatus {want}"}


def restart(w: typing.Any, address: str, psk: str) -> dict[str, str]:
    """The set restarts: it is off the network for a while and says nothing of its return here."""
    import ownership
    ownership.assert_may_write(f"sony: restart at {address}")
    _ask(w, address, "requestReboot", None, psk)
    return {"sent": "requestReboot"}
