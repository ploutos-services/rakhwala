"""The information stores, read from the store.

It turns the ten tables' rows back
into the exact shapes the application already consumes — `register.things()` and its five
siblings, `estate.py`'s catalog document, and the MAC->IP map every composition resolves
addresses through — so the cutover is a change of backing store and not a redesign.

NOTHING HERE FALLS BACK TO A FILE. A read that fails raises `StoreUnavailable`, named, and
the caller decides. That is the register five's rule and it is right for the same reason: a
compose that silently finds nothing is worse than a refusal, because an empty estate looks
exactly like a quiet one.

NULL IS AN ANSWER. Every shape below is built over its FULL declared column list, with None where
the store holds nothing.
"""

import collections.abc
import json
import logging
import time
import typing

import estate_publish
import register_publish
import store_cache

_log = logging.getLogger("rakhwala")


class StoreUnavailable(Exception):
    """The information store did not answer. Named, never silently emptied."""


class NotInStore(Exception):
    """A set the store cannot serve yet, with the reason and what would unblock it."""


# HELD AND REFRESHED BEHIND THE CALLER: a caller never waits for the store. The policy lives
# in store_cache; the reading and the refusal stay here, where the rows are understood.
# THE ESTATE HOLD'S SETS (design rakhwala-khajana, section 7): the eight information tables, the
# scanned MACs and the identities. The leases have a hold of their own, and the solar days and the
# bills are the jobs' alone: the api's key does not get them. `register --check` seeds from this.
def hold_tables() -> dict[str, str]:
    """{set: table} — the sets this hold reads, keyed as the estate reader keys them."""
    return {k: v for k, v in estate_publish.TABLES.items() if k != "sweep_leases"}


# THE TWO HOLDS' FOUR NUMBERS, chosen from what a day costs the store.
# The reader's request timeout is estate_publish.read_rows' 60s. Estate: ten tables and what
# a person said, period 900 − 180 − 60 = 660s, about 1,440 requests a day. Leases: one table, 600 − 90 − 60 = 450s,
# about 200 a day. The ceilings are the numbers for each hold.
REQUEST_TIMEOUT_SECONDS = 60
ESTATE_TTL_SECONDS = 900
ESTATE_BUDGET_SECONDS = 180
ESTATE_CEILING_REQUESTS_A_DAY = 3000
LEASES_TTL_SECONDS = 600
LEASES_BUDGET_SECONDS = 90
LEASES_CEILING_REQUESTS_A_DAY = 500


# How old each set's answer is where a copy gave it; empty while the newest is held.
_ages: dict = {}
_lease_ages: dict = {}


def _read_estate(budget: int, on_table: collections.abc.Callable[..., typing.Any]) -> dict[str, list[dict[str, typing.Any]]]:
    _ages.clear()
    return register_publish.read_rows(timeout=REQUEST_TIMEOUT_SECONDS, tables=hold_tables(),
                                      budget=budget, on_table=on_table, copy_ok=True, ages=_ages)


def _read_leases(budget: int, on_table: collections.abc.Callable[..., typing.Any]) -> dict[str, list[dict[str, typing.Any]]]:
    _lease_ages.clear()
    return estate_publish.read_rows(sets=["sweep_leases"], budget=budget, on_table=on_table,
                                    copy_ok=True, ages=_lease_ages)


_held = store_cache.Held(
    name="estate-store",
    read=_read_estate,
    unavailable=lambda why: StoreUnavailable(
        f"the information store {why}. This process reads the estate catalog, the six "
        f"register kinds and the sweep from khajana and holds no local copy — "
        f"there is nothing to fall back to and it will not invent one."),
    log=_log, ttl=ESTATE_TTL_SECONDS, budget=ESTATE_BUDGET_SECONDS,
    floor=REQUEST_TIMEOUT_SECONDS, ceiling=ESTATE_CEILING_REQUESTS_A_DAY,
    request_timeout=REQUEST_TIMEOUT_SECONDS, requests_per_attempt=len(hold_tables()) + 1)


def _rows(fresh: bool = False) -> dict[str, list[dict[str, typing.Any]]]:
    """One read per TTL, shared by every shape below, and never twice in front of a caller.

    Deliberately longer than the register's own 45s composition cache and for the same
    reason it gave: what a thing IS changes when somebody edits the store, not when a
    light turns on.
    """
    return _held.fresh() if fresh else _held.get()


def reread() -> tuple[dict[str, list[dict[str, typing.Any]]],
           dict[str, list[dict[str, typing.Any]]]] | tuple[dict[str, list[dict[str, typing.Any]]] | None,
           dict[str, list[dict[str, typing.Any]]] | None]:
    """(the estate hold's rows, the lease hold's), both read NOW from the store's writer and never
    from a copy — for a composition that is saved whole."""
    def estate(budget: int) -> dict[str, list[dict[str, typing.Any]]]:
        rows = register_publish.read_rows(timeout=REQUEST_TIMEOUT_SECONDS, tables=hold_tables(),
                                          budget=budget)
        _ages.clear()
        return rows

    def leases(budget: int) -> dict[str, list[dict[str, typing.Any]]]:
        rows = estate_publish.read_rows(sets=["sweep_leases"], budget=budget)
        _lease_ages.clear()
        return rows
    return _held.newest(estate), _leases_held.newest(leases)


def _un(v: str | None) -> typing.Any:
    """A JSON column comes back as TEXT — the flattener serialised it."""
    if not isinstance(v, str):
        return v
    t = v.strip()
    if t[:1] in "[{" and t[-1:] in "]}":
        try:
            return json.loads(t)
        except ValueError:   # the text itself is the value
            return v
    return v


def _shape(set_name: str, row: dict[str, typing.Any]) -> dict[str, typing.Any]:
    """One store row back in its file shape, over the set's full declared column list."""
    g = {register_publish._norm_key(k): v for k, v in row.items()}
    jsons = estate_publish.JSON_COLUMNS.get(set_name, ())
    out = {}
    for c in estate_publish.COLUMNS[set_name]:
        v = g.get(register_publish._norm_key(c))
        out[c] = _un(v) if c in jsons else v
    return out


def _set(set_name: str, fresh: bool = False, rows: dict[str, list[dict[str, typing.Any]]] | None = None) -> list[dict[str, typing.Any]]:
    """`rows`, where a caller hands them, are shaped instead of the hold's: the `register`
    job's grade reads the store directly and never through a hold."""
    return [_shape(set_name, r)
            for r in ((_rows(fresh) if rows is None else rows).get(set_name) or [])]


# ── the six hand-maintained register kinds ─────────────────────────────────────────────

def things(fresh: bool = False, rows: dict[str, list[dict[str, typing.Any]]] | None = None) -> list[dict[str, typing.Any]]:
    return _set("things", fresh, rows)


def networks(fresh: bool = False, rows: dict[str, list[dict[str, typing.Any]]] | None = None) -> list[dict[str, typing.Any]]:
    return _set("networks", fresh, rows)


def endpoints(fresh: bool = False, rows: dict[str, list[dict[str, typing.Any]]] | None = None) -> list[dict[str, typing.Any]]:
    return _set("endpoints", fresh, rows)


def artefacts(fresh: bool = False, rows: dict[str, list[dict[str, typing.Any]]] | None = None) -> list[dict[str, typing.Any]]:
    return _set("artefacts", fresh, rows)


def services(fresh: bool = False, rows: dict[str, list[dict[str, typing.Any]]] | None = None) -> list[dict[str, typing.Any]]:
    return _set("services", fresh, rows)


def credentials(fresh: bool = False, rows: dict[str, list[dict[str, typing.Any]]] | None = None) -> list[dict[str, typing.Any]]:
    return _set("credentials", fresh, rows)


# ── the estate catalog ─────────────────────────────────────────────────────────────────

def catalog(fresh: bool = False) -> dict[str, typing.Any]:
    """`{"as_of":..., "kinds":[...], "entries":[...]}` — the document estate.py loads.

    The declared kinds and the document's as_of come back off the `$kinds` sentinel row
    and the row itself is filtered out, so a caller sees the catalog and never the
    bookkeeping. A kind declared with zero entries survives this round trip, which is the
    whole reason the sentinel exists: estate.py shows such a kind as zero rather than
    dropping it, and deriving the list from the entries present would have made that
    impossible to express.
    """
    rows = _set("entries", fresh)
    kinds, as_of, entries = [], None, []
    for r in rows:
        if r.get("key") == estate_publish.KINDS_ROW_KEY:
            kinds = list(((r.get("attrs") or {}).get("kinds")) or [])
            as_of = r.get("as_of")
            continue
        entries.append({
            "kind": r.get("kind"), "key": r.get("key"), "name": r.get("name"),
            "as_of": r.get("as_of"), "register_ref": r.get("register_ref"),
            "relations": r.get("relations") or [], "attrs": r.get("attrs") or {},
            "gaps": r.get("gaps") or [], "source": r.get("source"),
        })
    if not kinds:
        # A catalog whose declared kinds are missing is not a catalog with no kinds — the
        # sentinel row was not written, or was written and lost. Say which fact is absent
        # rather than serving an entry list under an empty declaration.
        raise StoreUnavailable(
            f"the store holds {len(entries)} catalog entries and no "
            f"'{estate_publish.KINDS_ROW_KEY}' row, so the declared kinds and the "
            f"document's as_of are not in it. The kinds are a document-level fact with no "
            f"column of its own and that row is where it lives.")
    return {"as_of": as_of, "kinds": kinds, "entries": entries}


# ── the sweep ──────────────────────────────────────────────────────────────────────────

def sweep_macs(fresh: bool = False) -> list[dict[str, typing.Any]]:
    return _set("sweep_macs", fresh)


def sweep_leases(fresh: bool = False) -> typing.Any:
    return _set("sweep_leases", fresh)


def sweep_identity(fresh: bool = False) -> list[dict[str, typing.Any]]:
    """`ha_sweep_identity` — mac, model, serial, identity_note, as_of, source."""
    return _set("sweep_identity", fresh)


def lease_rows_by_mac(fresh: bool = False) -> dict[str, list[dict[str, typing.Any]]]:
    """{MAC: [lease rows]} in the lease table's order — site, then address — for the
    composition's address rule: the lease at the sweep row's site, then any lease."""
    held = _leases_rows(fresh).get("sweep_leases")
    if held is None:
        raise StoreUnavailable("the store answered without a 'sweep_leases' set")
    out: dict = {}
    for r in sorted((_shape("sweep_leases", r) for r in held), key=_address_order):
        mac = (r.get("mac") or "").upper()
        if mac and r.get("address"):
            out.setdefault(mac, []).append(r)
    return out


_lease_cache: dict[str, typing.Any] = {"at": 0.0, "map": None}
# ONE TABLE, HELD THE SAME WAY — a lease read is the same door and the same ~7s.
_leases_held = store_cache.Held(
    name="estate-store-leases",
    read=_read_leases,
    unavailable=lambda why: StoreUnavailable(
        f"the lease table {why}. Addresses are read from ha_sweep_lease and "
        f"from nowhere else."),
    log=_log, ttl=LEASES_TTL_SECONDS, budget=LEASES_BUDGET_SECONDS,
    floor=REQUEST_TIMEOUT_SECONDS, ceiling=LEASES_CEILING_REQUESTS_A_DAY,
    request_timeout=REQUEST_TIMEOUT_SECONDS, requests_per_attempt=1)


def _leases_rows(fresh: bool = False) -> dict[str, list[dict[str, typing.Any]]]:
    return _leases_held.fresh() if fresh else _leases_held.get()


def _address_order(r: dict[str, typing.Any]) -> tuple[str, tuple[int, int, int, int]] | tuple[typing.Any | str, tuple[int, ...]]:
    """(site, address as numbers) — the order the lease FILES were written in."""
    a = r.get("address") or ""
    parts = a.split(".")
    num = tuple(int(p) for p in parts) if len(parts) == 4 and all(p.isdigit() for p in parts) \
        else (999, 0, 0, 0)
    return (r.get("site") or "", num)


def lease_addresses(fresh: bool = False) -> dict[str, str]:
    """MAC -> IP, the map every composition resolves an address through.

    `register._leases()` reads THIS. The store is the only authority.

    ITS OWN NARROW READ, NOT `_rows()`. `_rows()` pages all ten tables, and this map sits on
    the composition path that `/v1/act` and `/v1/state` use — one table is what that path
    needs, so one table is what it reads. Same TTL as the rest of this module: a lease moves
    when the router hands it out, and the sweep observes that nightly.

    ONE MAC WITH TWO LEASES (a server can hold a static and a dynamic one) resolves this way:
    rows ordered by site, then by address, last one wins.

    MACs are upper-cased for the reason they always were: the router serves one spelling
    and the overlay another, and a map keyed inconsistently loses an address silently.

    Raises StoreUnavailable, never an empty map, when the store does not answer — the
    caller decides what an address it cannot resolve costs.
    """
    held = _leases_rows(fresh).get("sweep_leases")
    if held is None:
        raise StoreUnavailable("the store answered without a 'sweep_leases' set")
    rows = sorted((_shape("sweep_leases", r) for r in held), key=_address_order)
    out = {}
    for r in rows:
        mac, ip = (r.get("mac") or "").upper(), r.get("address")
        if mac and ip:
            out[mac] = ip
    _lease_cache.update(at=time.time(), map=out)
    return dict(out)


# ── the one set that cannot move yet ───────────────────────────────────────────────────

def item_types(fresh: bool = False) -> list[dict[str, typing.Any]]:
    """The classifier's 21 rules, from the store. The exclusion list is filtered back out.

    THE `$excluded` ROW IS NOT A TYPE and never reaches a caller: it carries the match
    strings that are deliberately NOT home automation, as a sentinel row (the same
    convention as the catalog's `$kinds`), so the page can SHOW an exclusion as a decision
    instead of dropping those devices silently. `excluded()` serves it on purpose.
    """
    return [r for r in _set("item_types", fresh)
            if r.get("type") != estate_publish.ITEM_TYPES_EXCLUDED_KEY]


def item_types_excluded(fresh: bool = False) -> dict[str, typing.Any]:
    """The exclusion list, off its sentinel row: {"note": ..., "match": [...]}.

    Named rather than folded into item_types(), because "these are the kinds of thing we
    classify" and "these are the things we decided are not ours" are different facts and a
    caller that wanted the second would otherwise have to know about a `$` convention.
    """
    for r in _set("item_types", fresh):
        if r.get("type") == estate_publish.ITEM_TYPES_EXCLUDED_KEY:
            return {"note": r.get("note"), "match": r.get("match") or []}
    raise NotInStore(
        f"the store holds no '{estate_publish.ITEM_TYPES_EXCLUDED_KEY}' row, so the classifier's exclusion list is not in it — "
        "and an empty exclusion list and a missing one are different facts.")


def counts(fresh: bool = False) -> dict[str, typing.Any]:
    return {k: len(v) for k, v in _rows(fresh).items()}


def hold_state() -> dict[str, dict[str, typing.Any]]:
    """What each hold in this module has and what its last read did — a verdict, never rows.

    Read by /actuator/health so a WARMING process can say so without composing anything. It
    exists because a signal that covers the register composition only says ready while the
    estate store has not warmed, and a slow /v1/estate then fails the deploy gate's budget. A
    "ready" that means "one of my three holds is filled" is not ready.
    """
    return {
            "estate-store": _held.state(),
            "estate-store-leases": _leases_held.state(),
    }
