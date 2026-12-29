"""The NUT driver: upsd's `LIST VAR` in the register's words — a UPS's status, charge, alarm and
runtime.

ONE SOURCE PER FIELD, from a mains-pull drill with both doors sampled every five seconds: USB (NUT)
gives `ups.status`, `ups.alarm` and `battery.charge`; the WattBox (`wattbox.py`) gives the runtime
and the battery's health. NUT's `battery.runtime` is 0 ALWAYS on one unit, on line and on battery
alike — the firmware does not populate it — so the driver row `tcp-nut` does not carry a runtime.
The row `tcp-nut-runtime` is the same module on the same wire and carries it: `runtime_minutes` is
`battery.runtime` over sixty, NUT's documented unit being seconds. This
module serves it on every read; a row's `carries` decides whether it is composed.

`ups.alarm` IS ABSENT FROM A HEALTHY READING: NUT does not publish the variable when there is no
alarm. That absence is why "is it on line?" can read fine while the pack is electrically
gone; `alarm` is served null while healthy, and a set alarm is red on its own whatever the status.

THE COMMANDS ARE NUT's INSTANT COMMANDS: a battery test, its
stop, and the beeper on or off, each one `INSTCMD` on a connection that first sends `USERNAME` and
`PASSWORD` for an upsd user with `instcmds` rights. Only the commands this unit's upsd LISTs are
built (`LIST CMD`): the unit these were built on lists `beeper.enable` and `beeper.disable` and
no `beeper.mute`, so there is no mute verb. `ups.beeper.status` is served as `beeper`, the field the
beeper verbs verify.

A TRUNCATED LIST IS NOT A SHORT LIST: without the terminator a complete reading cannot be told from
a connection that died halfway, and half a reading with the alarm line missing is the silence this
watcher exists to refuse. It is refused by name. The driver imports no network client: it is
handed its kind's wire (`wire_tcp_nut.py`).
"""
import re
import typing

import gateway_keys
import refusals
import seam
import wire

if typing.TYPE_CHECKING:
    import wire_tcp_nut


# The status tokens this driver maps (NUT's ups.status words); `ALARM` is carried by `ups.alarm`.
STATUS = {"OL": "ONLINE", "OB": "ON_BATTERY", "LB": "LOW_BATTERY"}

# THE REGISTER'S VERB -> NUT's INSTANT COMMAND, only the ones the unit's upsd LISTs.
COMMANDS = {
    "test_battery": "test.battery.start.quick",
    "stop_test": "test.battery.stop",
    "beeper_enable": "beeper.enable",
    "beeper_disable": "beeper.disable",
}


class Truncated(wire.Unanswered):
    """No `END LIST VAR` — the reply was cut short."""


class UpsdRefused(wire.Unanswered):
    """upsd answered its protocol's own `ERR` line."""


class CommandRefused(Exception):
    """upsd answered a command's line with `ERR` — ACCESS-DENIED, CMD-NOT-SUPPORTED, … — so the
    UPS did not take it. Not `unanswered`: the daemon answered, and said no."""


def parse(text: str, upsname: str) -> dict[str, str]:
    """NUT's `LIST VAR` reply -> {var: value}. The reply is `BEGIN LIST VAR <ups>`, then
    `VAR <ups> <name> "<value>"` per line, then `END LIST VAR <ups>`; a value may contain quotes
    escaped with a backslash."""
    out = {}
    saw_end = False
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("ERR "):
            raise UpsdRefused(f"upsd refused: {line[4:]}")
        if line.startswith(f"END LIST VAR {upsname}"):
            saw_end = True
            continue
        m = re.match(r'^VAR ' + re.escape(upsname) + r' (\S+) "(.*)"$', line)
        if m:
            out[m.group(1)] = m.group(2).replace('\\"', '"').replace("\\\\", "\\")
    if not saw_end:
        raise Truncated(f"no 'END LIST VAR {upsname}' — the reply was truncated, and a truncated "
                        f"list is not a short list")
    return out


def status_of(raw: str | None) -> list[str] | None:
    """The status as the type serves it: a list of ONLINE / ON_BATTERY / LOW_BATTERY, `[]` where
    the reply carries a status none maps, None where it carries none."""
    if raw is None:
        return None
    return [STATUS[t] for t in str(raw).split() if t in STATUS]


def _float(raw: str | None) -> float | None:
    try:
        return float(str(raw).split()[0]) if raw is not None else None
    except (ValueError, IndexError):   # no number there, so none is given
        return None


def fields(var: dict[str, str]) -> dict[str, typing.Any]:
    """The five fields this module serves, from one parsed list. `beeper` is upsd's own word for
    the beeper (`enabled`, `disabled`, `muted`), null where the unit publishes none."""
    runtime = _float(var.get("battery.runtime"))
    return {"status": status_of(var.get("ups.status")),
            "charge_percent": _float(var.get("battery.charge")),
            "runtime_minutes": runtime / 60 if runtime is not None else None,
            "alarm": var.get("ups.alarm") or None,
            "beeper": var.get("ups.beeper.status") or None}


def _named(upsname: str) -> None:
    """Refuse a UPS's name that is no single word: upsd reads a space or a line's end as more of the command."""
    if not re.fullmatch(r"[A-Za-z0-9._-]+", str(upsname)):
        raise wire.Unanswered(f"{upsname!r} is no name of a UPS, so nothing was sent")


def read(w: 'wire_tcp_nut.NutWire', host: str, port: int | None, upsname: str) -> dict[str, typing.Any]:
    """One read of one UPS through its kind's wire."""
    _named(upsname)
    return fields(parse(w.list_var("read", host, port, upsname), upsname))


def instcmd(w: 'wire_tcp_nut.NutWire', host: str, port: int | None, upsname: str, user: str, password: str, verb: str) -> dict[str, str]:
    """One instant command on one connection: `USERNAME`, `PASSWORD`, `INSTCMD <ups> <cmd>`,
    `LOGOUT`. Every line must answer `OK`; an `ERR` is the daemon's refusal, raised by name."""
    import ownership
    ownership.assert_may_write(f"tcp-nut: {verb} on {upsname} at {host}")
    _named(upsname)
    cmd = COMMANDS.get(verb)
    if cmd is None:
        raise CommandRefused(f"{verb!r} is not an instant command this driver sends; it sends "
                             + ", ".join(sorted(COMMANDS)))
    replies = w.command("write", host, port, user, password, f"INSTCMD {upsname} {cmd}")
    for sent, got in replies:
        if not got.startswith("OK"):
            raise CommandRefused(f"upsd refused {sent!r}: {got or 'no answer'}")
    return {"command": cmd}


def _ups_daemon(values: dict[str, str]) -> tuple[str, int | None]:
    """(host, port) of the daemon a UPS route's `auth_env` need names — `host[:port]`."""
    host, _sep, port = (values.get("daemon") or "").partition(":")
    return host, (int(port) if port.isdigit() else None)


def arm(verb: str, address: typing.Any, values: dict[str, str], **_: object) -> tuple[int, dict[str, typing.Any]]:
    """The NUT kind (`wire_tcp_nut.py`): the upsd for each home's UPS, a connection per exchange.
    The route's address is null — the daemon is the `auth_env` need — and its `gateway_id` is the
    upsd name. A command is an instant command under the login the route's label names,
    read here for a command alone."""
    host, port = _ups_daemon(values)
    w = seam._held_or_new("tcp-nut", values)
    with seam.named({CommandRefused: "device-declined"}):
        if verb == "read":
            return 200, read(w, host, port, values["gateway_id"])
        if verb in COMMANDS:
            user, password = gateway_keys.nut_command_credentials(values.get("command_login"))
            return 200, instcmd(w, host, port, values["gateway_id"], user, password, verb)
        raise refusals.Refused("driver-cannot", f"the tcp-nut driver has no wire call for {verb!r}")
