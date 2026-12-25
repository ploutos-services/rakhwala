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
    input    POST /sony/avContent setPlayContent          uri extInput:hdmi?port=1..4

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
    code = None


class CannotExpress(Exception):
    """A value this set will not take: refused, never clamped."""


VOLUME_MAX = 100              # the wire's 0..100, which is the television type's own `volume` range
SPEAKER = "speaker"
INPUTS = {f"hdmi{n}": n for n in (1, 2, 3, 4)}
NO_CONTENT = (7, 40005)       # Illegal State (an app, the home screen); Display Is Turned off


def _unanswered(address, e):
    return WireError(
        f"no answer from {address}:{PORT} — the set is unplugged, off its Ethernet, or its Remote "
        f"start is not 'On (networked standby)'; this cannot be narrowed from here ({e})")


def _rpc(w, cls, address, method, params=None, psk=None, service="system"):
    """One JSON-RPC call: the `result` list, or WireError naming the set's own error."""
    headers = {METHOD_HEADER: method}
    if psk is not None:
        headers[PSK_HEADER] = psk
    url = f"http://{address}:{PORT}/sony/{service}"
    body = {"method": method, "id": 1, "params": params or [], "version": "1.0"}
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


def read(w, address, psk):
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


def _audio(w, address, psk):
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


def _input(w, address, psk):
    """The selected input: `hdmi1`..`hdmi4` for an HDMI port, the set's own source name for any other
    (`tv:atsct`, `extInput:composite`), null when an app or the home screen is showing."""
    try:
        result = _rpc(w, "read", address, "getPlayingContentInfo", psk=psk, service="avContent")
    except WireError as e:
        if e.code in NO_CONTENT:
            return None
        raise
    playing = (result[0] or {}) if result and isinstance(result[0], dict) else {}
    uri = playing.get("uri") or ""
    if uri.startswith("extInput:hdmi?port="):
        port = uri.split("=", 1)[1]
        return f"hdmi{port}" if f"hdmi{port}" in INPUTS else uri
    return playing.get("source") or uri or None


def _medium(ifaces):
    kinds = {"wired" if i.startswith("eth") else "wireless" if i.startswith("wlan") else i
             for i in ifaces}
    return ",".join(sorted(kinds)) or None


def wake_code(w, address):
    """The set's own WakeUp remote code, from `getRemoteControllerInfo` (no key)."""
    result = _rpc(w, "write", address, "getRemoteControllerInfo")
    codes = result[1] if len(result) > 1 and isinstance(result[1], list) else []
    for c in codes:
        if isinstance(c, dict) and c.get("name") == "WakeUp" and c.get("value"):
            return c["value"]
    raise WireError(f"{address}:{PORT} lists no WakeUp code among its {len(codes)} remote codes")


def set_on(w, address, psk, on):
    """Power: on is the WakeUp remote key, off is `setPowerStatus false`. The ack carries no state, so the
    door reads back."""
    # THE WRITE GATE, AT THE WIRE: the owner writes only a reach it owns,
    # and any other process writes nothing. Reads are untouched.
    import ownership
    ownership.assert_may_write(f"sony: set_on on={on} at {address}")
    if not on:
        _rpc(w, "write", address, "setPowerStatus", [{"status": False}], psk=psk)
        return {"sent": "setPowerStatus false"}
    code = wake_code(w, address)
    url = f"http://{address}:{PORT}/sony/IRCC"
    headers = {PSK_HEADER: psk, METHOD_HEADER: "X_SendIRCC", "SOAPACTION": _IRCC_ACTION,
               "Content-Type": "text/xml; charset=UTF-8"}
    try:
        a = w.send("write", "POST", url, headers=headers,
                   data=_IRCC_BODY.format(code=code).encode())
    except wire.Unanswered as e:
        raise _unanswered(address, e) from e
    if a.status != 200:
        raise WireError(f"{address}:{PORT} answered {a.status} to the WakeUp key"
                        + (" — the pre-shared key is wrong or IP control is off" if a.status in (401, 403) else ""))
    return {"sent": "WakeUp"}


def set_volume(w, address, psk, volume):
    """The speaker volume, 0..100 as the television type declares it and as the wire takes it. Refused out
    of range, never clamped. The ack carries no state, so the door reads back."""
    import ownership
    ownership.assert_may_write(f"sony: set_volume volume={volume} at {address}")
    if isinstance(volume, bool) or not isinstance(volume, int) or not 0 <= volume <= VOLUME_MAX:
        raise CannotExpress(f"volume is a whole number 0..{VOLUME_MAX}; got {volume!r}")
    _rpc(w, "write", address, "setAudioVolume", [{"target": SPEAKER, "volume": str(volume)}],
         psk=psk, service="audio")
    return {"sent": f"setAudioVolume {volume}", "volume": volume}


def set_mute(w, address, psk, muted):
    """Mute on or off. The ack carries no state, so the door reads back."""
    import ownership
    ownership.assert_may_write(f"sony: set_mute muted={muted} at {address}")
    if not isinstance(muted, bool):
        raise CannotExpress(f"muted is true or false; got {muted!r}")
    _rpc(w, "write", address, "setAudioMute", [{"status": muted}], psk=psk, service="audio")
    return {"sent": f"setAudioMute {str(muted).lower()}"}


def set_input(w, address, psk, input):
    """One HDMI input, by setPlayContent on its uri. The ack carries no state, so the door reads back."""
    import ownership
    ownership.assert_may_write(f"sony: set_input input={input} at {address}")
    if input not in INPUTS:
        raise CannotExpress(f"input is one of {', '.join(INPUTS)}; got {input!r}")
    uri = f"extInput:hdmi?port={INPUTS[input]}"
    _rpc(w, "write", address, "setPlayContent", [{"uri": uri}], psk=psk, service="avContent")
    return {"sent": f"setPlayContent {uri}"}
