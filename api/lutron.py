"""The Lutron RadioRA 2 driver: what the processor answers, in the register's words.

Its state wire is `wire_telnet_lutron.py` (the socket, the login, the recording); its members
read — the integration report — rides the generic HTTP wire, the row's `members_transport`. This
module says what to send and reads what came back, and imports no network client.

WHY THIS FILE EXISTS, like api/gree.py and unlike every other driver

`calls.py` renders a driver's `calls` into an HTTP request. RadioRA 2 is neither HTTP nor
request/response: it is a login prompt followed by a command stream, and the processor
emits UNSOLICITED lines whenever anything in the house changes — including a hand at a
keypad. So the wire lives in code and the driver row keeps the verb table.

TWO BOXES, AND ONLY ONE TAKES THE INTEGRATION

A Connect Bridge has telnet CLOSED. **The main repeater is a separate box and its
integration port is open**, on Lutron's documented default logins unless they are changed.

THE INTEGRATION IDS ARE NOT IN THIS FILE AND MUST NOT BE

`http://<repeater>/DbXmlInfo.xml` serves the whole program unauthenticated — every
output, area, keypad and programmed button. The repeater owns that document; a copy here
would be a second owner that ages the first time somebody re-programs a keypad. The
register reads it live, the same way the PowerView shades are read from their gateway.

ONE CONNECTION PER CALL, DELIBERATELY

A held connection would be the better shape for WATCHING (the unsolicited events are the
only way this estate can see a human touch a switch) and it is the wrong shape for a door
that acts: a dropped socket then fails the next command for a reason that happened
minutes ago. Watching is a different job from acting, and when it is built it gets its own
long-lived reader rather than sharing this one.
"""

import re
import typing
import xml.etree.ElementTree as ET

import refusals
import seam
import web_address
import wire

if typing.TYPE_CHECKING:
    import wire_http
    import wire_telnet_lutron


PROMPT = b"GNET> "

# THE OUTPUT ACTION NUMBERS, from the Maestro Dimmer's OUTPUT page of Lutron document 040249
# (api/lutron-integration-protocol-output.txt): 1 sets the level with an optional fade, 2 starts
# raising, 3 starts lowering, 4 stops either. A raise or lower runs toward the end until a stop.
SET_LEVEL, RAISE, LOWER, STOP = 1, 2, 3, 4

RAMPS = {"raise": RAISE, "lower": LOWER, "stop": STOP}

# The protocol's own bound on a fade: 0 seconds to 4 hours.
FADE_MAX = 4 * 3600

# THE PROCESSOR ROW'S OWN READING: three `?SYSTEM` sends on the held connection, each answer
# the first `~SYSTEM,<code>,` after its mark — `clock`, `sunset`, `sunrise`.
GATEWAY_SYSTEM = (("clock", 1), ("sunset", 6), ("sunrise", 7))

# What the processor answers about ITSELF. ?SYSTEM,3 is ~ERROR,3 on the
# firmware tested and is left out rather than guessed at.
SYSTEM = {"time": 1, "date": 2, "latlong": 4, "timezone": 5, "sunset": 6, "sunrise": 7,
          "firmware": 8}

# A non-dimming output holds only the ends. Writing 50 to one is not an error the
# processor reports — it simply lands at one end — so the register's type declares the
# range and this names the vendor's own classes for whoever reads a refusal.
NON_DIMMING = {"NON_DIM", "AUTO_DETECT"}


class WireError(Exception):
    """The processor answered something this driver cannot read."""


class CannotExpress(Exception):
    """A value this system has no way to hold. NOT a transport fault — `arm` maps the
    two onto different refusals, and a caller told 'unreachable' goes looking at the
    network for a fault that is in their own request."""


def _output_level(buf: bytes, output_id: int) -> float | None:
    """The last ~OUTPUT,<id>,1,<level> in the buffer, as a float.

    The LAST one, not the first: a command echoes its own result and the processor may
    also be reporting a change somebody else caused. Taking the earliest would answer
    with the state before the write.
    """
    hits = re.findall(rb"~OUTPUT,%d,1,([0-9.]+)" % output_id, buf)
    return float(hits[-1]) if hits else None


def read_level(w: 'wire_telnet_lutron.LutronWire', address: str, username: str, password: str, output_id: int) -> typing.Any:
    """One output's level, on a connection of its own."""
    with w.connect(address, username, password) as c:
        buf = c.send(b"?OUTPUT,%d,1" % output_id, PROMPT)
    level = _output_level(buf, output_id)
    if level is None:
        raise wire.Unanswered(
            f"the processor answered without a level for output {output_id}. An "
            f"integration id that is not in DbXmlInfo.xml is accepted and silently "
            f"unanswered, which is what this looks like.")
    return level


def fade_text(fade: float) -> str:
    """A fade in seconds as the protocol writes it: SS.ss below a minute, HH:MM:SS from a minute.
    The processor rounds SS.ss down to a quarter second; a fractional fade of a minute or more has
    no form on the wire and is refused rather than rounded."""
    if not 0 <= fade <= FADE_MAX:
        raise CannotExpress(f"a fade of {fade} s is outside 0..{FADE_MAX} — the protocol's "
                            f"fade runs from 0 seconds to 4 hours.")
    if fade < 60:
        return f"{round(fade, 2):g}"
    if fade != int(fade):
        raise CannotExpress(f"a fade of {fade} s has no form on the wire: from a minute up the "
                            f"protocol takes whole seconds (HH:MM:SS).")
    fade = int(fade)
    return f"{int(fade // 3600):02}:{int(fade % 3600 // 60):02}:{int(fade % 60):02}"


def _level_line(output_id: int, level: float, fade: float | None) -> str:
    if not 0 <= level <= 100:
        raise CannotExpress(f"{level} is outside 0..100 — a Lutron level is a percentage.")
    line = "#OUTPUT,{},{},{}".format(int(output_id), int(SET_LEVEL), f"{level:g}")
    return line if fade is None else f"{line},{fade_text(fade)}"


def set_level(w: 'wire_telnet_lutron.LutronWire', address: str, username: str, password: str, output_id: int, level: float,
              fade: float | None = None) -> dict[str, bool]:
    """Write a level, over `fade` seconds when one is given (the processor's own default is one
    second). ACCEPTED WHEN SENT: the processor reports nothing for a write
    that changes nothing, so the wire cannot judge it; the door's verify decides. The driver keeps
    no wait for the event and no read-back of its own. During a fade the processor reports the
    TARGET level, so the verify reads the level asked for."""
    # THE WRITE GATE, AT THE WIRE. Ownership, asked of the reach the door
    # named for this call (ownership.py): the owner writes only a reach it owns, and any other
    # process writes nothing — the logic acts at its door.
    # It is HERE, in the function that moves the thing, and not only at the door that calls it:
    # a gate a caller must remember is a gate with as many holes as there are callers, and this
    # application has two — /v1/act and the worker's own subcommands. Reads are untouched.
    import ownership
    ownership.assert_may_write(f"lutron: set_level output_id={output_id} level={level} "
                               f"fade={fade} at {address}")
    line = _level_line(output_id, level, fade)
    with w.connect(address, username, password) as c:
        c.send(line.encode())
    return {"sent": True}


def ramp(w: 'wire_telnet_lutron.LutronWire', address: str, username: str, password: str, output_id: int, verb: str) -> dict[str, bool]:
    """Start raising, start lowering, or stop either (`raise`, `lower`, `stop`). Accepted when
    sent; nothing reads back a ramp, so the type verifies none."""
    import ownership
    ownership.assert_may_write(f"lutron: {verb} output_id={output_id} at {address}")
    with w.connect(address, username, password) as c:
        c.send(b"#OUTPUT,%d,%d" % (output_id, RAMPS[verb]))
    return {"sent": True}


# ── ON THE HELD CONNECTION ───────────────────────────────────────

def read_held(conn: 'wire_telnet_lutron.HeldConnection', output_id: int) -> float:
    """One output's level on the reach's held connection: the first `~OUTPUT` for it after this
    send's mark — never an event that arrived before it."""
    m = conn.query(f"?OUTPUT,{output_id},1", rf"~OUTPUT,{output_id},1,([0-9.]+)")
    return float(m.group(1))


def set_level_held(conn: 'wire_telnet_lutron.HeldConnection', output_id: int, level: float, fade: int | None = None) -> dict[str, bool]:
    """A write on the held connection — the act's arm when its own connection's open is refused.
    Accepted when sent."""
    import ownership
    ownership.assert_may_write(f"lutron: set_level output_id={output_id} level={level} "
                               f"fade={fade} on the held connection")
    conn.send(_level_line(output_id, level, fade))
    return {"sent": True}


def ramp_held(conn: typing.Any, output_id: int, verb: str) -> dict[str, bool]:
    """A raise, lower or stop on the held connection — the same arm as set_level_held."""
    import ownership
    ownership.assert_may_write(f"lutron: {verb} output_id={output_id} on the held connection")
    conn.send(f"#OUTPUT,{int(output_id)},{int(RAMPS[verb])}")
    return {"sent": True}


def gateway(conn: 'wire_telnet_lutron.HeldConnection') -> dict[str, str]:
    out = {}
    for name, code in GATEWAY_SYSTEM:
        m = conn.query(f"?SYSTEM,{code}", rf"~SYSTEM,{code},(\S+)", cls="gateway")
        out[name] = m.group(1).strip()
    return out


def system(w: 'wire_telnet_lutron.LutronWire', address: str, username: str, password: str) -> typing.Any:
    """The processor's own clock, location and today's sun times.

    THIS IS WHY THE ESTATE NEEDS NO COORDINATES AND NO SUNSET LIBRARY. RadioRA 2 supports
    astronomic timeclocks, so the processor already computes today's sunrise and sunset
    from the location its installer configured — and those are the very times the house's
    own keypad timeclock uses. Asking it means the rule and the house can never disagree
    about when dark begins, which a second calculation elsewhere would eventually do.
    """
    out = {}
    with w.connect(address, username, password) as c:
        for name, code in SYSTEM.items():
            buf = c.send(b"?SYSTEM,%d" % code, PROMPT)
            m = re.search(rb"~SYSTEM,%d,([^\r\n]+)" % code, buf)
            if m:
                out[name] = m.group(1).decode().strip()
            else:
                # Firmware answers this one as free text with no ~SYSTEM prefix.
                m = re.search(rb"([^\r\n]*Firmware[^\r\n]*)", buf)
                if m:
                    out[name] = m.group(1).decode().strip()
    return out


def members(w: 'wire_http.HttpWire', address: str) -> dict[str, list[dict[str, typing.Any]]]:
    """THE PROCESSOR'S MEMBERS READ — its integration report, DbXmlInfo.xml, on the HTTP wire its
    row declares as `members_transport`. No credentials, by Lutron's design.

    Returns {"outputs": [...]}: each output's id, name, type and area. Keypads are inputs and are
    not returned. The reading the loop holds is the one copy; no module caches it beside the loop.
    """
    url = web_address.url("http", address, "/DbXmlInfo.xml")
    a = w.send("members", "GET", url)
    if a.status != 200:
        raise wire.Unanswered(f"{url} answered {a.status}")
    try:
        root = ET.fromstring(a.body)
    except ET.ParseError as e:
        raise wire.Unanswered(f"{url} did not return the integration report: {e}") from e
    area_of = {}
    for area in root.iter("Area"):
        for out in area.iter("Output"):
            area_of[out.get("IntegrationID")] = area.get("Name")
    outputs = []
    for out in root.iter("Output"):
        iid = out.get("IntegrationID") or ""
        if not iid.isdecimal():
            raise wire.Unanswered(f"{url} reports an output with no number: {iid[:40]!r}")
        outputs.append({
            "id": int(iid),
            "name": out.get("Name"),
            "output_type": out.get("OutputType"),
            "area": area_of.get(iid),
        })
    return {"outputs": outputs}


def arm(verb: str, address: str, values: dict[str, typing.Any], driver: dict[str, typing.Any] | None = None,
        **_: object) -> tuple[int, dict[str, typing.Any]]:
    """The Lutron kind. Its wire (`wire_telnet_lutron.py`) holds the socket and the login.

    A WRITE IS ACCEPTED WHEN SENT: the processor reports nothing for a write that
    changes nothing, and the door's verify decides — a write to an id the processor does not
    hold is seen by the verify, which reads nothing for it."""
    if verb == "members":
        # ITS MEMBERS READ RIDES ANOTHER KIND: the integration report is HTTP from the
        # repeater, the row's `members_transport`.
        try:
            return 200, members(seam.wire_for((driver or {}).get("members_transport") or "http"),
                                       address)
        except wire.WireFailure as e:
            raise refusals.Refused("unreachable",
                                   f"Lutron processor at {address} did not answer: {e}") from e
    user, password = values["user"], values["password"]   # a name, no value — pragma: allowlist secret
    held = values.get("session")
    w = seam.wire_for("telnet-lutron")
    with seam.named({CannotExpress: "out-of-range", WireError: "unreachable"}):
        if verb == "gateway":
            # THE PROCESSOR ROW'S THREE `?SYSTEM` READS, on the held connection.
            if held is not None:
                return 200, gateway(held)
            sysinfo = system(w, address, user, password)
            return 200, {"clock": sysinfo.get("time"), "sunset": sysinfo.get("sunset"),
                         "sunrise": sysinfo.get("sunrise")}
        oid = int(values["gateway_id"])
        if verb == "read":
            # A READ RIDES THE HELD CONNECTION: a fresh read and an act's verify open none.
            if held is not None:
                return 200, {"level": read_held(held, oid)}
            return 200, {"level": read_level(w, address, user, password, oid)}
        if verb == "set_level":
            fade = values.get("fade")
            if held is None:
                return 200, set_level(w, address, user, password, oid, values["level"],
                                             fade)
            # AN ACT OPENS ITS OWN CONNECTION; when the processor refuses that open, the write
            # rides the held one under the reach's lock. The outcome's `via` names the arm.
            try:
                return 200, dict(set_level(w, address, user, password, oid,
                                                  values["level"], fade), via="own connection")
            except seam.wire_kind("telnet-lutron").OpenRefused:   # the outcome's `via` says which connection it was
                return 200, dict(set_level_held(held, oid, values["level"], fade),
                                 via="held connection")
        if verb in RAMPS:
            # RAISE, LOWER, STOP: the same two arms as set_level.
            if held is None:
                return 200, ramp(w, address, user, password, oid, verb)
            try:
                return 200, dict(ramp(w, address, user, password, oid, verb),
                                 via="own connection")
            except seam.wire_kind("telnet-lutron").OpenRefused:   # the outcome's `via` says which connection it was
                return 200, dict(ramp_held(held, oid, verb), via="held connection")
        raise refusals.Refused(
            "driver-cannot", f"the lutron-ra2 driver has no wire call for {verb!r}")


def sign_in(values: dict[str, typing.Any]) -> 'wire_telnet_lutron.HeldConnection':
    """THE REACH'S HELD CONNECTION: logged in, monitoring enabled and graded, its reader
    thread started."""
    return seam.wire_for("telnet-lutron").hold(values["address"], values["user"], values["password"])
