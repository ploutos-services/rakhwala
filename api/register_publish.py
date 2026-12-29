"""The register's writer and reader: its five tables saved whole, a row at a time, and got back
(design rakhwala-khajana, section 2). How a row is kept is keep.py's; this module knows what the
register's rows are, and refuses in PublishError's words.

THE CALLER FLATTENS: a composed device becomes its row and its route rows here.

WHAT IS DROPPED, and how loudly:

    $-prefixed keys ($comment, $probe_note)   annotations by declaration — $comment maps
                                              to the one column declared for it
                                              (device_types.comment), the rest drop silently
    any OTHER unknown key                     REPORTED per set — a new register field needs
                                              a column in schema.json's `tables`
"""

import collections.abc
import json
import re
import typing

import keep
import keep_said
import keep_wire

Row = dict[str, typing.Any]      # a row of the register, or a part of one

DEVICE_COLUMNS = ("key", "name", "house", "room", "type", "vendor", "model", "firmware",
                  "mac", "serial", "gateway_id", "dhcp_hostname", "vendor_id",
                  "network_segment", "ip", "ip_kind", "reachable_from", "via",
                  "controllable", "gateway", "notes", "identity_note")
# THE COLUMNS ARE schema.json's (`tables`), read through keep.py, so the publish, the flattener, the
# unknown-key note and the store reader cannot each keep their own list.
ROUTE_COLUMNS = keep.columns("ha_device_route")

DRIVER_COLUMNS = keep.columns("ha_driver")
KNOWLEDGE_COLUMNS = ("subject", "fact", "probe", "measured", "source", "superseded_by")

# The register's columns whose TEXT is JSON: the flattener serialises and the reader parses.
_JSON_COLUMNS = {"reachable_from", "state", "actions", "calls", "limits"}


def _json_kind(table: str) -> frozenset[str]:
    """The columns that travel as an object, never as text."""
    return frozenset(c for c, v in keep.tables()[table]["columns"].items()
                     if v.get("type") == "json" and v.get("class") != "store-assigned")


DRIVER_JSON_KIND = _json_kind("ha_driver")


class PublishError(Exception):
    """A refusal the operator can act on — its message names what and why."""


class ListChanged(PublishError):
    """Somebody saved a row of the register after this publish began: compose again and publish that."""


# THE KEY IS THE ROLE'S. The api's process gets the register and saves none of it; the
# jobs save it. The api says which it is (main.py sets READ_ONLY): a process presents the key its
# role declares, and never chooses by which value happens to be placed.
READ_ONLY = False


def role() -> str:
    return "api" if READ_ONLY else "jobs"


def _asked(act: collections.abc.Callable[..., typing.Any], *a: typing.Any, **k: typing.Any) -> typing.Any:
    """One call of keep.py's, its refusals in this module's words."""
    try:
        return act(*a, role=role(), **k)
    except keep_wire.KeepError as e:
        raise PublishError(str(e)) from e


class StoreRefused(Exception):
    """The store answered, and refused this caller for who it is."""


def store_usable(timeout: int = 15) -> list[typing.Any]:
    """Does the store this ground names admit rakhwala, and hold its kinds as they are declared
    here? Returns the sentences that are wrong, none when all is right. Raises StoreRefused where
    the key is refused, and PublishError where nothing answers: the wire is never blamed on the key."""
    try:
        return keep.undescribed(role=role(), timeout=timeout)
    except keep_wire.Refused as e:
        raise StoreRefused(f"{e} — a key that is placed is not yet a key that is known") from e
    except keep_wire.KeepError as e:
        raise PublishError(str(e)) from e


def describe_kinds() -> list[str]:
    """Tell khajana every kind this build keeps. Told again it changes nothing."""
    return _asked(keep.describe)


def _dumps(v: typing.Any) -> str | None:
    return None if v is None else json.dumps(v, ensure_ascii=False)


_OWN_CELLS = ("key", "name", "house", "room", "type", "vendor", "model", "firmware", "via", "controllable", "gateway", "notes", "identity_note")


def flatten_device(d: Row, dropped: Row) -> tuple[Row, list[Row]]:
    """One register device row -> (ha_device row, its ha_device_route rows)."""
    ids, net = d.get("ids") or {}, d.get("network") or {}
    row = {c: d.get(c) for c in _OWN_CELLS}
    row.update({c: ids.get(c) for c in ("mac", "serial", "gateway_id", "dhcp_hostname", "vendor_id")})
    row.update(network_segment=net.get("segment"), ip=net.get("ip"), ip_kind=net.get("ip_kind"),
               reachable_from=_dumps(net.get("reachable_from")))
    _note_unknown("devices", d, {"ids", "network", "routes", *_OWN_CELLS}, dropped)
    routes = []
    for r in d.get("routes") or []:
        routes.append({c: (d.get("key") if c == "device_key" else r.get(c)) for c in ROUTE_COLUMNS})
        _note_unknown("routes", r, set(ROUTE_COLUMNS) - {"device_key"}, dropped)
    return row, routes


def flatten_type(t: Row, dropped: Row) -> Row:
    row = {c: t.get(c) for c in ("type", "headline", "label")}
    row["state"] = _dumps(t.get("state"))
    row["actions"] = _dumps(t.get("actions"))
    row["comment"] = t.get("$comment")
    # `sleeps` IS CURATED: sent where the row carries it, which
    # is where the store served it — a store without the column is never sent one.
    if "sleeps" in t:
        row["sleeps"] = t["sleeps"]
    _note_unknown("device_types", t,
                  {"type", "headline", "label", "state", "actions", "sleeps"},
                  dropped)
    return row


def flatten_driver(d: Row, dropped: Row) -> Row:
    row = {c: (_dumps(d.get(c)) if c in _JSON_COLUMNS else d.get(c)) for c in DRIVER_COLUMNS}
    for c in DRIVER_JSON_KIND:
        if isinstance(row.get(c), str):
            raise PublishError(f"driver {d.get('driver')!r}: `{c}` is of the store's json "
                               f"kind and travels as an object, not as text")
    _note_unknown("drivers", d, set(DRIVER_COLUMNS), dropped)
    return row


def flatten_knowledge(k: Row, dropped: Row) -> Row:
    row = {c: k.get(c) for c in KNOWLEDGE_COLUMNS}
    _note_unknown("knowledge", k, set(KNOWLEDGE_COLUMNS), dropped)
    return row


def _note_unknown(set_name: str, obj: Row, known: set[str], dropped: Row) -> None:
    for k in obj:
        if k not in known and not k.startswith("$"):
            dropped.setdefault(set_name, set()).add(k)


def compose_sets(devices: list[Row] | tuple[typing.Any, ...], device_types: list[Row], drivers: list[Row],
                 knowledge: list[Row] | tuple[dict[str, str]]) -> tuple[dict[str, list[Row]], dict[str, list[str]]]:
    """The five row-sets in the door's body shape, plus what was dropped, named.

    Takes the register's own composed rows and the three curated files' rows — the same
    authorities the export draws from — and returns
    ({sets}, {set: dropped keys}).
    """
    dropped: dict = {}
    dev_rows, route_rows = [], []
    for d in devices:
        row, routes = flatten_device(d, dropped)
        dev_rows.append(row)
        route_rows.extend(routes)
    sets = {
        "devices": dev_rows,
        "routes": route_rows,
        "device_types": [flatten_type(t, dropped) for t in device_types],
        "drivers": [flatten_driver(d, dropped) for d in drivers],
        "knowledge": [flatten_knowledge(k, dropped) for k in knowledge],
    }
    return sets, {k: sorted(v) for k, v in dropped.items()}


def reach_refusals(routes: list[Row], reach_keys: set[str]) -> list[typing.Any]:
    """Every route that names no reach, or a reach with no row — each a refusal, by name
    (a route with no `reach`, or a `reach` with no row, is a publish refusal).

    `routes` are route rows (a `device_key` and the route's own columns) or composed routes
    carrying `device_key`; `reach_keys` the keys the store's reach table holds.
    """
    out = []
    for r in routes:
        where = f"{r.get('device_key')} {r.get('kind')}/{r.get('driver')}"
        reach = r.get("reach")
        if not reach:
            out.append(f"route {where} names no reach")
        elif reach not in reach_keys:
            out.append(f"route {where} names reach {reach!r}, which has no row")
    return out


def held_lists(timeout: int = 60) -> dict[str, tuple[list[Row], str]]:
    """What the store holds of the five tables, and each list's mark: got BEFORE composing, so a
    row a person puts in meanwhile makes the publish be composed again and is never removed."""
    return _asked(keep.lists, SETS_TO_TABLE.values(), timeout=timeout)


# What names one row of a set, for the rows a publish leaves out.
_ROW_KEY = {"devices": lambda r: r.get("key"), "routes": lambda r: r.get("device_key"),
            "device_types": lambda r: r.get("type"), "drivers": lambda r: r.get("driver"),
            "knowledge": lambda r: (r.get("subject"), r.get("fact"))}


def publish(sets: dict[str, list[Row]], devices: list[Row] | tuple[typing.Any, ...],
            held: dict[str, tuple[list[Row], str]] | None = None, echo_rows: bool = False, timeout: int = 120) -> dict[str, Row]:
    """Save the five tables whole, together or not at all. Returns {set: {written, retired, left,
    table}}, with `rows`, what the store then holds, where `echo_rows` asks. Raises ListChanged
    when a row was saved after `held` was got, and PublishError on any other refusal.

    A ROW THAT BREAKS ITS SHAPE IS NOT SAVED, and the store keeps what it holds for it; a device
    goes with its routes. `left` is {the row's key: why}. `devices` are the composed rows the sets
    were made of: a device's shape is the composed one."""
    import register_validate
    held = held_lists() if held is None else held
    came = {k: v for k, v in sets.items() if k in SETS_TO_TABLE}
    ungraded = ({_ROW_KEY[k](r) for k in ("devices", "routes") for r in came.get(k) or []}
                - {d.get("key") for d in devices})
    odd = [k for k in (d.get("key") for d in devices) if not isinstance(k, str)]
    if odd:
        raise PublishError(f"a device's key is a text, and these are not: {odd[:5]}")
    if ungraded:
        raise PublishError(f"not composed, so not graded: {', '.join(sorted(map(str, ungraded))[:5])}")
    left = register_validate.rows_that_do_not_fit(came, devices)
    left["routes"] = left["devices"]
    known = {k: [r for r in v if _ROW_KEY[k](r) not in left[k]] for k, v in came.items()}
    set_of = {keep.table_of(t): k for k, t in SETS_TO_TABLE.items()}
    try:
        got = keep.publish({SETS_TO_TABLE[k]: v for k, v in known.items()}, held, role=role(),
                           timeout=timeout,
                           stays=lambda t, r: _ROW_KEY[set_of[t]](r) in left[set_of[t]])
    except keep_wire.Clash as e:
        if any("list changed" in str(w.get("reason")) for w in e.why):
            raise ListChanged(str(e)) from e
        raise PublishError(str(e)) from e
    except keep_wire.KeepError as e:
        raise PublishError(str(e)) from e
    out = {k: {**got[keep.table_of(SETS_TO_TABLE[k])], "table": keep.table_of(SETS_TO_TABLE[k]),
               "left": {} if k == "routes" else left[k],
               "unsent": len(came[k]) - len(known[k])}
           for k in known}
    if echo_rows:
        rows = read_rows(tables={k: SETS_TO_TABLE[k] for k in known})
        for k in known:
            out[k]["rows"] = rows[k]
    return out


SETS_TO_TABLE = {"devices": "haDevice", "routes": "haDeviceRoute",
                 "device_types": "haDeviceType", "drivers": "haDriver",
                 "knowledge": "haKnowledge"}


def _fits(table: str, row: Row, whole: bool) -> None:
    """Refuse a write that breaks the shape of its table's rows, before anything is sent."""
    import register_validate
    try:
        if keep.kind_of(table) == "said":
            raise PublishError("a person's words are saved through the row they speak of")
        # AS THE STORE WILL HOLD IT: a number is cut to a whole one, a text may be read as JSON.
        stored = keep.row_of(table, keep.thing_of(table, row))
        why = register_validate.write_refusals(table, {c: stored[c] for c in row if c in stored}, whole)
    except (keep_wire.KeepError, register_validate.NotAvailable) as e:
        raise PublishError(str(e)) from e
    if why:
        named = {c: row.get(c) for c in keep.key_of(table) if c in row}
        raise PublishError(f"{keep.table_of(table)} {named or ''} does not fit its shape: "
                           + "; ".join(why[:3]))


def insert_row(table: str, row: dict[str, str], timeout: int = 30) -> typing.Any:
    """A row a person puts in; every cell it carries is the person's word."""
    _fits(table, row, whole=False)
    return _asked(keep.insert, table, row, timeout=timeout)


# EVERY REQUEST THE STORE IS ASKED, counted — so a check can print what it cost.
READS = keep_wire.READS


def read_rows(timeout: float = 60, tables: dict[str, str] | None = None, budget: float | None = None,
              on_table: collections.abc.Callable[..., typing.Any] | None = None, copy_ok: bool = False,
              ages: Row | None = None) -> dict[str, list[Row]]:
    """EVERY row the store holds of each table asked, {set: rows}; the register's five by default.
    A device's, a route's and a scanned MAC's row carries the person's cells over the program's,
    and `curated_columns` names them.

    `budget` bounds the WHOLE read: a caller that serves somebody passes one and is refused by
    name at it. `copy_ok` is the holds' alone: with the store's database away they may be answered
    from a copy, and `ages` is told how old."""
    return _asked(keep.rows, tables or SETS_TO_TABLE, timeout=timeout, budget=budget,
                  on_table=on_table, copy_ok=copy_ok, ages=ages)


def _norm_key(k: str | Row) -> str:
    """gateway_id and gatewayId are one column: a snapshot or a fixture may spell either."""
    return re.sub(r"[^a-z0-9]", "", str(k).lower())


def _plain(v: typing.Any) -> typing.Any:
    """1.0 and 1 are one number: the store keeps a number in one form, without spare zeros."""
    if isinstance(v, float) and v.is_integer():
        return int(v)
    if isinstance(v, dict):
        return {k: _plain(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_plain(x) for x in v]
    return v


def _norm_val(v: typing.Any) -> typing.Any:
    """Two spellings of the same value are the same value.

    JSON columns travel as TEXT (see _JSON_COLUMNS) and come back as TEXT, but the store
    may re-serialise with different spacing or key order, so a JSON-looking string is
    compared as the object it denotes. Numbers that survive a round trip as strings —
    a port, a numeric gateway id — compare by their text.
    """
    if v is None or v == "":
        return None
    if isinstance(v, bool):
        return v
    if isinstance(v, str):
        t = v.strip()
        if t[:1] in "[{" and t[-1:] in "]}":
            try:
                return json.dumps(_plain(json.loads(t)), sort_keys=True, ensure_ascii=False)
            except ValueError:   # the text itself is the value
                return t
        return t
    if isinstance(v, (int, float)):
        return str(_plain(v))
    return json.dumps(_plain(v), sort_keys=True, ensure_ascii=False)


# What identifies a row within its set, so a sent row can be matched to a stored one
# without depending on the order either side happens to return.
_IDENTITY = {"devices": ("key",), "routes": ("device_key", "kind", "driver", "address"),
             "device_types": ("type",), "drivers": ("driver",),
             "knowledge": ("subject", "fact")}

# THE COLUMNS A PERSON OWNS, as the store's models mark them. Everything else on a device is
# DISCOVERED — the sweep and the gateways own it, and it legitimately moves between one publish
# and the next.
#
# WHY THE COMPARISON HAS TO KNOW THE DIFFERENCE: a device that has been away loses its DHCP lease,
# so compose finds `ip: None` while the store still holds the old address. That is not a defect on
# either side — it is the store being older than today's sweep. A gate that reddens whenever a
# lease expires is a gate people learn to ignore.
#
# So: a curated column that differs is a PROBLEM. A discovered column that differs is
# DRIFT, counted and named, and it says the publish is older than the sweep.
_CURATED = {
    "devices": ("name", "room", "type", "controllable", "notes"),
    "routes": ("address", "preferred"),
}


def compare_rows(sets: typing.Any, stored: dict[str, list[Row]], identity: typing.Any = None,
                 curated: typing.Any = None) -> tuple[list[str], Row]:
    """What was SENT against what the store now HOLDS, column by column.

    `identity` and `curated` default to the register five's. The estate and sweep stores
    hand in their own — ONE comparison engine for every set in this application, because
    the parts of it that are hard to get right (an absent column is a null, a JSON column
    compares as its object, a green verdict carries the size of what it verified) were
    each learned from a real wrong answer and must not be re-learned in a copy.

    Returns (problems, covered) — problems is a sentence per disagreement, [] when the
    register read back whole; covered counts the rows and columns actually compared, so
    a comparison that matched nothing cannot be read as a pass. That last part is the
    point: a green verdict must carry the size of what it verified.
    """
    identity = _IDENTITY if identity is None else identity
    curated_map = _CURATED if curated is None else curated
    problems: list = []
    covered: Row = {}
    drift: dict = {}
    for name, sent in sets.items():
        if name == "allow_empty":
            continue
        rows = stored.get(name)
        if rows is None:
            problems.append(f"'{name}': the store returned no rows at all to compare")
            continue
        ident = identity[name]
        def keyof(row: Row, ident: typing.Any = ident) -> tuple[typing.Any, ...]:
            g = {_norm_key(k): v for k, v in row.items()}
            return tuple(_norm_val(g.get(_norm_key(c))) for c in ident)
        have: dict = {}
        for r in rows:
            have.setdefault(keyof(r), []).append(r)
        cells = 0
        for s in sent:
            k = keyof(s)
            got = have.get(k)
            if not got:
                problems.append(f"'{name}': sent row {k} is not in the store")
                continue
            if len(got) > 1:
                problems.append(f"'{name}': {len(got)} stored rows share identity {k}")
            g = {_norm_key(c): v for c, v in got[0].items()}
            for col, want in s.items():
                cells += 1
                a = _norm_val(want)
                # AN ABSENT COLUMN IS A NULL: a side that leaves an empty column out has not lost it.
                #
                # The real loss is the other case and it is still caught by name: a NON-NULL
                # value was sent and the store's row does not carry the column. That is the
                # gateway_id defect exactly, which is what this comparison exists for.
                if _norm_key(col) not in g:
                    if a is not None:
                        problems.append(f"'{name}'.{col}: sent {a!r} and the store's row "
                                        f"does not carry the column at all (row {k}) — the "
                                        f"value is LOST, not merely null")
                    continue
                b = _norm_val(g[_norm_key(col)])
                if a == b:
                    continue
                curated = curated_map.get(name)
                if curated is not None and col not in curated:
                    drift.setdefault(f"{name}.{col}", 0)
                    drift[f"{name}.{col}"] += 1
                    continue
                problems.append(f"'{name}'.{col} differs on row {k}: sent {a!r}, "
                                f"store holds {b!r}")
        extra = len(rows) - len(sent)
        if extra > 0:
            sent_keys = {keyof(s) for s in sent}
            names = [str(k) for k in have if k not in sent_keys]
            problems.append(f"'{name}': the store holds {extra} row(s) that were not sent: "
                            + ", ".join(names[:5]))
        covered[name] = (len(sent), cells)
    if drift:
        # NOT a problem, and said out loud rather than swallowed: a reader must be able to
        # see that the store is older than the sweep without the run going red for it.
        covered["$drift"] = drift
    return problems, covered


def gateway_id_coverage(sets: dict[str, list[Row]], stored: dict[str, list[Row]]) -> tuple[int, int]:
    """How many routes carry the vendor's own addressing id, sent and stored.

    Its own line rather than a clause inside compare_rows, because this column is the one
    the cutover would have silently LOST — 6 of the 9 values exist nowhere else on the
    flattened row — so "they agree" is not the interesting number. The interesting number
    is that it is not zero on both sides.
    """
    sent = sum(1 for r in sets.get("routes", []) if r.get("gateway_id"))
    rows = stored.get("routes") or []
    held = sum(1 for r in rows
               if _norm_val({_norm_key(k): v for k, v in r.items()}.get("gatewayid")))
    return sent, held


def check_receipt(sets: dict[str, list[Row]], receipt: dict[str, Row]) -> list[str]:
    """The receipt against what was sent — a sentence per mismatch, [] when whole.

    The door reads the receipt inside the writing transaction, so written==sent proves
    the register landed row-for-row without any read grant (the caller
    needs the expected response, not a place to look).
    """
    problems = []
    for name, rows in sets.items():
        if name == "allow_empty":
            continue
        entry = (receipt or {}).get(name)
        if not isinstance(entry, dict):
            problems.append(f"the receipt carries no entry for '{name}'")
            continue
        sent = len(rows) - entry.get("unsent", 0)
        if entry.get("written") != sent:
            problems.append(f"'{name}': sent {sent} rows, receipt says written "
                            f"{entry.get('written')}")
    return problems


def upsert_row(table: str, row: Row, timeout: int = 30) -> Row:
    """ONE ROW BY ITS KEY, the program's columns: inserted where the key is absent, never removed.
    A program's column the row leaves out becomes empty; the person's columns of a row that is
    there stay as they are. NOT A FALLBACK FOR `patch_row`: a correction DECLARES which it is for."""
    _fits(table, row, whole=True)
    return _asked(keep.upsert, table, row, timeout=timeout)


def retire_row(table: str, key: dict[str, str], timeout: int = 30) -> dict[str, str]:
    """Remove ONE row by its key, and what a person said of it."""
    return _asked(keep.retire, table, key, timeout=timeout)


def patch_row(table: str, key: dict[str, str], cells: Row, timeout: int = 30) -> Row:
    """The PERSON'S columns of the one live row `key` names."""
    _fits(table, cells, whole=False)
    return _asked(keep_said.said_by_person, table, key, cells, timeout=timeout)
