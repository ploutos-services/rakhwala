"""The alarm.com driver: what the panel's library answers, in the register's words.

A HOME'S GARAGE DOORS, THE PARTITION AND THE WATCHED SENSOR. Its wire (`wire_adc.py`) holds the
vendor library and its HTTP library — their imports, the session's construction and the
controller's — and this module maps what the controller answers to readings. It imports no client
library: it is handed the owner's held controller.

THE COOKIE IS THE OWNER'S. The owner of the `cloud:alarm.com` reach mints
it — an email code read from the mailbox — and enrols. No other process signs in.

A GARAGE DOOR IS NOT A LIGHT. Every other driver here refuses on a value it cannot express; this
one also carries the estate's only PHYSICAL-ACCESS verb, and the caller is expected to have
decided that deliberately. A rule that uses it carries its own gate, and the type's `requires`
refuses an `open` while the alarm is armed. That read is of the held session, so `command` asks
once more on the update it makes just before the door is moved.
"""
import collections.abc
import typing

import refusals
import seam

# The register's verb, the library's coroutine on the partition, and the option list the panel
# offers for it (`extendedArmingOptions`, read by the library as `attributes`).
PARTITION_VERBS = {
    "arm_stay": ("async_arm_stay", "arm_stay"),
    "arm_away": ("async_arm_away", "arm_away"),
    "arm_night": ("async_arm_night", "arm_night"),
    "disarm": ("async_disarm", None),
}

# Each option the arm verbs take, by the panel's own ExtendedArmingOption name.
ARM_OPTIONS = {"force_bypass": "BYPASS_SENSORS", "no_entry_delay": "NO_ENTRY_DELAY",
               "silent_arming": "SILENT_ARMING"}


class CannotExpress(Exception):
    """A verb or a door this panel does not have."""


class OutOfRange(CannotExpress):
    """A param this panel cannot take as given: never coerced, never dropped."""


class Armed(CannotExpress):
    """The fresh update shows the alarm is not disarmed: the garage door is not opened."""


# ── the mappings: a controller in, readings out ───────────────────────────────────────────────

def _state(d: typing.Any) -> str | None:
    return d.state.name if d.state is not None else None


def the_partition(c: typing.Any) -> typing.Any:
    """THE ACCESSOR IS `c.devices.partitions` AND IT RETURNS A DICT. None or two partitions is
    `unknown-precondition` for every caller, never a guess at which of them the house is."""
    parts = list(c.devices.partitions.values())
    if len(parts) != 1:
        raise CannotExpress(f"{len(parts)} partitions on this account; exactly one must be — a "
                            f"gate on the house cannot be evaluated otherwise")
    return parts[0]


def partition_of(c: typing.Any) -> dict[str, typing.Any]:
    return {"state": _state(the_partition(c))}


def sensor_of(c: typing.Any, name: str) -> dict[str, str | None]:
    """One named sensor. A sensor the account does not have is NAMED, not silently None:
    `presence` gates the open-door rule on it, and "the sensor is absent" and "the door is shut"
    must not look alike."""
    named = {d.name: d for d in c.devices.sensors.values()}
    d = named.get(name)
    if d is None:
        raise CannotExpress(f"{name!r} is not a sensor on this account — it has "
                            + (", ".join(sorted(named)) or "no sensors at all"))
    return {"state": _state(d)}


def find_door(c: typing.Any, door_id: str) -> typing.Any:
    """A garage door BY ID OR BY NAME, and the register is why: its route for each door carries
    the panel's own name as `gateway_id` — alarm.com's device ids are opaque per account, and the
    name is what a person says. A name is only an id while it is unique."""
    doors = c.devices.garage_doors
    door = doors.get(door_id)
    if door is not None:
        return door
    by_name = [d for d in doors.values() if d.name == door_id]
    if len(by_name) == 1:
        return by_name[0]
    if len(by_name) > 1:
        raise CannotExpress(
            f"the panel has {len(by_name)} garage doors named {door_id!r}; a name is only an id "
            f"while it is unique and this one is not. Put the panel's own id in the register's "
            f"gateway_id for this door.")
    have = ", ".join(f"{d.name} ({d.id_})" for d in doors.values()) or "none"
    raise CannotExpress(f"the panel has no garage door with id or name {door_id!r}. It has: {have}")


def door_of(c: typing.Any, door_id: str) -> dict[str, str | None]:
    return {"state": _state(find_door(c, door_id))}


# ── the owner's write, on the held session ───────────────────────────────────────────────────

def command(held: typing.Any, door_id: str, verb: str) -> dict[str, str]:
    """open or close ONE door, by the panel's own id or its unique name, on the reach's held
    session — no process but the owner signs in to alarm.com.

    Returns the door's state read on the held controller after the command; the type's
    `duration_seconds` is where waiting belongs."""
    # THE WRITE GATE, AT THE WIRE. Ownership, asked of the reach the door
    # named for this call (ownership.py): the owner writes only a reach it owns, and any other
    # process writes nothing — the logic acts at its door.
    import ownership
    ownership.assert_may_write(f"adc: command {verb} on door {door_id}")
    if verb not in ("open", "close"):
        raise CannotExpress(f"{verb!r} is not something a garage door does: open, close")
    def find(ctl: typing.Any) -> typing.Any:
        """The door, on the wire's fresh update; for `open`, only if that update reads DISARMED."""
        door = find_door(ctl, door_id)
        if verb == "open":
            state = partition_of(ctl)["state"]
            if state != "DISARMED":
                raise Armed(f"the alarm reads {state!r} on the update made just before opening; "
                            f"{door.name} was not opened")
        return door

    name = held.run(held.owner.command(find, verb))
    return dict(held.call(door_of, held.owner.controller, name), name=name)


# ── the partition's four verbs ─────────────────────────────────────────────────────────────


def partition_call(verb: str, options: dict[str, typing.Any]) -> collections.abc.Callable[..., typing.Any]:
    """What `verb` sends to the partition: a function of the controller, run under the reach's
    lock by the wire, returning (the partition, the coroutine's name, its keyword arguments).

    NOTHING IS DROPPED. The library sends an option only when the panel offers it for that arm
    type and silently leaves it out otherwise; and its `arm_night` arms STAY when the panel has
    no night arming. Both are refused here, read off the panel before the write, so the house is
    never armed in a way nobody asked for."""
    if verb not in PARTITION_VERBS:
        raise CannotExpress(f"{verb!r} is not something the alarm does: "
                            + ", ".join(PARTITION_VERBS))
    for name, value in options.items():
        if name not in ARM_OPTIONS:
            raise OutOfRange(f"{verb} takes no option {name!r}")
        if not isinstance(value, bool):
            raise OutOfRange(f"{name} is true or false; got {value!r}")
    asked = {n: v for n, v in options.items() if v}
    method, offered_by = PARTITION_VERBS[verb]
    if verb == "disarm" and asked:
        raise OutOfRange(f"disarm takes no option; got {sorted(asked)}")

    def call(c: typing.Any) -> tuple[typing.Any, str, dict[str, bool]]:
        part = the_partition(c)
        if offered_by is None:
            return part, method, {}
        offered = getattr(part.attributes.extended_arming_options, offered_by)
        enum = part.ExtendedArmingOption
        missing = [n for n in asked if enum[ARM_OPTIONS[n]] not in offered]
        if missing:
            raise OutOfRange(f"the panel does not offer {', '.join(sorted(missing))} for "
                             f"{verb}; it offers "
                             + (", ".join(o.name for o in offered if o is not None) or "none"))
        if verb == "arm_night" and not part.supports_night_arming:
            raise OutOfRange("the panel offers no night arming; the library would arm STAY "
                             "in its place")
        return part, method, {n: True for n in asked}
    return call


def arm_partition(held: typing.Any, verb: str, options: dict[str, typing.Any]) -> dict[str, str]:
    """arm_stay, arm_away, arm_night or disarm the house's one partition, on the reach's held
    session. Returns the partition's state read on the held controller after the command."""
    # THE WRITE GATE, AT THE WIRE. Ownership, asked of the reach the door
    # named for this call (ownership.py): the owner writes only a reach it owns, and any other
    # process writes nothing — the logic acts at its door.
    import ownership
    ownership.assert_may_write(f"adc: {verb} on the house")
    call = partition_call(verb, dict(options))
    held.run(held.owner.partition_command(call))
    return held.call(partition_of, held.owner.controller)


def arm(verb: str, address: str | None, values: dict[str, typing.Any], **_: object) -> tuple[int, dict[str, str]]:
    """The alarm.com kind: a library-held session (`wire_adc.py`); the panel is the only way in.

    THE ONLY PHYSICAL-ACCESS VERB IN THIS DOOR. The policy that decides WHEN a garage may open
    lives in the caller (for example, on what the panel reports), not here —
    a driver's job is to reach the device, not to hold a rule somebody could bypass by calling
    the driver directly."""
    w = seam.wire_kind("adc")
    door = values["gateway_id"]
    kind = values.get("type")
    held = values.get("session")
    try:
        if held is not None:
            # IN THE OWNER NO READ SIGNS IN: the held controller serves the
            # partition, the sensors and the doors, refreshed by the reach's confirmation read; a
            # command is one exchange on the reach's loop.
            c = held.owner.controller
            if verb == "read" and kind == "alarm-partition":
                return 200, held.call(partition_of, c)
            if verb == "read" and kind == "sensor":
                return 200, held.call(sensor_of, c, door)
            if verb == "read":
                return 200, held.call(door_of, c, door)
            if verb in ("open", "close"):
                return 200, command(held, door, verb)
            if verb in PARTITION_VERBS:
                # The house's one partition; the options
                # are the arm verbs' booleans, as the type declares them.
                return 200, arm_partition(held, verb, {n: values[n] for n in ARM_OPTIONS
                                                       if n in values})
            raise refusals.Refused("driver-cannot",
                                   f"the adc driver has no wire call for {verb!r}")
        # NO PROCESS BUT THE OWNER SIGNS IN: the per-call arm left with `arrive`
        # and the walk, so a read or a command with no held session is the reach not yet held.
        raise refusals.Refused("unreachable", "the cloud:alarm.com reach holds no session yet — "
                                              "the owner's loop has not signed in")
    except OutOfRange as e:
        raise refusals.Refused("out-of-range", str(e)) from e
    except Armed as e:
        raise refusals.Refused("precondition-unmet", str(e)) from e
    except CannotExpress as e:
        if "partition" in str(e):
            raise refusals.Refused("unknown-precondition", str(e)) from e
        raise refusals.Refused("out-of-range", str(e)) from e
    except w.WireError as e:
        raise refusals.Refused("unreachable", str(e)) from e


def sign_in(values: dict[str, typing.Any]) -> typing.Any:
    # THE OWNER'S ONE HOLDER OF `cloud:alarm.com`: one session, one
    # controller, its keep-alive and its stream, on the reach's own loop. The mint's mailbox read
    # and the device name it enrols under are the owner's, handed in as `mint`.
    read_code, device_name = values.get("mint") or (None, None)
    return seam.wire_kind("adc").Handle(values["user"], values["password"], values.get("cookie_path"),
                                   read_code=read_code, device_name=device_name,
                                   recorder=getattr(seam._SESSION, "recorder", None))
