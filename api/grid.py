"""The category grid — one row per device category, one home beside a second.

This is the door that owns the data; whatever surface renders it renders this JSON and holds
no second copy of any fact in it.

NOTHING HERE IS A LIST. Every name in the output comes from a file that already owns it:

    the categories      the `type` of each row register.devices() composes, which is
                        item-types.json's `register_type` — so a category exists here the
                        day the classifier places a device in it, and not before
    the labels          the device_type row's `label` — one row per category, so the name is
                        owned once (item-types.json's page types are many-to-one onto these)
    the headline field  the device_type row's `headline` — the one reading that represents
                        the category in a cell, declared beside the fields it chooses from
    the freshness       the device_type row's per-field `freshness`, which is the machine
                        form of the `staleness` prose that was already there and measured

So adding a device to the register makes its category appear here with no edit to this file,
which tests-grid.py drills rather than asserts.

THE ONE RULE THIS PAGE MUST NOT BREAK. Every reading carries its as_of and a
flag saying whether it is a measurement or a memory. The Hue bridge answers for a lamp it
cannot hear; the PowerView gateway serves a shade's last report; an oven that lost wifi keeps
reporting its last state and says so nowhere but the timestamp. A grid that prints those
beside a live pool temperature with no mark is the least trustworthy surface in the estate on
the day it ships. `_reading()` is the only way a reading gets into this response and it
REFUSES to build one without both — a rule enforced by the constructor cannot be forgotten by
the next field added.
"""

import collections.abc
import concurrent.futures
import datetime
import json
import typing

import compose
import gateway_members
import readings
import refusals
import register

import fault_log
import homes

logger = fault_log.logger

# The three ways a value can relate to the thing it describes. Declared per field in
# the device_type rows; this is only the vocabulary and the order of trust.
FRESHNESS = {
    "live": "read from the device itself on this call — a measurement",
    "last-known": "a gateway's or a cloud's memory of the device; it outlives the device's "
                  "power and connectivity, so it is only a measurement while the device is "
                  "reachable",
    "commanded": "one-way path: what was last SENT to the device, never what it is",
    "meta": "not a reading — an identifier, or a timestamp that IS another field's as_of",
}
# Least trusted first: a cell takes the freshness of its worst reading, never its best.
_TRUST = ["commanded", "last-known", "live"]

READ_TIMEOUT_SECONDS = 20
READ_WORKERS = 12


class Unstamped(Exception):
    """A reading was built without an as_of or without a freshness flag."""


def _now() -> str:
    return datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _reading(field: str, value: bool | float, as_of: str | None, freshness: str | None) -> dict[str, typing.Any]:
    """The ONLY constructor for a reading in this response, and it refuses the unstamped.

    A test proves no reading can be serialised without a timestamp and
    a live/last-known flag. A test that greps the output proves the fields are there today;
    a constructor that raises proves they cannot be absent tomorrow. This is the second, and
    tests-grid.py drills it by calling it with each half missing.
    """
    if not as_of:
        raise Unstamped(f"reading {field!r} has no as_of — when it was read is part of what it is")
    if freshness not in FRESHNESS:
        raise Unstamped(
            f"reading {field!r} declares freshness {freshness!r}, which is not one of "
            f"{sorted(FRESHNESS)} — the device_type row owes this field a freshness")
    return {"field": field, "value": value, "as_of": as_of, "freshness": freshness}


def _labels() -> dict[str, str]:
    """category -> the name a person reads. the device_type table owns it, one row per category.

    IT CANNOT COME FROM item-types.json, and the first live grid is why. That file's page
    types are MANY-TO-ONE onto these categories — Wine cooler, Fireplace, Water heater, Bed
    control and Printer are all `appliance`; Audio, Television / streaming and Voice
    assistant are all `audio` — so a map built from it is whichever row happened to be read
    last, and the first grid served at the door put "Printer" on a row of wine
    coolers. One fact, one owner: the category's name belongs beside the category's fields.
    """
    return {t["type"]: t.get("label") or t["type"] for t in register.device_types()}


def _page_types() -> dict[str, list[str]]:
    """category -> the finer names the classifier uses for it, which a cell holding five
    kinds of appliance genuinely needs. Reported beside the label, never instead of it."""
    out: dict = {}
    for t in register._classifier()["types"]:
        if t.get("register_type"):
            out.setdefault(t["register_type"], []).append(t["type"])
    return {k: sorted(v) for k, v in out.items()}


def _types() -> dict[str, dict[str, typing.Any]]:
    return {t["type"]: t for t in register.device_types()}


def _freshness_of(type_row: dict[str, typing.Any], field: str) -> str | None:
    for s in type_row.get("state", []):
        if s["field"] == field:
            return s.get("freshness")
    return None


def _worst(freshnesses: collections.abc.Iterable[typing.Any]) -> str | None:
    """The freshness a cell inherits: the least-trusted of the readings under it."""
    present = [f for f in freshnesses if f in _TRUST]
    if not present:
        return None
    return min(present, key=_TRUST.index)


# ─────────────────────────────────────────────── the last reading, and what it may claim
#
# `?read=false` returns no live reading, and every cell empty would make a page paint nothing
# and then fill in. A cell that has ever been read carries what it said and WHEN.
#
# THIS IS NOT A CACHE AND MUST NEVER BECOME ONE. A cache serves a stale value AS IF it were
# current, and a grid that can be confidently wrong is the thing the register's per-field
# staleness exists to prevent. What is served here is a DIFFERENT CLAIM, made in the response
# rather than left to the reader: `reading` is absent, `last_reading` and `last_read_at` are
# present, and `unread` says in words that this is the last known value and not a current one.
# A consumer that renders `last_reading` as if it were live is making that mistake on its own
# evidence.
#
# IN PROCESS, DELIBERATELY, and the cost is stated rather than hidden: it lives in this
# process's memory, so a restart empties it and the first grid after a restart paints blank
# as above. The alternative — a file — is a declared path every ground must provide
# (an application must not know its environment), and buying a nicer first
# paint with another placement dependency is not a trade worth making before anyone has asked
# for it. If the blank-after-restart matters, that is the change to make, and it is small.
#
# NOTHING IS EVICTED and nothing needs to be: one entry per device, a few hundred devices,
# and the register is the only thing that can add a key.
_LAST: dict = {}


def _remember(row: dict[str, typing.Any]) -> None:
    """Keep a successful reading so `read=false` has something true to say about this cell."""
    if row.get("reading") is None:
        return
    _LAST[row["key"]] = (row["reading"], datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds"))


def _cell(device: dict, **reading: typing.Any) -> dict:
    """A device's row: what it is, and `reading`, what was read of it."""
    return {
        "name": device["name"],
        "key": device["key"],
        # THE CELL'S OWN ADDRESS, so a caller filling cells one at a time never has to build
        # one. It is keyed, not named, because several Lutron outputs can all be
        # called `Zone 01` in the processor's own program and a name cannot express them.
        "state_url": f"/v1/state/by-key/{device['key']}",
        "room": device.get("room"),
        "house": device.get("house"),
        "model": device.get("model"),
        "serial": (device.get("ids") or {}).get("serial"),
        # The hover reads model and serial. Where one is
        # absent this says why, so the hover never renders a blank — a blank reads as the
        # estate not knowing, and the truth is almost always that nobody wrote it down or
        # that the vendor's wire carries no such field.
        "identity_note": device.get("identity_note"),
        "reading": None,
        **reading,
    }


def _structure_only(device: dict[str, typing.Any]) -> dict[str, typing.Any]:
    """The row `read=false` serves: no driver is called, and the last reading is offered as
    what it is."""
    row = _cell(device, unread="not read: this request asked for structure only",
                unread_scope="request", last_reading=None, last_read_at=None)
    remembered = _LAST.get(device["key"])
    if remembered:
        row["last_reading"], row["last_read_at"] = remembered
        row["unread"] = (
            f"not read: this request asked for structure only. The value shown is the LAST "
            f"KNOWN one, read at {row['last_read_at']} — it is not a current reading and must "
            f"not be rendered as one.")
    return row


def _read_one(device: dict[str, typing.Any], types: dict[str, dict[str, typing.Any]]) -> dict[str, typing.Any]:
    """One device's headline reading, or the reason there is none. Never raises."""
    type_row = types.get(device["type"], {})
    headline = type_row.get("headline")
    # Whose reason `unread` is: this DEVICE's, or the category's, or null when it read.
    # Carried on every row so a consumer never has to guess how wide the sentence reaches.
    row = _cell(device, unread=None, unread_scope=None)
    if not headline:
        # A type with no state is not a failure — it is a type whose things do not report.
        #
        # THE CATEGORY'S $comment IS NOT COPIED ONTO ITS DEVICES. One sentence about one wine
        # cooler would then be served as the reason a washer or a printer
        # is not reporting. It only reads as true where a category happens to be homogeneous,
        # and `appliance` — Bed control, Fireplace, Printer, Water heater, Wine cooler — is
        # heterogeneous by construction.
        #
        # A blank says "not known". A confident wrong cause says the estate MEASURED
        # something it did not, and it is the string a person or an agent acts on tomorrow.
        # So the device says only what is true OF THE DEVICE: its own note where it has one,
        # otherwise a sentence that names the category and asserts nothing about the thing.
        # The category's own cause is still served, one level up, on `no_reading_because`.
        own = device.get("notes")
        row["unread"] = own or (
            f"no state is declared for the {device['type']!r} category — see that "
            f"category's no_reading_because for what is known about it")
        row["unread_scope"] = "device" if own else "category"
        return row
    if not device.get("routes"):
        # The register already owes every routeless device a reason — serve that
        # one rather than inventing a second sentence for it here.
        own = device.get("notes")
        row["unread"] = own or "in the register with no route"
        row["unread_scope"] = "device"
        return row
    try:
        state = readings.state_of(device)
    except refusals.Refused as e:
        row["unread"] = f"{e.reason}: {e.detail}"
        row["unread_scope"] = "device"
        return row
    except Exception as e:                                  # a driver that threw, named
        logger.exception("grid: read_one")
        row["unread"] = f"{type(e).__name__}: {e}"
        row["unread_scope"] = "device"
        return row
    # THE HELD READING'S OWN as_of: when the source last confirmed the
    # value, not when this page asked; the read time only where none is served.
    as_of = (((state.get("fields") or {}).get(headline) or {}).get("as_of") or _now())
    values = state.get("state")
    if not isinstance(values, dict):
        row["unread"] = "the driver answered with no state"
        row["unread_scope"] = "device"
        return row
    if headline not in values:
        row["unread"] = f"the driver did not return {headline!r}"
        row["unread_scope"] = "device"
        return row
    freshness = _freshness_of(type_row, headline)
    row["reading"] = _reading(headline, values[headline], as_of, freshness)
    return row


def _summary(rows: list[dict[str, typing.Any]]) -> dict[str, typing.Any]:
    """One summary naming N and the state that matters — agreement, or the exception.

    The rule is agreement-or-exception rather than a worst-case, because the purpose
    is seeing everything at once: 'all four off' is the whole cell, and 'three off, Guest
    bedroom on' is the whole cell when they disagree. Many audio devices listed in a table
    cell defeats that purpose, so the devices are carried BESIDE the summary for a
    surface that expands them.
    """
    read = [r for r in rows if r["reading"] is not None]
    unread = [r for r in rows if r["reading"] is None]
    if not read:
        return {
            "count": len(rows), "read": 0, "unread": len(unread),
            "agreeing": None, "value": None, "exceptions": [],
            "as_of": None, "freshness": None,
            "text": (f"{len(rows)} device(s), none reporting"
                     if rows else "none"),
        }

    def key(r: dict[str, typing.Any]) -> str:
        return json.dumps(r["reading"]["value"], sort_keys=True, default=str)

    counts: dict = {}
    for r in read:
        counts.setdefault(key(r), []).append(r)
    majority = max(counts.values(), key=len)
    agreeing = len(counts) == 1
    exceptions = [
        {"name": r["name"], "value": r["reading"]["value"], "as_of": r["reading"]["as_of"]}
        for group in counts.values() if group is not majority for r in group
    ]
    value = majority[0]["reading"]["value"]
    field = majority[0]["reading"]["field"]
    if agreeing:
        text = f"{len(read)} device(s), all {field} = {value!r}"
    else:
        text = (f"{len(read)} device(s), {len(majority)} with {field} = {value!r}; "
                + ", ".join(f"{e['name']} = {e['value']!r}" for e in exceptions))
    if unread:
        text += f" ({len(unread)} not reporting)"
    return {
        "count": len(rows), "read": len(read), "unread": len(unread),
        "agreeing": agreeing, "value": value, "field": field,
        "exceptions": exceptions,
        # The cell is as old as its OLDEST reading and as trustworthy as its worst one.
        "as_of": min(r["reading"]["as_of"] for r in read),
        "freshness": _worst(r["reading"]["freshness"] for r in read),
        "text": text,
    }


def _read_all(devices: list[dict], types: dict) -> dict[str, dict]:
    """{key: row}: every device read, many at a time, one that fails named in its own row."""
    with concurrent.futures.ThreadPoolExecutor(max_workers=READ_WORKERS) as pool:
        futures = {pool.submit(_read_one, d, types): d for d in devices}
        read_rows = {}
        for f in concurrent.futures.as_completed(futures, timeout=READ_TIMEOUT_SECONDS * 4):
            d = futures[f]
            try:
                read_rows[d["key"]] = f.result()
            except Exception as e:
                logger.exception("grid: _read_all")
                row = _structure_only(d)
                row["unread"] = f"{type(e).__name__}: {e}"
                row["unread_scope"] = "device"
                read_rows[d["key"]] = row
            else:
                _remember(read_rows[d["key"]])
    return read_rows


def _side(cat: str, house: str, rows: list[dict], detail: str | None) -> dict[str, typing.Any]:
    """One category in one home; `detail` is why the gateway that reports it did not answer, or None."""
    unknown = None if rows or not detail else (
        f"the gateway that reports this category did not answer, so whether "
        f"{house} holds any is not known: {detail}")
    return {
        # A category present in one house says so EXPLICITLY rather than omitting
        # the row. An absent cell and an unreachable one must not look
        # the same — that is the same rule the register applies to devices.
        "present": bool(rows),
        # ... and an UNKNOWN cell is neither of those. When the gateway that would
        # have reported this category did not answer, "no shade in this home" is not a fact
        # about the house, it is the absence of an answer — so the claim is withdrawn
        # and the reason takes its place. A renderer that prints an empty cell without
        # reading this field prints the one blank this page is not allowed to have.
        "unknown_because": unknown,
        "absent_note": None if (rows or unknown) else f"no {cat} in {house}",
        "summary": _summary(rows) if rows else None,
        "devices": rows,
    }


def _absent(categories: list[str], labels: dict, page_types: dict, unknown_detail: dict) -> list[dict]:
    """A category the classifier can produce but neither house holds today: named rather than silently absent, so the
    grid's row count is a fact about the houses and not about the classifier's vocabulary."""
    return [{"category": c, "label": labels[c],
             "page_types": page_types.get(c, []),
             # A category absent because its gateway was dark is not absent; it is unknown, and says so here too.
             "unknown_because": (f"the gateway that reports this category did not answer: {unknown_detail[c]}"
                                 if c in unknown_detail else None)}
            for c in categories]


def build(read: bool = True, houses: tuple[str, str] = homes.NAMES, include_gateway_children: bool = True) -> dict[str, typing.Any]:
    """One row per category present in any home, each with a side per home.

    `include_gateway_children=False` composes from the committed inventory alone — no shade,
    Hue lamp, Lutron zone or Somfy drape, because each of those four families is discovered
    by ASKING A GATEWAY and no gateway answers from a CI box. It exists so tests-grid.py can
    grade the shape of this answer offline; a caller who wants the houses wants the default.
    """
    # PARTIAL, AND THE LOSS IS NAMED. register.devices() refuses to answer at
    # all when one gateway is dark, which is right for a caller holding a bare list -- and
    # wrong here, because it would take the whole grid to 503 for as long as one hub is off
    # the network, hiding every device that has nothing behind it. This page's entire
    # premise is that a cell with nothing in it is never a blank, so it is the one caller
    # that can be told the truth in parts: what composed renders, what did not is named.
    devices, unreachable = compose.devices_partial(
        include_shades=include_gateway_children, include_hue=include_gateway_children,
        include_lutron=include_gateway_children, include_somfy=include_gateway_children,
        include_enphase=include_gateway_children)
    # The grid is the houses' home automation. The register serves network gear and computers
    # too (so the population reconciles), and the classifier excludes them from this page.
    devices = [d for d in devices if d.get("type") != register.INFRASTRUCTURE_TYPE]
    # category -> the gateway failure that makes its emptiness UNKNOWN rather than a fact.
    unknown_detail = {cat: u["detail"] for u in unreachable for cat in u["categories"]}
    types = _types()
    labels = _labels()
    page_types = _page_types()

    present = sorted({d["type"] for d in devices if d.get("type")})
    by_cat = {c: [d for d in devices if d.get("type") == c] for c in present}

    if read:
        read_rows = _read_all(devices, types)
    else:
        read_rows = {
            d["key"]: _structure_only(d) for d in devices
        }

    out = []
    for cat in present:
        type_row = types.get(cat, {})
        sides = {}
        for house in houses:
            rows = [read_rows[d["key"]] for d in by_cat[cat] if d.get("house") == house]
            sides[house] = _side(cat, house, rows, unknown_detail.get(cat))
        out.append({
            "category": cat,
            "label": labels.get(cat, cat),
            # The finer names the classifier places into this category. One row, five kinds
            # of thing, is a fact about the cell rather than a defect to hide.
            "page_types": page_types.get(cat, []),
            "headline": type_row.get("headline"),
            "no_reading_because": (None if type_row.get("headline")
                                   else type_row.get("$comment")
                                   or "this device type declares no state"),
            "houses": sides,
        })

    return {
        "generated_at": _now(),
        "houses": list(houses),
        "read": read,
        # Every gateway that did not answer, with its own error and the categories it fills.
        # Empty is the normal case and is served anyway: a consumer must be able to tell
        # "nothing was lost" from "this build never checked".
        "unreachable": unreachable,
        # The gateways another server owns: their devices are here as stored, each unread with
        # `not-owner`, and the server that owns them has their readings.
        "another_servers": gateway_members.another_servers(),
        "categories": out,
        "declared_but_absent": _absent(sorted(set(labels) - set(present)), labels, page_types, unknown_detail),
        "freshness_vocabulary": FRESHNESS,
    }
