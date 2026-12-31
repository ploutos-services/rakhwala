"""The write gate is ownership, with no environment literal.

ONE SELECTOR, AND EVERY WRITE REACHES IT. An instance executes a write on a device only if it
owns the reach of the route it would use. Dev and staging are handed no reaches, so wherever a
reach has a credential to withhold they cannot act and cannot sign in — by construction, not by
a name this code tests. `select()` below is the one function `act()`, `_call` and every gate
inside a driver module call before a wire write; a write walk in the tests grades that each of them
reaches it.

THE ENTRY CHOOSES THE GATE, AND FOR `api` THE OWNED SET DOES TOO. What a process may do is decided
by what it IS (entry.py), two arms:

    api                    the owner. Ownership is the gate; an accepted act is a command-ledger
                           row in the store, written by the owner's writer (ledger.py).
    anything else          refused before any wire. The logic acts at its instance's door
                           (logic/door.py) and writes no device itself.

THE OWNED SET IS A DECLARED NEED, read at start and never re-read live: a JSON list in
RAKHWALA_OWNS_REACHES, rendered from the placement row's `owns_reaches` and from nothing else.
The process never reads placement and never infers its ownership from which credentials were
rendered. An `api` handed no owned set refuses by the need's name and never infers one.

THE DIRECTORY is the second need of the same shape: RAKHWALA_REACH_DIRECTORY, a JSON
object `reach → owner URL`, empty in every world today. It is read with the owned set so a
malformed value is refused at start by name.

THE WORLD WALL (`wrong-world`). `act` and the credential rows admit
`rakhwala@<the instance's own world>` only. `state(fresh=true)` admits that and the owning agent's
identity of any world: every world reads everything, a
fresh read from another world is a person's and never a process's own, and only the owner
writes.
"""

import contextvars
import datetime
import json
import os
import sys
import typing

import entry

import homes
import request_trace

OWNS_NEED = "RAKHWALA_OWNS_REACHES"
DIRECTORY_NEED = "RAKHWALA_REACH_DIRECTORY"

# Where an accepted write is recorded: the owner's command ledger.
LEDGER = "ledger"

# The world names an identity carries are `<name>@<world>`. homes.json may name
# one more program, `any_world_reader`, that is admitted to a fresh read from any world.
SELF = "rakhwala"
OWNING_AGENT = homes.SETTINGS.get("any_world_reader")


class NotOwner(Exception):
    """A write this process will not make: the reach is not its own, or it is no writer at all;
    `reason` is the refusal's name at the door."""

    reason = "not-owner"


# The reach of the route the door is about to use, set by calls._call around every driver call
# so a gate inside a driver module asks ownership of the reach the register named — never a
# reach a driver module would have to spell itself.
_REACH: contextvars.ContextVar[str | None] = contextvars.ContextVar("rakhwala_write_reach", default=None)


class reach_of_call:
    """`with reach_of_call(reach): ...` — the reach every gate inside the block is asked about."""

    def __init__(self, reach: str | None) -> None:
        self.reach = reach
        self._token: contextvars.Token[str | None] | None = None

    def __enter__(self) -> typing.Self:
        self._token = _REACH.set(self.reach)
        return self

    def __exit__(self, *exc: object) -> None:
        if self._token is not None:
            _REACH.reset(self._token)


def current_reach() -> str | None:
    return _REACH.get()


_OWNED: dict[str, typing.Any] = {"read": False, "set": None, "directory": None, "error": None}


def _read_list(raw: str) -> frozenset[str]:
    got = json.loads(raw)
    if not isinstance(got, list) or not all(isinstance(x, str) and x for x in got):
        raise ValueError("not a JSON list of reach keys")
    return frozenset(got)


def _read_directory(raw: str) -> dict[str, typing.Any]:
    got = json.loads(raw)
    if not isinstance(got, dict) or not all(isinstance(k, str) and isinstance(v, str)
                                             for k, v in got.items()):
        raise ValueError("not a JSON object of reach -> owner URL")
    return dict(got)


def load() -> None:
    """Read the two needs once. Literal reads so check-manifest and the env emitter see them."""
    owns = os.environ.get("RAKHWALA_OWNS_REACHES")
    directory = os.environ.get("RAKHWALA_REACH_DIRECTORY")
    _OWNED.update(read=True, set=None, directory=None, error=None)
    if owns is None or not owns.strip():
        _OWNED["error"] = (f"{OWNS_NEED} is not set — the owned set is a declared need, rendered "
                           f"from placement's owns_reaches, and this process never infers one")
        return
    try:
        _OWNED["set"] = _read_list(owns)
    except ValueError as e:
        _OWNED["error"] = f"{OWNS_NEED} is not usable: {e}"
        return
    if directory is None or not directory.strip():
        _OWNED["error"] = (f"{DIRECTORY_NEED} is not set — the reach directory is a declared need "
                           f"bound per world, '{{}}' where there is no other owner")
        return
    try:
        _OWNED["directory"] = _read_directory(directory)
    except ValueError as e:
        _OWNED["error"] = f"{DIRECTORY_NEED} is not usable: {e}"


def owned() -> frozenset[str] | None:
    """The owned set as a frozenset, or None when it was not handed (`error()` says why)."""
    if not _OWNED["read"]:
        load()
    return _OWNED["set"]


def directory() -> dict[str, typing.Any] | None:
    if not _OWNED["read"]:
        load()
    return _OWNED["directory"]


def error() -> str:
    if not _OWNED["read"]:
        load()
    return _OWNED["error"]


def reset() -> None:
    """Forget what was read — for the suite, which hands each case its own environment."""
    _OWNED.update(read=False, set=None, directory=None, error=None)


def owns(reach: str | None) -> typing.Any:
    got = owned()
    return got is not None and reach in got


def _journal(line: str) -> None:
    stamp = datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds")
    print(request_trace.prefixed(f"{stamp} {line}"), file=sys.stderr, flush=True)


def select(reach: str | None, action: str, who: typing.Any = None) -> str:
    """The one selector. Returns where an accepted write is recorded — LEDGER, the owner's — or
    raises before any wire.

    `reach` is the reach of the route the write would use; None means the caller did not name
    one, which the owner refuses (a write it cannot place against its owned set). `action` is
    one sentence naming what would be done, printed with any refusal. `who` overrides this
    process's entry for the suite alone.
    """
    me = who if who is not None else entry.current()
    if me == entry.API:
        got = owned()
        if got is None:
            line = (f"OWNERSHIP REFUSAL  not-owner: {action} — {error()}")
            _journal(line)
            raise NotOwner(line)
        if reach is None or reach not in got:
            line = (f"OWNERSHIP REFUSAL  not-owner: {action} — "
                    + (f"this instance does not own {reach!r}" if reach else
                       "the write names no reach, so it cannot be placed against the owned set")
                    + f" (owns {len(got)} reach(es))")
            _journal(line)
            raise NotOwner(line)
        return LEDGER
    line = (f"OWNERSHIP REFUSAL  not-owner: {action} — this process is entry {me!r}, which "
            f"writes no device: only the owner (api) reaches a wire write, and the logic acts at "
            f"its instance's door")
    _journal(line)
    raise NotOwner(line)


def assert_may_write(action: str) -> str:
    """The gate a driver module calls before a wire write: the selector, asked about the reach
    the door set around this call."""
    return select(current_reach(), action)


# ── THE WORLD WALL ─────────────────────────────────────────────────────────────────────────────


def _parse(identity: str) -> tuple[str, str, str]:
    cn = (identity or "").strip()
    if cn.upper().startswith("CN="):
        cn = cn[3:]
    cn = cn.split(",")[0].strip()
    who, sep, world = cn.partition("@")
    return who.strip(), sep, world.strip()


def admit_recording(identity: str, own_world: typing.Any = None) -> str | None:
    """None when the caller is admitted to `recording()`, else the refusal.

    The identity is the one the listener admitted (who_may.require_identity): the program homes.json
    names, from any world, and this instance's own name from its own world; every other name refused by name.
    What it buys is the substituted answers, which carry no credential and no session value."""
    if not identity:
        return "recording() is admitted to an identity alone, and none was admitted"
    mine = own_world if own_world is not None else \
        (os.environ.get("RAKHWALA_ENVIRONMENT") or "").strip()
    who, sep, world = _parse(identity)
    if not sep:
        return f"identity {identity!r} is not CN=<application>@<environment>"
    if who == OWNING_AGENT:
        return None
    if who == SELF and world == mine:
        return None
    return (f"{who}@{world} is not admitted to recording(); it admits "
            + (f"{OWNING_AGENT}@<any world> and " if OWNING_AGENT else "") + f"{SELF}@{mine}")


def admit_reader(identity: str, own_world: str | None = None) -> str | None:
    """None when the caller may read what this instance says of the homes, else the refusal.

    This application from any world, for an instance that owns no gateway reads another's; the program homes.json names
    for any world; and the programs in its `readers`, each from this instance's own world."""
    if not identity:
        return "no certificate was shown, and a read of the homes is for a caller with a name"
    mine = own_world if own_world is not None else \
        (os.environ.get("RAKHWALA_ENVIRONMENT") or "").strip()
    who, sep, world = _parse(identity)
    if not sep:
        return f"identity {identity!r} is not CN=<application>@<environment>"
    if who == SELF or (OWNING_AGENT and who == OWNING_AGENT):
        return None
    if who not in homes.SETTINGS.get("readers", []):
        return f"{who!r} is not among the readers homes.json names"
    if world != mine:
        return f"{who}@{world} is of another world; this instance is {mine!r}"
    return None


def admit(verb: str, identity: str, own_world: str | None = None) -> str | None:
    """None when the caller is admitted to `verb` ('act', 'fresh' or 'credentials'), else the
    refusal sentence.

    The world compared is the certificate's CN world against the instance's own handed world. AN
    ABSENT IDENTITY IS REFUSED: the identity is what the listener admitted, and a
    caller with none is compared with nothing.
    """
    if not identity:
        return f"no identity was admitted, and {verb} admits {SELF}@<this instance's world>" + \
            (f" and {OWNING_AGENT}@<any world>" if verb == "fresh" and OWNING_AGENT else "")
    mine = own_world if own_world is not None else \
        (os.environ.get("RAKHWALA_ENVIRONMENT") or "").strip()
    who, sep, world = _parse(identity)
    if not sep:
        return f"identity {identity!r} is not CN=<application>@<environment>"
    if verb == "fresh" and who == OWNING_AGENT:
        return None
    if world != mine:
        return (f"{who}@{world} is of another world; this instance is {mine!r}, and "
                + ("a fresh read from another world is admitted to the program homes.json names alone"
                   if verb == "fresh" else f"{verb} is admitted from its own world alone"))
    if who != SELF:
        return f"{who!r} is not admitted to {verb}; this door admits {SELF}@{mine}"
    return None
