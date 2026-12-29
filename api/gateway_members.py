"""What each gateway lists: which reaches hold a list, the read that takes one, and where a composition gets it."""
import threading
import typing

import refusals
import register

import homes

# WHERE A FAMILY'S MEMBERS COME FROM. In the serving process the runtime sets `held`: the
# reach's loop's reading, refused by name when absent or aged past its max_age_seconds. In a
# one-shot process (the suite's) the reading is taken once for that process, as the process's
# own read.
MEMBERS_SOURCE: dict[str, typing.Any] = {"held": None}

_ONE_SHOT_MEMBERS: dict = {}

_ONE_SHOT_LOCK = threading.Lock()

# A GATEWAY OF ANOTHER SERVER is a state of its own and never a loss: nothing is wrong, and
# nothing here can say how it is.
ANOTHER_SERVERS = "another server's"


# THE MEMBERS READ'S BOUND PER WIRE KIND, from each wire module's named constants: the
# exchanges its kind declares for the `members` class at that class's timeout, plus the
# sign-in term where the kind holds a session — the loops' term of the gate-window floor,
# since the composition waits on the loops' first members readings. Nothing types a copy of
# the numbers.
def members_bounds() -> dict[str, int]:
    """{wire kind: its members read's bound} for every kind that declares a `members` class: the
    exchanges at the class's timeout, plus the kind's sign-in term where it signs in."""
    import calls
    import seam
    out = {}
    for kind in calls.WIRES:
        w = seam.wire_kind(kind)
        if "members" not in w.TIMEOUTS:
            continue
        out[kind] = (w.EXCHANGES.get("members", 1) * w.TIMEOUTS["members"]
                     + w.SIGN_IN_EXCHANGES * w.TIMEOUTS.get("sign-in", 0))
    return out


# THE GATEWAY FAMILIES' TEMPLATES: each a routed gateway whose reach's loop holds a
# members reading. The read itself is the gateway's driver `members` verb, through `_call` onto
# its kind's wire — no members reader opens a wire of its own.
MEMBERS_FAMILIES = tuple(g["template"] for g in homes.GATEWAYS)


def members_routes(overlay: dict[str, dict[str, dict[str, typing.Any]]] | None = None) -> typing.Any:
    """{defaults key: its template route} for every gateway family the overlay declares."""
    overlay = overlay if overlay is not None else register._overlay()
    out = {}
    for k in MEMBERS_FAMILIES:
        tmpl = overlay["defaults"].get(k) or {}
        route = (tmpl.get("routes") or [None])[0]
        if route:
            out[k] = route
    return out


def members_templates(overlay: dict[str, dict[str, dict[str, typing.Any]]] | None = None) -> dict[str, str]:
    """{reach: defaults key} — the routed gateway reaches whose loop holds a members reading,
    read off each family template's route."""
    return {r.get("reach"): k for k, r in members_routes(overlay).items() if r.get("reach")}


def read_members(defaults_key: str, overlay: dict[str, dict[str, dict[str, typing.Any]]] | None = None) -> dict[str, typing.Any]:
    """The members read itself — the gateway's `members` verb on its wire. Only a reach's loop,
    or a one-shot process reading for itself, calls it. A gateway that does not answer is that
    family's loss, named."""
    import calls
    overlay = overlay if overlay is not None else register._overlay()
    route = overlay["defaults"][defaults_key]["routes"][0]
    try:
        return calls.members(route, overlay)
    except refusals.Refused as e:
        u = refusals.Unreachable(f"{route.get('driver')} at {route.get('address')}: {e.reason}: "
                        f"{e.detail}")
        # THE WIRE'S COST TRAVELS WITH THE LOSS: the owner reads it to drop a lost session,
        # to keep a token's hour and to end the cycle.
        u.cost, u.until = getattr(e, "cost", None), getattr(e, "until", None)
        raise u from e


def _members(defaults_key: str, overlay: dict[str, dict[str, dict[str, typing.Any]]]) -> dict[str, typing.Any]:
    route = overlay["defaults"][defaults_key]["routes"][0]
    held = MEMBERS_SOURCE["held"]
    if held is not None:
        return held(route.get("reach"))
    with _ONE_SHOT_LOCK:
        if defaults_key not in _ONE_SHOT_MEMBERS:
            _ONE_SHOT_MEMBERS[defaults_key] = read_members(defaults_key, overlay)
        return _ONE_SHOT_MEMBERS[defaults_key]


def another_servers() -> list[dict[str, typing.Any]]:
    """[{reach, state, types}] — the gateway reaches another server owns; [] where this process
    owns nothing itself."""
    import owner
    rt = owner.runtime()
    if rt is None:
        return []
    overlay = register._overlay()
    return [{"reach": reach, "state": ANOTHER_SERVERS,
             "types": [overlay["defaults"][k]["type"]]}
            for reach, k in sorted(members_templates(overlay).items()) if rt.get(reach) is None]


# The key spaces a gateway composes: a key under one of these is that gateway's template's.
TEMPLATE_OF_PREFIX = {g["key_prefix"]: g["template"] for g in homes.GATEWAYS}
