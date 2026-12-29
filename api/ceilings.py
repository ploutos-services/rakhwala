"""The ceilings, computed from the wire modules' own constants.

Every number here is derived; nothing types a copy of a timeout. Per wire kind its timeouts and
exchange counts per verb class are the kind module's (`wire_<kind>.py`); per action its
`duration_seconds` and `requires` are the type's; per reach its depth and, for an account listing,
the house count its last listing spanned are the reach's.

    exchange term      count × the kind's timeout for that exchange's class
    login term         a kind's sign-in exchanges × its `sign-in` timeout — UNCONDITIONAL where
                       the kind's act opens a connection of its own (`telnet-lutron`),
                       CONDITIONAL elsewhere: on an act's path a read that meets the kind's
                       re-login signal signs in once and is sent once more, so the term carries
                       that read's exchanges at its class's timeout too
    span (an action)   its `requires` reads, its write and its verify read, each at its class,
                       + `duration_seconds` + the login term
    take term          the reach's longest take — the largest (exchanges × timeout) over its
                       kind's classes — plus the login term where a take may sign in
    ceiling (a reach)  span + takes × depth × take term: each take waits behind at most
                       (depth − 1) entries' takes and one loop take, on a fair lock
    deadline default   the ceiling less the terms after the write take — the settle and the
                       verify's take — so it drops only an entry the depth did not foresee

A Nexia write lists before it and its verify lists after it; a listing is the session request and
one per house, so before the reach's first listing its ceiling is ABSENT, and an act sent then
with no `deadline` is never dropped.
"""
import types
import typing


def kind(name: str) -> types.ModuleType:
    import seam
    return seam.wire_kind(name)


def per_class(mod: types.ModuleType) -> dict[str, tuple[int, typing.Any]]:
    """{class: (timeout, exchanges)} for the classes the kind declares."""
    return {c: (t, _count(mod, c)) for c, t in mod.TIMEOUTS.items()}


def _count(mod: types.ModuleType, cls: str, houses: int | None = None) -> int | str:
    if getattr(mod, "LISTS", False) and cls in ("read", "write"):
        return "1+houses" + ("+1" if cls == "write" else "")
    n = mod.EXCHANGES.get(cls, 1 if cls != "sign-in" else mod.SIGN_IN_EXCHANGES)
    if isinstance(n, dict):
        return sum(v for v in n.values())
    return n


def _term(mod: types.ModuleType, cls: str, houses: int | None = None) -> typing.Any:
    """One verb call's exchanges at their classes' timeouts. A listing kind's read and write are
    its listing: 1 + houses requests, the write's POST beside it."""
    if getattr(mod, "LISTS", False) and cls in ("read", "write"):
        if houses is None:
            return None
        listing = (1 + houses) * mod.TIMEOUTS[cls]
        return listing + (mod.TIMEOUTS["write"] if cls == "write" else 0)
    n = mod.EXCHANGES.get(cls, 1)
    if isinstance(n, dict):
        return sum(k * mod.TIMEOUTS[c] for c, k in n.items())
    return n * mod.TIMEOUTS.get(cls, mod.TIMEOUTS.get("read", 0))


def login_term(mod: types.ModuleType) -> float:
    base = mod.SIGN_IN_EXCHANGES * mod.TIMEOUTS.get("sign-in", 0)
    if getattr(mod, "RELOGIN_RESEND", False):
        base += _term(mod, "read") or 0
    return base


def take_term(mod: types.ModuleType, houses: int | None = None, holds_session: bool = True) -> float | None:
    terms = [_term(mod, c, houses) for c in mod.TIMEOUTS if c != "sign-in"]
    if any(t is None for t in terms):
        return None
    return max(terms) + (login_term(mod) if holds_session else 0)


def action(mod: types.ModuleType, act_row: dict[str, typing.Any], depth: int, houses: int | None = None,
           holds_session: bool = True) -> dict[str, typing.Any] | None:
    """{span, takes, take, ceiling, deadline_default} for one action on a reach, or None where a
    term is absent (a listing kind before its first listing)."""
    reads = len(act_row.get("requires") or [])
    verify = 1 if act_row.get("verify") else 0
    parts = [_term(mod, "read", houses)] * reads + [_term(mod, "write", houses)]
    after = _term(mod, "read", houses) if verify else 0
    if any(p is None for p in parts) or after is None:
        return None
    duration = float(act_row.get("duration_seconds") or 0)
    span = sum(parts) + after + duration + login_term(mod)
    takes = reads + 1 + verify
    take = take_term(mod, houses, holds_session)
    if take is None:
        return None
    ceiling = span + takes * depth * take
    default = ceiling - duration - (after + depth * take if verify else 0)
    return {"span": round(span, 3), "takes": takes, "take": round(take, 3),
            "ceiling": round(ceiling, 3), "deadline_default": round(default, 3)}


def table() -> dict[str, dict[str, typing.Any]]:
    """{kind: {class: (timeout, exchanges)}, login term} — what `--check` prints per wire."""
    import calls
    out = {}
    for name in sorted(calls.WIRES):
        mod = kind(name)
        out[name] = {"classes": per_class(mod), "login": login_term(mod)}
    return out
