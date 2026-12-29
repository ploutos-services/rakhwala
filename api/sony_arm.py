"""The arm of the Sony driver: a verb of the register to one call of `sony.py`, and its refusals to the door's names."""
import typing

import refusals
import seam
import sony


def arm(verb: str, address: str, values: dict[str, typing.Any], **_: object) -> tuple[int, dict[str, typing.Any]]:
    """Sony BRAVIA sets over Sony IP control. The set's
    pre-shared key travels in a header; the wire substitutes it in every refusal and recording. An
    act is the write and the door's read-back: the ack carries no state."""
    psk = values["psk"]
    w = seam._held_or_new("http-sony", values)
    w.secrets.add(psk, "{psk}")
    with seam.named({sony.CannotExpress: "out-of-range",
                     sony.Declined: "device-declined",
                     sony.WireError: "unreachable"}):
        if verb == "read":
            return 200, sony.read(w, address, psk)
        if verb == "set_on":
            return 200, sony.set_on(w, address, psk, bool(values["on"]))
        if verb == "set_volume":
            return 200, sony.set_volume(w, address, psk, values.get("volume"))
        if verb == "set_mute":
            return 200, sony.set_mute(w, address, psk, values.get("muted"))
        if verb == "set_input":
            return 200, sony.set_input(w, address, psk, values.get("input"))
        if verb in sony.VERB_KEYS:
            return 200, sony.remote(w, address, psk, verb)
        if verb == "key":
            return 200, sony.key(w, address, psk, values.get("button"))
        if verb == "select_device":
            return 200, sony.select_device(w, address, psk, values.get("name"))
        if verb == "open_app":
            return 200, sony.open_app(w, address, psk, values.get("app"))
        if verb == "close_apps":
            return 200, sony.close_apps(w, address, psk)
        if verb == "enter_text":
            return 200, sony.enter_text(w, address, psk, values.get("text"))
        if verb == "set_picture":
            return 200, sony.set_picture(w, address, psk, values.get("setting"), values.get("value"))
        if verb == "set_sound":
            return 200, sony.set_sound(w, address, psk, values.get("setting"), values.get("value"))
        if verb == "set_power_saving":
            return 200, sony.set_power_saving(w, address, psk, values.get("mode"))
        if verb == "set_led":
            return 200, sony.set_led(w, address, psk, values.get("on"))
        if verb == "restart":
            return 200, sony.restart(w, address, psk)
        raise refusals.Refused("driver-cannot", f"the sony driver has no wire call for {verb!r}")
