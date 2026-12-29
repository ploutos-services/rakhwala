"""The Pentair EasyTouch pool controller, over ScreenLogic — a BINARY protocol on port 80.

THIS IS NOT A WEB SERVER AND CURL PROVES NOTHING AGAINST IT. Port 80 on the ScreenLogic
adapter (a Digi/XBee module, OUI 00:13:A2) carries Pentair's own length-prefixed message
protocol; an HTTP request to it hangs until the timeout. Every other driver in this estate
speaks HTTP, telnet or a vendor's UDP envelope, and this one is the first that had to be
implemented from the wire up. So the layout below is not documentation of a library — each
offset was decoded against bytes this adapter actually sends, and the two
structures that matter land on the LAST byte of their message (292 of 292 for the status,
124 of 124 for the pump). An offset table that consumes the whole message is the strongest
evidence available that it is the right table.

THE EXCHANGE, in order, and every step is required:

    TCP connect to :80
    send  b"CONNECTSERVERHOST\\r\\n\\r\\n"   the literal preamble; nothing answers without it
    send  msgCode 14, empty                ChallengeQuery
    recv  msgCode 15                       the adapter's own MAC as a length-prefixed string
    send  msgCode 27, the login block      LocalLogin
    recv  msgCode 28                       16 zero bytes; that IS the success reply
    then  12532 -> 12533  controller config (circuit ids and their NAMES)
          12526 -> 12527  pool status       (temperatures, bodies, circuit states)
          12584 -> 12585  pump status       (watts, rpm, gpm)

Framing is `<HHI`: sender, message code, payload length — little-endian, then the payload.
Strings are a 4-byte length, the bytes, then null padding to a 4-byte boundary.

THERE IS NO CREDENTIAL AND THE LOGIN IS THEATRE. The password field is sixteen bytes and a
LOCAL connection is not checked against it — sixteen '0' characters authenticate, which is
what every ScreenLogic client on the LAN sends. So this driver holds no secret and its route
carries `auth: none`, like the Tesla Wall Connector and the BluOS players. A route claiming a
credential here would be inventing one. What that also means: anything on the device LAN
can command this controller, which is a property of Pentair's design and is recorded rather
than worked around (the device LAN is treated as trusted).

THE WRITES allow every operation the controller offers. Each is one message on the held
connection, in screenlogicpy's shape (requests/button.py, heat.py, lights.py): ButtonPress 12530
(`set_circuit`), SetHeatTemp 12528 (`set_heat_temp`), SetHeatMode 12538 (`set_heat_mode`) and
the colour-light command 12556 (`set_color_lights`); each answers its code + 1 with an empty body.
Whether a command is sent, and by whom, is the caller's decision. The three that have a field to
read back read the status once after the write and return what it says.

TWO FIELDS THAT LIE, both measured here rather than inherited from anyone's documentation:

  * THE PUMP'S OWN `state` FLIPS BETWEEN 1 AND -1 WITH THE PUMP STOPPED. Three reads three
    seconds apart return -1, -1, 1 while watts and rpm are 0 throughout and
    the Pool circuit was off. So `state` cannot answer "is the pump running". `running` is
    derived from watts and rpm, which are unambiguous, and the raw value is kept beside it so
    a reader can disagree. This is the estate's fifth field of this kind, after BluOS's
    `state: stream` on a silent input and Tesla's `vehicle_connected`.

  * pH AND ORP READ 0.0 AND 0 WHEN NO CHEMISTRY CONTROLLER IS FITTED. A pH of 0.0 is not a
    measurement of anything — it is the absence of an IntelliChem, and reporting it as a
    number would put a strong acid in the pool on a dashboard. Both are nulled unless they
    are in range. Salt is reported: the raw field scales by 50, and a value in the
    thousands is a working salt cell rather than a sentinel.

WHAT IS NOT KNOWN, said plainly: whether a body's temperature is live or last-known while its
pump is stopped. The sensor sits in the plumbing, so a stopped pump plausibly leaves the last
circulated reading standing — proving that needs the pump RUN. The pump's state is returned in
the same document for exactly this reason: a reader can see that the water was not moving when
the number was taken.
"""

import struct
import typing

import refusals
import seam
import wire

import fault_log

if typing.TYPE_CHECKING:
    import wire_tcp_screenlogic

went_on_logger = fault_log.went_on_logger


CONFIG, CONFIG_REPLY = 12532, 12533
STATUS, STATUS_REPLY = 12526, 12527
PUMP, PUMP_REPLY = 12584, 12585
VERSION, VERSION_REPLY = 8120, 8121
# The writes (screenlogicpy const/msg.py CODE): each answers its code + 1, empty.
BUTTON_PRESS = 12530
SET_HEAT_TEMP = 12528
SET_HEAT_MODE = 12538
LIGHT_COMMAND = 12556

# Pentair's published heat table, the same as screenlogicpy's HEAT_MODE. Only 0 and 3 have ever
# been seen here, and a heater has never been run by this driver. The raw number is always
# returned beside the label so nothing downstream depends on this mapping being right.
HEAT = {0: "off", 1: "solar", 2: "solar preferred", 3: "heater", 4: "unchanged"}
# The modes a caller may SET: 4, "don't change", is a no-op the wire allows and the register
# does not offer.
HEAT_SET = {v: k for k, v in HEAT.items() if k != 4}

BODY = {0: "pool", 1: "spa"}
BODY_ID = {v: k for k, v in BODY.items()}

# The colour-light commands, screenlogicpy device_const/system.py COLOR_MODE, 0..21.
COLOR = ("all off", "all on", "color set", "color sync", "color swim", "party", "romance",
         "caribbean", "american", "sunset", "royal", "save", "recall", "blue", "green", "red",
         "white", "magenta", "thumper", "next mode", "reset", "hold")


class WireError(Exception):
    """The controller did not answer, or answered something this driver cannot parse."""


class CannotExpress(Exception):
    """A verb the ScreenLogic protocol has no message for, or a value it cannot hold."""


# ----------------------------------------------------------------- the wire, byte by byte


def _int(buf: bytes, off: int) -> tuple[int, int]:
    """Signed on purpose: the pump's own state field returns -1 and unpacking it unsigned
    would report 4294967295, which reads like a plausible counter rather than a flag.

    A SHORT MESSAGE IS A WireError, NOT A struct.error. The arm catches this
    module's own two exceptions and turns them into named refusals; a struct.error would walk
    straight past both and reach the caller as a 500 with a traceback about buffer sizes,
    which says nothing about a pool. Found by truncating a fixture rather than by reading it.
    """
    if off + 4 > len(buf):
        raise WireError(f"the message ended at {len(buf)} bytes with four more wanted at "
                        f"{off} — it is shorter than the structure it claims to be")
    return struct.unpack_from("<i", buf, off)[0], off + 4


def _byte(buf: bytes, off: int) -> tuple[int, int]:
    if off >= len(buf):
        raise WireError(f"the message ended at {len(buf)} bytes with one more wanted at {off}")
    return buf[off], off + 1


def _text(buf: bytes, off: int) -> tuple[str, int]:
    n, off = _int(buf, off)
    if n < 0 or off + n > len(buf):
        raise WireError(f"a string at offset {off} claims {n} bytes and the message holds "
                        f"{len(buf) - off}")
    return buf[off:off + n].decode(errors="replace"), off + n + ((-n) % 4)


# ------------------------------------------------------------------- the three structures


def _circuits(buf: bytes) -> dict[int, str]:
    """Controller config -> {circuit id: name}. Only the head of the message is read.

    The tail carries the colour table, the pump circuit map and the interface flags, and this
    driver stops at the circuit list rather than decoding 216 further bytes it has no use
    for: an offset nobody reads is an offset nobody notices going wrong.
    """
    off = 4                                  # controllerID
    off += 4                                 # two bodies' min/max setpoint, a byte each
    off += 4                                 # degC, controllerType, hwType, controllerData
    off += 4                                 # equipFlags
    _, off = _text(buf, off)                 # the generic circuit name
    count, off = _int(buf, off)
    names = {}
    for _ in range(count):
        cid, off = _int(buf, off)
        name, off = _text(buf, off)
        off += 8                             # nameIndex, function, interface, flags,
                                             # colourSet, colourPos, colourStagger, deviceId
        off += 4                             # defaultRuntime (short) + two reserved bytes
        names[cid] = name
    return names


def _status(buf: bytes) -> dict[str, typing.Any]:
    """Pool status -> the numbers. Ends on the last byte of the message; see the docstring."""
    ok, off = _int(buf, 0)
    freeze, off = _byte(buf, off)
    off += 4                                 # remotes, poolDelay, spaDelay, cleanerDelay
    off += 3                                 # three bytes Pentair does not populate
    air, off = _int(buf, off)
    count, off = _int(buf, off)
    bodies = {}
    for _ in range(min(count, 2)):
        kind, off = _int(buf, off)
        temp, off = _int(buf, off)
        heat_status, off = _int(buf, off)
        set_point, off = _int(buf, off)
        cool_point, off = _int(buf, off)
        heat_mode, off = _int(buf, off)
        bodies[BODY.get(kind, f"body {kind}")] = {
            "temperature_f": temp,
            "setpoint_f": set_point,
            "cool_setpoint_f": cool_point,
            "heating": heat_status != 0,
            "heat_status": HEAT.get(heat_status, f"unknown ({heat_status})"),
            "heat_status_raw": heat_status,
            "heat_mode": HEAT.get(heat_mode, f"unknown ({heat_mode})"),
            "heat_mode_raw": heat_mode,
        }
    count, off = _int(buf, off)
    circuits = []
    for _ in range(count):
        cid, off = _int(buf, off)
        state, off = _int(buf, off)
        off += 4                             # colourSet, colourPos, colourStagger, delay
        circuits.append({"id": cid, "on": bool(state), "state_raw": state})
    ph, off = _int(buf, off)
    orp, off = _int(buf, off)
    saturation, off = _int(buf, off)
    salt, off = _int(buf, off)
    off += 8                                 # pH and ORP tank levels — no tanks fitted here
    alarm, off = _int(buf, off)
    if off != len(buf):
        # Loud rather than silent: a controller with different equipment could carry a longer
        # record, and a parse that quietly stopped early would serve half a document as a
        # whole one. This is the check that makes the offsets above evidence.
        raise WireError(f"the status message decoded to {off} bytes of {len(buf)} — the "
                        f"layout does not match this controller and the numbers above it "
                        f"cannot be trusted")
    return {
        "ok": ok,
        "freeze_protection": bool(freeze),
        "air_temperature_f": air,
        "bodies": bodies,
        "circuits": circuits,
        # See the docstring: 0.0 pH and 0 ORP are an ABSENT IntelliChem, not a reading.
        "ph": (ph / 100) if 0 < ph < 1400 else None,
        "orp": orp or None,
        "saturation_index": (saturation / 100) if saturation else None,
        "salt_ppm": salt * 50 or None,
        "alarm": bool(alarm),
    }


def _pump(buf: bytes) -> dict[str, typing.Any]:
    """Pump status -> watts, rpm, gpm and the flag that lies. Ends on the last byte."""
    kind, off = _int(buf, 0)
    state, off = _int(buf, off)
    watts, off = _int(buf, off)
    rpm, off = _int(buf, off)
    off += 4                                 # unknown, 0 here
    # WHICH of these two words is GPM is NOT settled: with the pump stopped both read 0 and
    # nothing distinguishes them. The header is seven words — the preset triples align at 28
    # and the message ends exactly on 124, which proves the SIZE and not this label. It will
    # be settled the first time the pump runs, and until then gpm is a best reading rather
    # than a measured one.
    gpm, off = _int(buf, off)
    off += 4                                 # unknown, 255 here
    presets = []
    for _ in range(8):
        device, off = _int(buf, off)
        set_point, off = _int(buf, off)
        is_rpm, off = _int(buf, off)
        if device:
            presets.append({"circuit_device_id": device, "setpoint": set_point,
                            "unit": "rpm" if is_rpm else "gpm"})
    if off != len(buf):
        raise WireError(f"the pump message decoded to {off} bytes of {len(buf)}")
    return {
        # DERIVED, and the raw flag is right beside it. See the module docstring: `state`
        # read -1, -1 and then 1 in nine seconds with the pump stopped.
        "running": bool(watts or rpm),
        "state_raw": state,
        "watts": watts,
        "rpm": rpm,
        "gpm": gpm,
        "type": kind,
        "presets": presets,
    }


# ------------------------------------------------------------------------------ the door

def read_on(s: 'wire_tcp_screenlogic.Session') -> dict[str, typing.Any]:
    """The controller's state, in the fields the register's type declares, on the held ScreenLogic
    connection `s` its wire (`wire_tcp_screenlogic.py`) opened.

    One connection carries all three queries. The circuit NAMES come from the controller's
    own configuration rather than from this register — a circuit renamed at the wall panel
    changes here on the next read, and a name typed into a data file would not.
    """
    names = _circuits(s.ask(CONFIG, struct.pack("<II", 0, 0), CONFIG_REPLY))
    state = _status(s.ask(STATUS, struct.pack("<I", 0), STATUS_REPLY))
    try:
        pump = _pump(s.ask(PUMP, struct.pack("<II", 0, 0), PUMP_REPLY))
    except s.Refused:
        # A controller with no variable-speed pump refuses index 0. That is an absence,
        # not a failure, and null says so where an empty dict would look like a reading.
        pump = None

    for circuit in state["circuits"]:
        circuit["name"] = names.get(circuit["id"])
    pool = state["bodies"].get("pool") or {}
    spa = state["bodies"].get("spa") or {}
    return {
        "pool_temperature_f": pool.get("temperature_f"),
        "spa_temperature_f": spa.get("temperature_f"),
        "air_temperature_f": state["air_temperature_f"],
        "pool_setpoint_f": pool.get("setpoint_f"),
        "spa_setpoint_f": spa.get("setpoint_f"),
        "heating": bool(pool.get("heating") or spa.get("heating")),
        "pump_running": (pump or {}).get("running"),
        "pump_watts": (pump or {}).get("watts"),
        "pump_rpm": (pump or {}).get("rpm"),
        "circuits": [{"name": c["name"], "id": c["id"], "on": c["on"]}
                     for c in state["circuits"]],
        "circuits_on": [c["name"] or f"circuit {c['id']}"
                        for c in state["circuits"] if c["on"]],
        "salt_ppm": state["salt_ppm"],
        # Both null here and both DECLARED, rather than pH alone: they are one instrument, and
        # a type that carried half the pair would look like a gap the day an IntelliChem is
        # fitted instead of like the absence it is.
        "ph": state["ph"],
        "orp": state["orp"],
        "freeze_protection": state["freeze_protection"],
        "alarm": state["alarm"],
        # The two raw records, kept whole beside the summary. Nothing downstream reads them;
        # they are here so the next person to disagree with a derived field can.
        "bodies": state["bodies"],
        "pump": pump,
        **_version_held(s),
    }


def _version_held(s: 'wire_tcp_screenlogic.Session') -> dict[str, typing.Any]:
    """THE DRIVER CARRIES `model` AND `firmware`, so the read serves them, as the identity verb
    does: the adapter's model IS its firmware text, the only identity its wire gives
    (`pentair.arm`). The version does not change while the connection is held, so it is asked
    once per held connection. A version the controller does not answer leaves both null for
    this read; the next read asks again."""
    held = getattr(s, "_pentair_version", None)
    if held is None:
        try:
            text = version_on(s).get("firmware")
        except (WireError, s.Refused, wire.Unanswered):
            went_on_logger.exception("pentair: firmware")
            return {"model": None, "firmware": None}
        held = {"model": text, "firmware": text}
        s._pentair_version = held
    return held


def version_on(s: 'wire_tcp_screenlogic.Session') -> dict[str, str | None]:
    """Firmware, on connection `s` — the held one, in the owner."""
    text, _ = _text(s.ask(VERSION, struct.pack("<I", 0), VERSION_REPLY), 0)
    return {"firmware": text, "adapter_mac": s.mac}


# ------------------------------------------------------------------------------ the writes


def _ranges(buf: bytes) -> dict[str, tuple[int, int]]:
    """Controller config -> {body: (min F, max F)}: the four bytes after controllerID, a min and
    a max per body (screenlogicpy requests/config.py). This controller says 40..104 for both."""
    if len(buf) < 8:
        raise WireError(f"the config message ended at {len(buf)} bytes, before the set-point "
                        f"ranges at 4..7")
    return {"pool": (buf[4], buf[5]), "spa": (buf[6], buf[7])}


def _send(s: 'wire_tcp_screenlogic.Session', code: int, payload: bytes, what: str) -> None:
    """One write message; its reply is code + 1 with an empty body (screenlogicpy)."""
    got = s.ask(code, payload, code + 1)
    if got:
        raise WireError(f"{what}: the controller answered {code + 1} with {len(got)} bytes "
                        f"where it answers an empty body")


def _body(body: str) -> int:
    if body not in BODY_ID:
        raise CannotExpress(f"body {body!r} is not one this controller has; it has "
                            + ", ".join(BODY_ID))
    return BODY_ID[body]


def set_circuit(s: 'wire_tcp_screenlogic.Session', circuit: str, on: bool) -> dict[str, typing.Any]:
    """Switch one circuit, named as the controller names it (its own config, 12532). Pool and
    Spa start the pump."""
    import ownership
    ownership.assert_may_write(f"pentair: set_circuit {circuit!r} {bool(on)}")
    names = _circuits(s.ask(CONFIG, struct.pack("<II", 0, 0), CONFIG_REPLY))
    ids = [cid for cid, name in names.items() if name == circuit]
    if len(ids) != 1:
        raise CannotExpress(f"circuit {circuit!r} is not one the controller names; it names "
                            + ", ".join(names.values()))
    _send(s, BUTTON_PRESS, struct.pack("<III", 0, ids[0], 1 if on else 0), "set_circuit")
    state = _status(s.ask(STATUS, struct.pack("<I", 0), STATUS_REPLY))
    now = next((c["on"] for c in state["circuits"] if c["id"] == ids[0]), None)
    return {"sent": "set_circuit", "circuit": circuit, "id": ids[0], "on": bool(on),
            "reads": now}


def set_heat_temp(s: 'wire_tcp_screenlogic.Session', body: str, temperature_f: int) -> dict[str, typing.Any]:
    """A body's heat set point, within the range the controller's own config gives that body."""
    import ownership
    ownership.assert_may_write(f"pentair: set_heat_temp {body} {temperature_f}")
    index = _body(body)
    lo, hi = _ranges(s.ask(CONFIG, struct.pack("<II", 0, 0), CONFIG_REPLY))[body]
    temp = int(temperature_f)
    if not lo <= temp <= hi:
        raise CannotExpress(f"the {body} set point must be within {lo}..{hi} F (the "
                            f"controller's own config), got {temperature_f}")
    _send(s, SET_HEAT_TEMP, struct.pack("<III", 0, index, temp), "set_heat_temp")
    state = _status(s.ask(STATUS, struct.pack("<I", 0), STATUS_REPLY))
    return {"sent": "set_heat_temp", "body": body, "temperature_f": temp,
            "reads": (state["bodies"].get(body) or {}).get("setpoint_f")}


def set_heat_mode(s: 'wire_tcp_screenlogic.Session', body: str, mode: str) -> dict[str, str | None]:
    """A body's heat mode: off, solar, solar preferred or heater."""
    import ownership
    ownership.assert_may_write(f"pentair: set_heat_mode {body} {mode}")
    index = _body(body)
    if mode not in HEAT_SET:
        raise CannotExpress(f"heat mode {mode!r} is not one this driver sends; it sends "
                            + ", ".join(HEAT_SET))
    _send(s, SET_HEAT_MODE, struct.pack("<III", 0, index, HEAT_SET[mode]), "set_heat_mode")
    state = _status(s.ask(STATUS, struct.pack("<I", 0), STATUS_REPLY))
    return {"sent": "set_heat_mode", "body": body, "mode": mode,
            "reads": (state["bodies"].get(body) or {}).get("heat_mode")}


def set_color_lights(s: 'wire_tcp_screenlogic.Session', mode: str) -> dict[str, str]:
    """The colour-light command to every colour-capable light. Nothing reads it back: the
    controller pushes its progress (12504) to a connection that asked for it, and this driver
    does not subscribe."""
    import ownership
    ownership.assert_may_write(f"pentair: set_color_lights {mode}")
    if mode not in COLOR:
        raise CannotExpress(f"light command {mode!r} is not one the controller takes; it takes "
                            + ", ".join(COLOR))
    _send(s, LIGHT_COMMAND, struct.pack("<II", 0, COLOR.index(mode)), "set_color_lights")
    return {"sent": "set_color_lights", "mode": mode}


def arm(verb: str, address: str, values: dict[str, typing.Any], **_: object) -> tuple[int, dict[str, typing.Any]]:
    """The pool controller's ScreenLogic protocol — the first BINARY transport in this door.

    No credential is fetched and none exists: the sixteen-byte password field is not checked
    on a local connection; see api/pentair.py. A write with a field to read
    back returns what the status read after it says, as `reads`.
    """
    if verb not in ("read", "identity", "set_circuit", "set_heat_temp", "set_heat_mode",
                    "set_color_lights"):
        raise refusals.Refused("driver-cannot",
                               f"the pentair driver has no wire call for {verb!r}")
    held = values.get("session")
    s = held if held is not None else seam._wire_module("tcp-screenlogic").connect(
        address, getattr(seam._SESSION, "recorder", None))
    try:
        if verb == "read":
            return 200, read_on(s)
        if verb == "identity":
            # THE ADAPTER'S VERSION RIDES THE HELD CONNECTION: the reach stays
            # the single connection.
            v = version_on(s)
            return 200, {
                # The adapter's model IS its firmware text — the only identity its wire gives.
                "model": v.get("firmware"), "serial": None, "firmware": v.get("firmware"),
                "source": f"ScreenLogic version at {address}",
                "serial_note": "the ScreenLogic adapter answers with firmware and its own MAC; "
                               "it carries no serial on the wire."}
        if verb == "set_circuit":
            return 200, set_circuit(s, values["circuit"], bool(values["on"]))
        if verb == "set_heat_temp":
            return 200, set_heat_temp(s, values["body"], values["temperature_f"])
        if verb == "set_heat_mode":
            return 200, set_heat_mode(s, values["body"], values["mode"])
        return 200, set_color_lights(s, values["mode"])
    except CannotExpress as e:
        raise refusals.Refused("out-of-range", str(e)) from e
    except s.Refused as e:
        if verb in seam.READ_VERBS:
            raise
        # The controller's bad-parameter answer to a write: it declined what was sent.
        raise refusals.Refused("device-declined", str(e)) from e
    except WireError as e:
        raise refusals.Refused("unreachable", str(e)) from e
    except wire.WireFailure as e:
        raise seam._refuse(e) from e
    finally:
        if held is None:
            s.close()


def sign_in(values: dict[str, typing.Any]) -> 'wire_tcp_screenlogic.Session':
    return seam._wire_module("tcp-screenlogic").connect(values["address"],
                                                   getattr(seam._SESSION, "recorder", None))
