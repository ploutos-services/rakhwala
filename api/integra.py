"""Integra and Onkyo receivers over eISCP, the wire kind `tcp-eiscp`. No credential: whoever is on the LAN
commands the receiver.

THE WIRE, AS TESTED ON A DRX-3.3. Each line is answered with the state that now holds:

    power     PWR01, PWR00     in standby it goes on answering; coming on, it is silent for about 20 s
    volume    MVL<hex>         the receiver's own scale, whose top it states itself; MVLUP, MVLDOWN one step
    mute      AMT01, AMT00
    input     SLI<code>
    mode      LMD<code>        the listening mode
    woofer    SWL<sign><hex>   half decibels
    light     DIM<code>        the front display
    sound     IFAQSTN          input, format, rate and channels coming in; mode and channels going out
    sleep     SLP<hex>         minutes; SLPOFF
    menu      OSD<key>         N/A where no screen is lit

`N/A` IS ITS REFUSAL, and it keeps the state it had; to a question it means there is none now (no listening mode
while no sound arrives). SILENCE is a value it does not know, or a receiver still
waking.
"""
import re
import typing

import ownership
import refusals
import seam

if typing.TYPE_CHECKING:
    import wire_tcp_eiscp


PORT = 60128

INPUTS = {"bd-dvd": "10", "game": "02", "cbl-sat": "01", "strm-box": "11", "pc": "05", "aux": "03", "cd": "23",
          "tv": "12", "phono": "22", "am": "25", "fm": "24", "net": "2B", "bluetooth": "2E"}
SOUND_MODES = {"direct": "01", "stereo": "00", "all-channel-stereo": "0C", "dolby-surround": "80"}
LIGHTS = {"bright": "00", "dim": "01"}
KEYS = {"menu": "MENU", "home": "HOME", "quick": "QUICK", "up": "UP", "down": "DOWN", "left": "LEFT",
        "right": "RIGHT", "enter": "ENTER", "exit": "EXIT"}
SLEEP_MAX = 90
WOOFER_DB = 15

_INPUT_NAMES = {v: k for k, v in INPUTS.items()}
_MODE_NAMES = {v: k for k, v in SOUND_MODES.items()}
_VOLMAX = re.compile(r'<zone id="1"[^>]*\bvolmax="(\d+)"')
_MODEL = re.compile(r"<model>([^<]+)</model>")
READS = ("PWRQSTN", "MVLQSTN", "AMTQSTN", "SLIQSTN", "LMDQSTN", "IFAQSTN", "NRIQSTN")


class WireError(Exception):
    """The receiver did not answer, or answered something this driver cannot read."""


class Declined(WireError):
    """The receiver answered and did not take the command."""


class CannotExpress(Exception):
    """A value this receiver will not take: refused, never clamped."""


def _hex(what: str, value: str) -> int:
    try:
        return int(value, 16)
    except (TypeError, ValueError):
        raise WireError(f"the receiver's {what} reads {value!r}, not a number") from None


def _limits(info: str | None) -> tuple[str | None, int | None]:
    """(model, highest volume) as the receiver states them, None for what it does not state."""
    model, top = _MODEL.search(info or ""), _VOLMAX.search(info or "")
    return model and model.group(1), top and int(top.group(1))


def _sound(info: str | None) -> tuple[str | None, str | None]:
    """(what comes in, what goes out) in the receiver's own words, None for a side it leaves empty."""
    parts = [p.strip() for p in (info or "").split(",")] + [""] * 6
    return " ".join(filter(None, parts[1:4])) or None, " ".join(filter(None, parts[4:6])) or None


def read(w: 'wire_tcp_eiscp.EiscpWire', address: str) -> dict[str, typing.Any]:
    got = {k: None if v == "N/A" else v for k, v in w.ask("read", address, READS).items()}
    if got["PWRQSTN"] not in ("00", "01"):
        raise WireError(f"the receiver at {address} does not say whether it is on "
                        f"({got['PWRQSTN']!r}); it is silent for about 20 s while it comes on")
    model, top = _limits(got["NRIQSTN"])
    sound_in, sound_out = _sound(got["IFAQSTN"])
    source, mode = got["SLIQSTN"], got["LMDQSTN"]
    if got["MVLQSTN"] is None:
        raise WireError(f"the receiver at {address} did not answer for its volume")
    return {"on": got["PWRQSTN"] == "01",
            "volume": _hex("volume", got["MVLQSTN"]),
            "volume_max": top,
            "muted": {"01": True, "00": False}.get(got["AMTQSTN"] or ""),
            "input": _INPUT_NAMES.get((source or "").upper(), source),
            "sound_mode": _MODE_NAMES.get((mode or "").upper(), mode),
            "sound_in": sound_in,
            "sound_out": sound_out,
            "model": model}


def _tell(w: 'wire_tcp_eiscp.EiscpWire', address: str, line: str) -> str:
    """One command and the receiver's answer to it."""
    answer = w.ask("write", address, (line,))[line]
    if answer is None:
        raise Declined(f"the receiver at {address} did not answer {line}: it does not know it, or it is still "
                       f"coming on")
    if answer.upper() == "N/A":
        raise Declined(f"the receiver at {address} refused {line} (N/A) as it stands")
    return answer


def _held(w: 'wire_tcp_eiscp.EiscpWire', address: str, line: str, want: str) -> str:
    """A setting the type reads nowhere: the receiver's own answer is the read-back."""
    answer = _tell(w, address, line)
    if answer.upper() != want.upper():
        raise Declined(f"the receiver at {address} was told {line} and holds {answer}")
    return answer


def _choice(what: str, value: str | None, choices: dict[str, str]) -> str:
    if value not in choices:
        raise CannotExpress(f"{what} {value!r} is not one of " + ", ".join(choices))
    return choices[value]


def _whole(what: str, value: object, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise CannotExpress(f"{what} is a whole number from {low} to {high}, not {value!r}")
    return value


def _flag(what: str, value: bool | str | None) -> bool:
    if not isinstance(value, bool):
        raise CannotExpress(f"{what} is true or false, not {value!r}")
    return value


def set_on(w: 'wire_tcp_eiscp.EiscpWire', address: str, on: bool) -> dict[str, bool]:
    ownership.assert_may_write("integra.set_on")
    line = "PWR01" if _flag("on", on) else "PWR00"
    _tell(w, address, line)
    return {"on": on}


def set_volume(w: 'wire_tcp_eiscp.EiscpWire', address: str, volume: bool | float | None) -> dict[str, typing.Any]:
    ownership.assert_may_write("integra.set_volume")
    _whole("volume", volume, 0, 0xFF)
    _model, top = _limits(w.ask("read", address, ("NRIQSTN",))["NRIQSTN"])
    if top is None:
        raise WireError(f"the receiver at {address} did not state its highest volume, so none was sent")
    _whole("volume", volume, 0, top)
    _tell(w, address, f"MVL{volume:02X}")
    return {"volume": volume}


def step_volume(w: 'wire_tcp_eiscp.EiscpWire', address: str, up: bool) -> dict[str, int]:
    ownership.assert_may_write("integra.step_volume")
    return {"volume": _hex("volume", _tell(w, address, "MVLUP" if up else "MVLDOWN"))}


def set_mute(w: 'wire_tcp_eiscp.EiscpWire', address: str, muted: bool | str | None) -> dict[str, typing.Any]:
    ownership.assert_may_write("integra.set_mute")
    _tell(w, address, "AMT01" if _flag("muted", muted) else "AMT00")
    return {"muted": muted}


def set_input(w: 'wire_tcp_eiscp.EiscpWire', address: str, input: str | None) -> dict[str, typing.Any]:
    ownership.assert_may_write("integra.set_input")
    _tell(w, address, "SLI" + _choice("input", input, INPUTS))
    return {"input": input}


def set_sound_mode(w: 'wire_tcp_eiscp.EiscpWire', address: str, mode: str | None) -> dict[str, typing.Any]:
    ownership.assert_may_write("integra.set_sound_mode")
    _tell(w, address, "LMD" + _choice("sound mode", mode, SOUND_MODES))
    return {"sound_mode": mode}


def set_subwoofer(w: 'wire_tcp_eiscp.EiscpWire', address: str, level: float | None) -> dict[str, typing.Any]:
    """The subwoofer's level in decibels, by the half."""
    ownership.assert_may_write("integra.set_subwoofer")
    if isinstance(level, bool) or not isinstance(level, (int, float)) or level * 2 != int(level * 2) \
            or abs(level) > WOOFER_DB:
        raise CannotExpress(f"the subwoofer's level is -{WOOFER_DB} to {WOOFER_DB} dB by the half, not {level!r}")
    half = int(level * 2)
    code = "00" if half == 0 else f"{'+' if half > 0 else '-'}{abs(half):02X}"
    _held(w, address, "SWL" + code, code)
    return {"subwoofer": level}


def set_display_light(w: 'wire_tcp_eiscp.EiscpWire', address: str, light: str | None) -> dict[str, typing.Any]:
    ownership.assert_may_write("integra.set_display_light")
    code = _choice("display light", light, LIGHTS)
    _held(w, address, "DIM" + code, code)
    return {"display_light": light}


def set_sleep(w: 'wire_tcp_eiscp.EiscpWire', address: str, minutes: int | None) -> dict[str, typing.Any]:
    """The receiver switches itself off after the minutes; 0 cancels it."""
    ownership.assert_may_write("integra.set_sleep")
    _whole("minutes", minutes, 0, SLEEP_MAX)
    code = f"{minutes:02X}" if minutes else "OFF"
    _held(w, address, "SLP" + code, code)
    return {"sleep_minutes": minutes}


def key(w: 'wire_tcp_eiscp.EiscpWire', address: str, button: str | None) -> dict[str, typing.Any]:
    """One key of the remote's menu. Its answer is `N/A` or nothing, so silence is not a refusal here."""
    ownership.assert_may_write("integra.key")
    line = "OSD" + _choice("key", button, KEYS)
    answer = w.ask("write", address, (line,))[line]
    if (answer or "").upper() == "N/A":
        raise Declined(f"the receiver at {address} refused {line} (N/A) as it stands")
    return {"key": button}


def arm(verb: str, address: str, values: dict[str, typing.Any], **_: object) -> tuple[int, dict[str, typing.Any]]:
    """Integra and Onkyo receivers over eISCP. No credential exists: the receiver commands for the LAN."""
    w = seam._held_or_new("tcp-eiscp", values)
    with seam.named({CannotExpress: "out-of-range",
                     Declined: "device-declined",
                     WireError: "unreachable"}):
        if verb == "read":
            return 200, read(w, address)
        if verb == "set_on":
            return 200, set_on(w, address, bool(values["on"]))
        if verb == "set_volume":
            return 200, set_volume(w, address, values.get("volume"))
        if verb in ("volume_up", "volume_down"):
            return 200, step_volume(w, address, verb == "volume_up")
        if verb == "set_mute":
            return 200, set_mute(w, address, values.get("muted"))
        if verb == "set_input":
            return 200, set_input(w, address, values.get("input"))
        if verb == "set_sound_mode":
            return 200, set_sound_mode(w, address, values.get("mode"))
        if verb == "set_subwoofer":
            return 200, set_subwoofer(w, address, values.get("level"))
        if verb == "set_display_light":
            return 200, set_display_light(w, address, values.get("light"))
        if verb == "set_sleep":
            return 200, set_sleep(w, address, values.get("minutes"))
        if verb == "key":
            return 200, key(w, address, values.get("button"))
        raise refusals.Refused("driver-cannot", f"the integra driver has no wire call for {verb!r}")
