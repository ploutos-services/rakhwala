"""The Hue driver: what a bridge answers, read into the register's words.

The bridge speaks the generic HTTP wire (`wire_http.py`); its calls are rows of the driver table.
This module is the parsing — the members read, a lamp's
state and the write's acceptance — and imports no network client: it is handed the wire.
"""
import json
import typing

import web_address

if typing.TYPE_CHECKING:
    import wire
    import wire_http


BRI_MAX = 254  # the Hue wire's brightness ceiling; the register speaks 0..1
SAT_MAX = 254  # the Hue wire's saturation ceiling; the register speaks 0..1


class Unreachable(Exception):
    """The bridge did not answer, or refused its key."""


class Cannot(Exception):
    """The lamp's own capabilities refuse the command: `reason` is the door's refusal name."""

    def __init__(self, reason: str, detail: str) -> None:
        super().__init__(detail)
        self.reason = reason


def members(w: 'wire_http.HttpWire', address: str, key: str) -> dict[str, dict[str, typing.Any]]:
    """ONE BRIDGE'S MEMBERS READ — its lights and rooms, two requests on the wire.

    A Room is the BRIDGE'S grouping of lights, not a light. Counting rooms as lights overstates
    the lights — the room name is carried
    onto each light instead."""
    w.secrets.add(key, "{key}")
    got = {}
    for path in ("lights", "groups"):
        a = w.send("members", "GET", web_address.url("http", address, "/api/{key}/{path}", key=key, path=path))
        got[path] = a.json(f"the Hue bridge at {address}")
    lights, groups = got["lights"], got["groups"]
    if isinstance(lights, list):  # the bridge's error shape is a list, its data shape is not
        err = (lights[0] or {}).get("error", {}) if lights else {}
        raise Unreachable(
            f"Hue bridge at {address} refused the key: "
            f"{err.get('description') or 'no description'} (type {err.get('type')})")
    room_of = {}
    for g in (groups or {}).values():
        if g.get("type") == "Room":
            for lid in g.get("lights", []):
                room_of[lid] = g.get("name")
    return {"lights": lights, "room_of": room_of}


def state_of(status: int, payload: dict[str, typing.Any]) -> dict[str, typing.Any] | None:
    """One lamp's state from the bridge's answer to `read`, or None when it did not answer."""
    if status != 200 or not isinstance(payload, dict):
        return None
    st = payload.get("state") or {}
    bri = st.get("bri")
    return {
        "on": st.get("on"),
        "brightness": (bri / BRI_MAX) if isinstance(bri, (int, float)) else None,
        # Carried beside the other two on purpose: they are the bridge's memory, and this
        # field is what says whether the memory is also a measurement.
        "reachable": st.get("reachable"),
        # COLOUR, WHERE THE LAMP REPORTS IT. A white-only lamp's state carries none of these and a
        # white-ambiance lamp carries ct and colormode alone, so each is null where it is absent.
        "ct": st.get("ct"),
        "hue": st.get("hue"),
        "sat": (st["sat"] / SAT_MAX) if isinstance(st.get("sat"), (int, float)) else None,
        "colormode": st.get("colormode"),
    }


def lamps_of(value: dict[str, dict[str, typing.Any]]) -> dict[str, int]:
    """The bridge's own reading, counted from its members answer. A lamp it cannot hear keeps its
    last value there, so it is counted apart and never as lit."""
    states = [(light or {}).get("state") or {} for light in value["lights"].values()]
    heard = [s for s in states if s.get("reachable") is not False]
    return {"lamps_on": sum(1 for s in heard if s.get("on")),
            "lamps_unreachable": len(states) - len(heard)}


def lamp_state(value: dict[str, dict[str, dict[str, typing.Any]]], light_id: str | None) -> dict[str, typing.Any] | None:
    """One lamp's state from the members answer, or None when the bridge does not list it."""
    light = value["lights"].get(str(light_id))
    return state_of(200, light) if light else None


def to_wire_brightness(brightness: typing.Any) -> typing.Any:
    """0..1 is the register's language and 1..254 is the wire's; bri=0 is refused by the bridge
    as out of range rather than read as off."""
    return max(1, min(BRI_MAX, round(brightness * BRI_MAX)))


def to_wire_saturation(saturation: float) -> int:
    """0..1 is the register's language and 0..254 is the wire's. The door has refused anything
    outside 0..1 already, so this rounds and never clamps."""
    return round(saturation * SAT_MAX)


def _control(w: 'wire_http.HttpWire', address: str, key: str, light_id: str) -> dict[str, typing.Any]:
    """The lamp's `capabilities.control`, as the bridge states it, read before a colour write."""
    a = w.send("read", "GET", web_address.url("http", address, "/api/{key}/lights/{id}", key=key, id=light_id))
    light = payload_of(a)
    if isinstance(light, list):
        err = (light[0] or {}).get("error", {}) if light else {}
        raise Unreachable(f"Hue bridge at {address} refused the read of light {light_id}: "
                          f"{err.get('description') or 'no description'} (type {err.get('type')})")
    if a.status != 200 or not isinstance(light, dict) or "capabilities" not in light:
        raise Unreachable(f"Hue bridge at {address} answered {a.status} for light {light_id} "
                          f"with no capabilities")
    return (light["capabilities"] or {}).get("control") or {}


def _state_url(address: str, key: str, light_id: str) -> str:
    return web_address.url("http", address, "/api/{key}/lights/{id}/state", key=key, id=light_id)


def set_color_temperature(w: 'wire_http.HttpWire', address: str, key: str, light_id: str, mired: int) -> tuple[int,
                          list[dict[str, typing.Any]]]:
    """The lamp's white, in mired. Refused by the lamp's own capabilities: a lamp whose
    `capabilities.control` has no `ct` cannot change its white, and a mired outside its own
    `ct.min..ct.max` would be clamped by the bridge, which this register never does."""
    import ownership
    ownership.assert_may_write(
        f"hue: set_color_temperature mired={mired} light {light_id} at {address}")
    ct = _control(w, address, key, light_id).get("ct")
    if not isinstance(ct, dict):
        raise Cannot("driver-cannot", f"light {light_id} at {address} states no colour temperature "
                                      f"in its capabilities — it cannot change its white")
    lo, hi = ct.get("min"), ct.get("max")
    if isinstance(lo, int) and isinstance(hi, int) and not lo <= mired <= hi:
        raise Cannot("out-of-range", f"light {light_id} at {address} takes mired {lo}..{hi}, "
                                     f"got {mired}")
    a = w.send("write", "PUT", _state_url(address, key, light_id), json={"ct": mired})
    return a.status, payload_of(a)


def set_color(w: 'wire_http.HttpWire', address: str, key: str, light_id: str, hue: int, sat: float) -> tuple[int,
              list[dict[str, typing.Any]]]:
    """The lamp's colour: `hue` 0..65535 and `sat` on the wire's 0..254. Refused by the lamp's own
    capabilities: a lamp whose `capabilities.control` states no colour gamut has no colour."""
    import ownership
    ownership.assert_may_write(f"hue: set_color hue={hue} sat={sat} light {light_id} at {address}")
    control = _control(w, address, key, light_id)
    if not control.get("colorgamuttype"):
        raise Cannot("driver-cannot", f"light {light_id} at {address} states no colour gamut in "
                                      f"its capabilities — it has no colour")
    a = w.send("write", "PUT", _state_url(address, key, light_id), json={"hue": hue, "sat": sat})
    return a.status, payload_of(a)


def lights_off(w: 'wire_http.HttpWire', address: str, key: str) -> tuple[int, list[dict[str, typing.Any]]]:
    """Every lamp of the bridge off, by its group 0: everything it holds. A plug is held too, so a
    bridge with one is refused by name and nothing is sent."""
    import ownership
    ownership.assert_may_write(f"hue: lights_off, every lamp of {address}")
    a = w.send("read", "GET", web_address.url("http", address, "/api/{key}/lights", key=key))
    lights = payload_of(a)
    if a.status != 200 or not isinstance(lights, dict):
        raise Unreachable(f"Hue bridge at {address} answered {a.status} with no list of its lamps")
    others = sorted(str(v.get("name")) for v in lights.values()
                    if "light" not in str(v.get("type")).lower())
    if others:
        raise Cannot("driver-cannot", f"the bridge at {address} also holds {', '.join(others)}, "
                                      f"not a lamp, and its group of everything would switch it off")
    a = w.send("write", "PUT", web_address.url("http", address, "/api/{key}/groups/0/action", key=key), json={"on": False})
    return a.status, payload_of(a)


def alert(w: 'wire_http.HttpWire', address: str, key: str, light_id: str) -> tuple[int, list[dict[str, typing.Any]]]:
    """One breathe cycle: the lamp says where it is. Nothing is left changed, so nothing verifies."""
    import ownership
    ownership.assert_may_write(f"hue: alert light {light_id} at {address}")
    a = w.send("write", "PUT", _state_url(address, key, light_id), json={"alert": "select"})
    return a.status, payload_of(a)


def accepted(status: int, payload: typing.Any) -> tuple[bool, str | None]:
    """Hue answers a refusal with HTTP 200 and a list carrying {"error": {...}} — the same lie as
    PowerView's err 209 in a different costume. Reading the status alone would report
    "unauthorised user" as done."""
    if isinstance(payload, list):
        for item in payload:
            err = (item or {}).get("error")
            if err:
                return False, (f"error {err.get('type')}: {err.get('description')}"
                               f"{' at ' + err['address'] if err.get('address') else ''}")
        return status == 200, None
    return 200 <= status < 300, None


def payload_of(answer: 'wire.Answer') -> typing.Any:
    """The generic wire's answer as the door reads it: the body's JSON, or its text named."""
    try:
        return json.loads(answer.body) if answer.body else None
    except ValueError:   # no JSON: the text is carried instead
        return {"body": answer.text()[:400]}
