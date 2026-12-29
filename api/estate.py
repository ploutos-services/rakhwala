"""The estate catalog — the container the register's ten kinds sit inside.

A catalog for a household — several homes and the entities around them — starting with an
inventory.

WHAT THIS IS. Seven kinds — estate, party, property, area, system, account, vendor —
each entry owned, each describing itself, related to the others by EXPLICIT links. That
is the Backstage shape: a catalog of kinds with owners and relations, not an
instruction to run Backstage.

WHAT THIS DELIBERATELY IS NOT. It STORES no devices, things, networks, credentials or
endpoints. Those are the register's ten kinds and the register owns them: one fact, one
owner. A `system` entry POINTS at the register with `register_ref` and never restates a
row — the index reaches rows by
descent instead of copying them.

SHOWING IS NOT STORING, and the difference is the whole design. An eighth kind, `device`,
is GENERATED from the register on every request. Nothing
is written to the store, so there is no second copy to drift; the catalog gained a view, not a
duplicate. The rule was never "do not show devices" — it was "do not hold them twice".

WHAT IT DOES NOT SETTLE. What the inventory is for. Nothing here designs a purpose onto it.

THE GAPS ARE PART OF THE INVENTORY, NOT MISSING FROM IT. Every entry carries `gaps[]`.
There are no unknowns — only things not yet found — so a thing that could not
be established is written on the entry that should have carried it, in plain words
("this generator has never been located"), never as a blank and never as "unknown".

A REFUSAL, NOT AN EMPTY LIST. If the catalog cannot be read this raises,
and the route answers 503. A catalog that renders empty reads exactly like a household
with nothing in it.
"""

import typing

import estate_store

import fault_log
import homes

logger = fault_log.logger


class NotConfigured(Exception):
    """The catalog cannot be obtained. Named, never a silent empty."""


def _load() -> dict[str, typing.Any]:
    """The catalog document, READ FROM THE STORE, the one store.

    NO CACHE HERE, deliberately: estate_store already caches the store read and can be told
    `fresh`, so a second cache in front of it would serve a document nothing could
    invalidate — the store would move and this door would keep answering yesterday.

    NO FALLBACK EITHER. estate_store raises StoreUnavailable by name when the store does
    not answer, and that travels as NotConfigured rather than being turned into an empty
    catalog: "the store is unreachable" and "the estate has no entries" are opposite facts
    and they must not render the same.
    """
    try:
        return estate_store.catalog()
    except estate_store.StoreUnavailable as e:
        raise NotConfigured(str(e)) from e


# --------------------------------------------------------------- devices, generated
#
# THE DEVICES ARE GENERATED HERE, NEVER STORED HERE. The docstring above says this file
# holds no devices because the register owns them, and that is still true: these entries
# are RENDERED from the register at request time and nothing is written to the store.
# The rule was never "the catalog must not show devices" — it was "the catalog must not
# hold a second copy of them". A generated view has no second copy to go stale.
#
# A viewer that prints whatever the door serves shows a new kind, with its attributes,
# on the pages that already exist.
#
# WHAT THIS COSTS, and it is why the failure is handled rather than propagated: the
# register composes live from the PowerView gateway and both Hue bridges. One asleep
# bridge would otherwise take the whole estate page down — including the parts that have
# nothing to do with devices. So a register that cannot answer degrades to a NAMED
# notice: the device kind reports why it is empty, in plain words, and everything else
# still renders. Empty-and-explained, never empty-and-silent.

_DEVICE_CACHE: dict[str, typing.Any] = {"at": 0.0, "entries": [], "notice": None}
_DEVICE_TTL_SECONDS = 60


def _device_entries() -> typing.Any:
    """One catalog entry per device the register knows, built on the fly."""
    import time

    now = time.time()
    if now - _DEVICE_CACHE["at"] < _DEVICE_TTL_SECONDS:
        return _DEVICE_CACHE["entries"], _DEVICE_CACHE["notice"]

    entries, notice = [], None
    try:
        import compose

        for d in compose.devices():
            net, ids = d.get("network") or {}, d.get("ids") or {}
            routes = d.get("routes") or []
            entry_ = {
                "kind": "device",
                "key": "device:" + d["key"],
                "name": d["name"],
                "relations": ([{"type": "in", "target": homes.entry_of(d.get("house"))}]
                              if homes.entry_of(d.get("house")) else []),
                "attrs": {
                    # The three he named first, first.
                    "ip": net.get("ip"),
                    "mac": ids.get("mac"),
                    "house": d.get("house"),
                    "room": d.get("room"),
                    "device_type": d.get("type"),
                    "vendor": d.get("vendor"),
                    "model": d.get("model"),
                    "firmware": d.get("firmware"),
                    "serial": ids.get("serial"),
                    "dhcp_hostname": ids.get("dhcp_hostname"),
                    "gateway_id": ids.get("gateway_id"),
                    "vendor_id": ids.get("vendor_id"),
                    "segment": net.get("segment"),
                    "via": d.get("via"),
                    "controllable": d.get("controllable"),
                    # Not "how to call it" — just whether anything can, and through what.
                    "routes": ", ".join(
                        f"{r['kind']}" + (f" ({r['driver']} @ {r['address']})"
                                          if r.get("driver") else "")
                        for r in routes) or None,
                    "notes": d.get("notes"),
                },
                "gaps": [],
                # The pointer, exactly as a system entry does it: reach the row, never
                # restate it. A reader who wants live state goes to the register's door.
                # AN ARRAY, like every other kind's: a field served as two types — a string
                # here, a list elsewhere — breaks a consumer. One element is still a list; a
                # consumer writes one line and is right on every kind.
                "register_ref": [f"/v1/register/devices#{d['key']}"],
                "source": "rakhwala's register, composed live from the sweep inventory and each "
                          "gateway that owns its own devices",
                "as_of": None,
            }
            entries.append(entry_)
    except Exception as e:   # every failure below becomes a named notice
        logger.exception("estate: device_entries")
        notice = (f"rakhwala could not compose the device list just now: {type(e).__name__}: {e}. "
                  f"The register asks the gateways at read "
                  f"time, so one of them not answering empties this kind and nothing else. "
                  f"This is a report about rakhwala, not about the home.")
        entries = []

    _DEVICE_CACHE.update({"at": now, "entries": entries, "notice": notice})
    return entries, notice


def _entries() -> list[dict[str, typing.Any]]:
    return _load()["entries"] + _device_entries()[0]


def _declared_kinds() -> list[str]:
    """`device` is a kind of this catalog even when the register cannot answer — a kind
    that vanishes when its source is unreachable would read as an estate with no devices
    in it."""
    return list(_load()["kinds"]) + ["device"]


def kinds() -> dict[str, typing.Any]:
    """The declared kinds, each with its count. A declared kind holding zero entries
    is shown as zero rather than dropped — the difference between 'nothing of this kind
    exists' and 'nobody has looked' is the whole point of declaring the kind."""
    counts = {k: 0 for k in _declared_kinds()}
    for e in _entries():
        counts[e["kind"]] = counts.get(e["kind"], 0) + 1
    notice = _device_entries()[1]
    out = {
        "kinds": [{"kind": k, "entries": n} for k, n in counts.items()],
        "as_of": _load().get("as_of"),
    }
    if notice:
        out["notice"] = notice
    return out


def everything() -> typing.Any:
    doc = _load()
    rows = _entries()
    out = {
        "as_of": doc.get("as_of"),
        "kinds": _declared_kinds(),
        "count": len(rows),
        "entries": rows,
    }
    notice = _device_entries()[1]
    if notice:
        out["notice"] = notice
    return out


def of_kind(kind: typing.Any) -> typing.Any:
    if kind not in _declared_kinds():
        raise KeyError(kind)
    out = {"kind": kind, "entries": [e for e in _entries() if e["kind"] == kind]}
    notice = _device_entries()[1]
    if kind == "device" and notice:
        out["notice"] = notice
    return out


def entry(key: str) -> typing.Any:
    """One entry with its relations resolved BOTH ways.

    `relations` is what the entry declares. `related_by` is every other entry that
    points AT it — derived here rather than written twice, because a link maintained at
    both ends is a link that will disagree at one end.
    """
    hit = next((e for e in _entries() if e["key"] == key), None)
    if hit is None:
        raise KeyError(key)
    inbound = [
        {"type": r["type"], "from": e["key"], "name": e["name"], "kind": e["kind"]}
        for e in _entries()
        for r in e.get("relations", [])
        if r["target"] == key
    ]
    out = dict(hit)
    out["related_by"] = inbound
    return out


def gaps() -> dict[str, typing.Any]:
    """Every gap in the catalog, with the entry that owns it.

    This is the work list. It exists as its own door because a gap written inside an
    entry nobody opens is a gap nobody reads — and these are the failures to find,
    which is exactly the list that should be easy to ask for.
    """
    rows = [
        {"key": e["key"], "kind": e["kind"], "name": e["name"], "gap": g}
        for e in _entries()
        for g in e.get("gaps", [])
    ]
    return {"count": len(rows), "gaps": rows}
