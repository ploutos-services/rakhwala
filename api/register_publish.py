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

import json
import re
import typing

import keep

import homes
from settings_folder import FOLDER

DEVICE_COLUMNS = ("key", "name", "house", "room", "type", "vendor", "model", "firmware",
                  "mac", "serial", "gateway_id", "dhcp_hostname", "vendor_id",
                  "network_segment", "ip", "ip_kind", "reachable_from", "via",
                  "controllable", "gateway", "notes", "identity_note")
# THE COLUMNS ARE schema.json's (`tables`), read through keep.py, so the publish, the flattener, the
# unknown-key note and the store reader cannot each keep their own list.
ROUTE_COLUMNS = keep.columns("ha_device_route")
TYPE_COLUMNS = ("type", "headline", "label", "state", "actions", "comment")
DRIVER_COLUMNS = keep.columns("ha_driver")
KNOWLEDGE_COLUMNS = ("subject", "fact", "probe", "measured", "source", "superseded_by")

# The register's columns whose TEXT is JSON: the flattener serialises and the reader parses.
_JSON_COLUMNS = {"reachable_from", "state", "actions", "calls", "limits"}


def _json_kind(table):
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


def role():
    return "api" if READ_ONLY else "jobs"


def _asked(act, *a, **k):
    """One call of keep.py's, its refusals in this module's words."""
    try:
        return act(*a, role=role(), **k)
    except keep.KeepError as e:
        raise PublishError(str(e)) from e


class StoreRefused(Exception):
    """The store answered, and refused this caller for who it is."""


def store_usable(timeout=15):
    """Does the store this ground names admit rakhwala, and hold its kinds as they are declared
    here? Returns the sentences that are wrong, none when all is right. Raises StoreRefused where
    the key is refused, and PublishError where nothing answers: the wire is never blamed on the key."""
    try:
        return keep.undescribed(role=role(), timeout=timeout)
    except keep.Refused as e:
        raise StoreRefused(f"{e} — a key that is placed is not yet a key that is known") from e
    except keep.KeepError as e:
        raise PublishError(str(e)) from e


def describe_kinds():
    """Tell khajana every kind this build keeps. Told again it changes nothing."""
    return _asked(keep.describe)


def _dumps(v):
    return None if v is None else json.dumps(v, ensure_ascii=False)


def flatten_device(d, dropped):
    """One register device row -> (ha_device row, its ha_device_route rows)."""
    row = {}
    for c in ("key", "name", "house", "room", "type", "vendor", "model", "firmware",
              "via", "controllable", "gateway", "notes", "identity_note"):
        row[c] = d.get(c)
    ids = d.get("ids") or {}
    for c in ("mac", "serial", "gateway_id", "dhcp_hostname", "vendor_id"):
        row[c] = ids.get(c)
    net = d.get("network") or {}
    row["network_segment"] = net.get("segment")
    row["ip"] = net.get("ip")
    row["ip_kind"] = net.get("ip_kind")
    row["reachable_from"] = _dumps(net.get("reachable_from"))
    _note_unknown("devices", d, {"ids", "network", "routes", "key", "name", "house",
                                 "room", "type", "vendor", "model", "firmware", "via",
                                 "controllable", "gateway", "notes", "identity_note"},
                  dropped)
    routes = []
    for r in d.get("routes") or []:
        routes.append({c: (d.get("key") if c == "device_key" else r.get(c))
                       for c in ROUTE_COLUMNS})
        _note_unknown("routes", r, set(ROUTE_COLUMNS) - {"device_key"}, dropped)
    return row, routes


def flatten_type(t, dropped):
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


def flatten_driver(d, dropped):
    row = {c: (_dumps(d.get(c)) if c in _JSON_COLUMNS else d.get(c)) for c in DRIVER_COLUMNS}
    for c in DRIVER_JSON_KIND:
        if isinstance(row.get(c), str):
            raise PublishError(f"driver {d.get('driver')!r}: `{c}` is of the store's json "
                               f"kind and travels as an object, not as text")
    _note_unknown("drivers", d, set(DRIVER_COLUMNS), dropped)
    return row


def flatten_knowledge(k, dropped):
    row = {c: k.get(c) for c in KNOWLEDGE_COLUMNS}
    _note_unknown("knowledge", k, set(KNOWLEDGE_COLUMNS), dropped)
    return row


def _note_unknown(set_name, obj, known, dropped):
    for k in obj:
        if k not in known and not k.startswith("$"):
            dropped.setdefault(set_name, set()).add(k)


def compose_sets(devices, device_types, drivers, knowledge):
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


def reach_refusals(routes, reach_keys):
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


def held_lists(timeout=60):
    """What the store holds of the five tables, and each list's mark: got BEFORE composing, so a
    row a person puts in meanwhile makes the publish be composed again and is never removed."""
    return _asked(keep.lists, SETS_TO_TABLE.values(), timeout=timeout)


# What names one row of a set, for the rows a publish leaves out.
_ROW_KEY = {"devices": lambda r: r.get("key"), "routes": lambda r: r.get("device_key"),
            "device_types": lambda r: r.get("type"), "drivers": lambda r: r.get("driver"),
            "knowledge": lambda r: (r.get("subject"), r.get("fact"))}


def publish(sets, devices, held=None, echo_rows=False, timeout=120):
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
    except keep.Clash as e:
        if any("list changed" in str(w.get("reason")) for w in e.why):
            raise ListChanged(str(e)) from e
        raise PublishError(str(e)) from e
    except keep.KeepError as e:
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


def _fits(table, row, whole):
    """Refuse a write that breaks the shape of its table's rows, before anything is sent."""
    import register_validate
    try:
        if keep.kind_of(table) == "said":
            raise PublishError("a person's words are saved through the row they speak of")
        # AS THE STORE WILL HOLD IT: a number is cut to a whole one, a text may be read as JSON.
        stored = keep.row_of(table, keep.thing_of(table, row))
        why = register_validate.write_refusals(table, {c: stored[c] for c in row if c in stored}, whole)
    except (keep.KeepError, register_validate.NotAvailable) as e:
        raise PublishError(str(e)) from e
    if why:
        named = {c: row.get(c) for c in keep.key_of(table) if c in row}
        raise PublishError(f"{keep.table_of(table)} {named or ''} does not fit its shape: "
                           + "; ".join(why[:3]))


def insert_row(table, row, timeout=30):
    """A row a person puts in; every cell it carries is the person's word."""
    _fits(table, row, whole=False)
    return _asked(keep.insert, table, row, timeout=timeout)


# EVERY REQUEST THE STORE IS ASKED, counted — so a check can print what it cost.
READS = keep.READS


def read_rows(timeout=60, tables=None, budget=None, on_table=None, copy_ok=False, ages=None):
    """EVERY row the store holds of each table asked, {set: rows}; the register's five by default.
    A device's, a route's and a scanned MAC's row carries the person's cells over the program's,
    and `curated_columns` names them.

    `budget` bounds the WHOLE read: a caller that serves somebody passes one and is refused by
    name at it. `copy_ok` is the holds' alone: with the store's database away they may be answered
    from a copy, and `ages` is told how old."""
    return _asked(keep.rows, tables or SETS_TO_TABLE, timeout=timeout, budget=budget,
                  on_table=on_table, copy_ok=copy_ok, ages=ages)


def _norm_key(k):
    """gateway_id and gatewayId are one column: a snapshot or a fixture may spell either."""
    return re.sub(r"[^a-z0-9]", "", str(k).lower())


def _plain(v):
    """1.0 and 1 are one number: the store keeps a number in one form, without spare zeros."""
    if isinstance(v, float) and v.is_integer():
        return int(v)
    if isinstance(v, dict):
        return {k: _plain(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_plain(x) for x in v]
    return v


def _norm_val(v):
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
            except ValueError:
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


def compare_rows(sets, stored, identity=None, curated=None):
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
    covered: dict[str, typing.Any] = {}
    drift: dict = {}
    for name, sent in sets.items():
        if name == "allow_empty":
            continue
        rows = stored.get(name)
        if rows is None:
            problems.append(f"'{name}': the store returned no rows at all to compare")
            continue
        ident = identity[name]
        def keyof(row, ident=ident):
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


def gateway_id_coverage(sets, stored):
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


def check_receipt(sets, receipt):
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


# ── ROW CORRECTIONS — the one thing a publish cannot carry ────────────────
#
# A PUBLISH WRITES THE STORE BACK TO ITSELF. The composer reads the curated overlay FROM the
# store, so a whole-set PUT cannot change a curated cell. A wrong curated value therefore has
# exactly one writer, the correction itself: a person's word, saved over the row it names by its
# key (`patch_row`).

_CORRECTIONS_PATH = FOLDER / "row-corrections.json"


def declared_corrections(path=None):
    """The corrections this build carries, as a list. Empty is the finished state.

    A missing file is EMPTY and not an error: the whole point of the file is that it
    shrinks to nothing as entries land and is then deleted.
    """
    try:
        with open(path or _CORRECTIONS_PATH, encoding="utf-8") as f:
            body = json.load(f)
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as e:
        raise PublishError(f"row-corrections.json will not read: {e}") from e
    return declared_corrections_from(body.get("corrections") or [])


def declared_corrections_from(corrections):
    """A list of corrections, validated: the same refusals the file's entries meet."""
    out = []
    for i, c in enumerate(corrections):
        # A RETIREMENT CARRIES AN ADDRESS AND NOTHING ELSE. The store's retire door takes the
        # table's natural key as its whole body and refuses any other column, so a retire
        # correction that named a column would be two instructions.
        if c.get("door") == "retire":
            if not c.get("table") or not isinstance(c.get("match"), dict) or not c["match"]:
                raise PublishError(
                    f"correction {i}: door 'retire' needs `table` and `match` — the row's "
                    f"whole natural key, which is the door's whole body")
            if c.get("columns") or c.get("column") or c.get("value") or c.get("renamed"):
                raise PublishError(
                    f"correction {i}: door 'retire' takes no columns — it retires the row "
                    f"its `match` names and changes nothing else")
            # A ROUTE MOVE'S RETIRE CARRIES THE REACH IT RETIRES: a route that
            # keeps its kind and driver keeps its key, so the retire is sent only while the
            # live row under that key holds this reach, and the post that follows it is the
            # row a later read finds.
            if "reach" in c and c.get("table") != "haDeviceRoute":
                raise PublishError(
                    f"correction {i}: a retire names `reach` only on a route row")
            # A RETIRE MAY CARRY `while`, the cells the live row holds while it is still the
            # row to retire: a route that keeps its key and its reach and changes another cell
            # is moved by a retire sent only while those cells hold, and the post after it.
            if "while" in c and (not isinstance(c["while"], dict) or not c["while"]):
                raise PublishError(
                    f"correction {i}: a retire's `while` is an object of column -> value")
            out.append(c)
            continue
        # THE POST DOOR: a person-inserted device or route row, carried whole by
        # the POST a person makes on a development ground — the one door that marks the columns it
        # writes.
        if c.get("door") == "post":
            if c.get("table") not in PERSON_TABLES:
                raise PublishError(
                    f"correction {i}: door 'post' carries a person-inserted device or route "
                    f"row, not a row of {c.get('table')!r}")
            if not isinstance(c.get("match"), dict) or not c["match"] \
                    or not isinstance(c.get("columns"), dict) or not c["columns"]:
                raise PublishError(
                    f"correction {i}: door 'post' needs `match` — the row's whole key — and "
                    f"`columns`, the cells the POST carries beside it")
            if c.get("column") or c.get("value") or c.get("renamed") or c.get("insert"):
                raise PublishError(
                    f"correction {i}: door 'post' takes `match` and `columns` and nothing else")
            out.append(c)
            continue
        # ONE COLUMN OR SEVERAL, and never both. A row whose correction is three columns —
        # a property entry needs name, attrs and gaps together — is ONE decision, and
        # splitting it into three entries would let a run land two of them and stop. The
        # door takes a body of columns, so this hands it one.
        if c.get("columns"):
            if c.get("column") or c.get("value"):
                raise PublishError(
                    f"correction {i} names both `columns` and a single `column`/`value` — "
                    f"that is two instructions for one row and this will not choose.")
            if not isinstance(c["columns"], dict) or not c["columns"]:
                raise PublishError(f"correction {i}: `columns` is an object of column -> value")
            missing = ["table"] if not c.get("table") else []
        else:
            missing = [k for k in ("table", "column", "value") if not c.get(k)]
        # ONE ADDRESS OR THE OTHER, and never both. `key` addresses the two tables that
        # carry a column of that name (ha_device, ha_estate_entry); `match` addresses a row
        # by its COMPOSITE natural key, which is what the other eight have — (house, name)
        # for networks/things/endpoints/services, (type) for item_types, (mac) for
        # sweep_macs, (site, mac, address) for sweep_leases. Before `match` existed a
        # correction to any of those could only be written as a `key` no column carries, so
        # it landed in `unmatched` for ever — the mechanism refused it correctly and there
        # was no other way to say it.
        if c.get("match") is not None:
            if c.get("key"):
                raise PublishError(
                    f"correction {i} names both `key` and `match` — that is two addresses "
                    f"for one row and this will not choose.")
            if not isinstance(c["match"], dict) or not c["match"]:
                raise PublishError(
                    f"correction {i}: `match` is an object of column -> value naming the "
                    f"row's natural key")
        elif not c.get("key"):
            missing.append("key or match")
        if c.get("renamed") is not None and (
                not isinstance(c["renamed"], dict) or not c["renamed"]
                or not isinstance(c.get("match"), dict)
                or not set(c["renamed"]) <= set(c["match"])):
            raise PublishError(
                f"correction {i}: `renamed` is an object naming the new value of columns "
                f"already in its `match` — where the row lives once the rename lands")
        # THE DOOR IS DECLARED, never inferred. `row` writes a DISCOVERED column by the
        # row's natural key and so requires `match`; `patch` (the default) writes a CURATED
        # column by row id. Naming the wrong one answers the store's 422 by name, which is the
        # point — a correction that quietly re-tried the other door would keep a dead path
        # alive and untested.
        door = c.get("door", "patch")
        if door not in ("patch", "row"):
            raise PublishError(
                f"correction {i}: door must be 'patch' (a curated column, by row id), 'row' "
                f"(a discovered column, by natural key), 'post' or 'retire', got {door!r}")
        # A DEVICE OR ROUTE ROW IS NEVER CARRIED BY THE ROW DOOR. An upsert
        # writes no list, so a person's row landed that way would be unlisted and compose as
        # nothing; and a composed row is the publish's to write. A person's row is a `post`.
        if door == "row" and c.get("table") in PERSON_TABLES:
            raise PublishError(
                f"correction {i}: {c.get('table')} is never written by the row door — a "
                f"person-inserted device or route row is a `post`, which marks what it writes")
        if c.get("insert") and door != "row":
            raise PublishError(
                f"correction {i}: `insert` writes a whole row by its natural key, which is "
                f"door 'row' — the patch door has no row id to write to")
        if door == "row" and not c.get("match"):
            raise PublishError(
                f"correction {i}: door 'row' addresses a row by its NATURAL KEY, so it "
                f"needs `match` — `key` is a column and this door does not read one")
        # THE BODY IS THE ROW, AND A PARTIAL BODY IS A DELETION. The store's register.upsert_row
        # UPDATEs with `SET <every discovered column> = %s` from `[r.get(c) for c in disc]`,
        # so a discovered column absent from the body is written NULL rather than left
        # alone — the door replaces, it does not merge. A single-`column` correction through
        # this door is therefore an instruction to null every other discovered column of that
        # row, which is never what anybody means by "correct this cell". A correction carrying
        # only the natural key and `source` nulls kind, vendor, auth_ref, reachable and serves.
        if door == "row" and not c.get("columns"):
            raise PublishError(
                f"correction {i}: door 'row' REPLACES every discovered column of the row, so "
                f"it takes `columns` — the whole row as it should read, not one cell. A "
                f"single `column` here would null every discovered column you did not name.")
        # AND THE WHOLE ROW MEANS EVERY ONE. `columns` with one cell
        # in it is the same deletion as a single `column`; the schema's table section says
        # which columns the door replaces, so a body short of any of them is refused here,
        # before a write, naming what it leaves out.
        if door == "row":
            short = _row_short(c)
            if short:
                raise PublishError(
                    f"correction {i}: door 'row' replaces every discovered column of "
                    f"{c['table']}, and this body leaves out {short} — the door would write "
                    f"them NULL. Carry the whole row.")
        if missing:
            # BY NAME AND BY ORDINAL. A correction with no address would otherwise be
            # applied to whatever row happened to sort first, the worst available failure.
            raise PublishError(f"correction {i} is missing: {', '.join(missing)}")
        out.append(c)
    return out


# The two tables whose rows a person inserts and the composition overlays.
PERSON_TABLES = ("haDevice", "haDeviceRoute")

# THE KEY SPACES A COMPOSER DISCOVERS: a retire of a device key in one of them is
# refused by name on every ground, because the next upsert of that key revives the row.
DISCOVERED_PREFIXES = tuple(sorted({g["key_prefix"].split(":")[0] + ":" for g in homes.GATEWAYS}))


def _row_short(c):
    """The program's columns of the correction's table its `match` and `columns` leave out. A
    table the schema does not declare is refused by name when it is saved."""
    try:
        cols = keep.tables()[keep.table_of(c.get("table") or "")]["columns"]
    except keep.Malformed:
        return []
    have = set(c.get("columns") or {}) | set(c.get("match") or {})
    return sorted(k for k, v in cols.items() if v.get("class") == "discovered" and k not in have)


def upsert_row(table, row, timeout=30):
    """ONE ROW BY ITS KEY, the program's columns: inserted where the key is absent, never removed.
    A program's column the row leaves out becomes empty; the person's columns of a row that is
    there stay as they are. NOT A FALLBACK FOR `patch_row`: a correction DECLARES which it is for."""
    _fits(table, row, whole=True)
    return _asked(keep.upsert, table, row, timeout=timeout)


def retire_row(table, key, timeout=30):
    """Remove ONE row by its key, and what a person said of it."""
    return _asked(keep.retire, table, key, timeout=timeout)


def correction_address(c):
    """How a correction names its row, as one string a reader can print.

    ONE FUNCTION BECAUSE EVERY PRINTER NEEDS IT. Six of them read `c['key']` directly
    before `match` existed, so a composite-addressed correction would have raised KeyError
    in the middle of a check rather than being reported — the failure mode where a build
    that declares something correct crashes the instrument that would have said so.
    """
    m = c.get("match")
    if m:
        return "+".join(f"{k}={m[k]}" for k in sorted(m))
    return str(c.get("key"))


def patch_row(table, key, cells, timeout=30):
    """The PERSON'S columns of the one live row `key` names."""
    _fits(table, cells, whole=False)
    return _asked(keep.said_by_person, table, key, cells, timeout=timeout)


def outstanding_corrections(corrections=None, stored=None, timeout=60):
    """Which declared corrections the store does NOT already satisfy.

    Returns (outstanding, resolved, unmatched):

        outstanding  [(correction, row_key, stored_value)] — the store differs; write these
        resolved     [correction]                          — already landed; a no-op, and
                                                             the entry should be deleted
        unmatched    [(correction, why)]                   — no live row carries that key

    UNMATCHED IS ITS OWN BUCKET AND NEVER SILENCE. A correction whose key names no row is
    a familiar defect: a reader asking by a name the door
    does not serve gets None, and None reads exactly like "already correct". Counting it as
    resolved would report a correction as landed on the day it stopped being able to land.
    """
    corrections = declared_corrections() if corrections is None else corrections
    if not corrections:
        return [], [], []
    tables = sorted({c["table"] for c in corrections})
    # A `mac:` retire is refused while the sweep row of its MAC is live, so the sweep's table
    # is read beside the corrections' own whenever one is declared.
    if any(c.get("door") == "retire" and c["table"] == "haDevice"
           and str((c.get("match") or {}).get("key") or c.get("key") or "").startswith("mac:")
           for c in corrections):
        tables = sorted(set(tables) | {"haSweepMac"})
    if stored is None:
        stored = read_rows(timeout=timeout, tables={t: t for t in tables})
    outstanding, resolved, unmatched = [], [], []
    swept = {_norm_val({_norm_key(k): v for k, v in r.items()}.get("mac")).upper()
             for r in (stored.get("haSweepMac") or [])}
    # The keys an OUTSTANDING retire frees in this same declaration, filled as the retires
    # are graded — a move's retire is declared before its post, so the post that follows lands
    # on the key the retire frees and is outstanding although the key is live as it is read.
    retiring = set()

    def _key(table, row):
        """The live row's own key, which is how it is written; None where a cell of it is empty."""
        n = {_norm_key(k): v for k, v in row.items()}
        out = {col: n.get(_norm_key(col)) for col in keep.key_of(table)}
        return None if any(v in (None, "") for v in out.values()) else out

    def _mkey(c):
        return (c["table"], tuple(sorted((k, _norm_val(v)) for k, v in c["match"].items())))

    # NO KEYED WRITE BEFORE THE SEED. A `row` correction on a credential row is the
    # one keyed write made to that table, and the row door inserts a key it has not seen —
    # so while any live credential row carries a null `key`, every such correction is refused by
    # name and nothing is written. A `patch` correction carries no key and is not gated.
    unkeyed_creds = [r for r in (stored.get("haEstateCredential") or [])
                     if not {_norm_key(k): v for k, v in r.items()}.get("key")]
    for c in corrections:
        if c["table"] == "haEstateCredential" and c.get("door") == "row" and unkeyed_creds:
            unmatched.append((c, (f"REFUSED: the seed has not landed — {len(unkeyed_creds)} live "
                                 f"credential row(s) carry no key, and a keyed write would insert "
                                 f"a twin beside them")))
            continue
        rows = stored.get(c["table"]) or []
        match = c.get("match")
        if match:
            def _at(m, rows=rows):
                want = {_norm_key(k): _norm_val(v) for k, v in m.items()}
                return [r for r in rows
                        if all(_norm_val({_norm_key(k): v for k, v in r.items()}.get(col)) == val
                               for col, val in want.items())]
            hits = _at(match)
            # A RENAME MOVES THE ROW'S OWN ADDRESS. A correction that renames a row (or rides
            # with one) declares where the row lives afterwards; once it has landed the old
            # key names nothing, and without this it would read UNMATCHED for ever on a row
            # that is exactly as declared. The new address is tried only when the old one
            # finds nothing, so a correction never chooses between two live rows.
            if not hits and c.get("renamed"):
                match = {**match, **c["renamed"]}
                hits = _at(match)
            addr = ", ".join(f"{k}={v!r}" for k, v in sorted(match.items()))
        else:
            hits = [r for r in rows
                    if _norm_val({_norm_key(k): v for k, v in r.items()}.get("key"))
                    == _norm_val(c["key"])]
            addr = f"key {c['key']!r}"
        if c.get("door") == "retire":
            # THE REFUSAL READS THE KEY, NOT THE COMPOSITION. A device key in a key
            # space a composer discovers — a family's prefix, or a `mac:` key whose sweep row
            # is live — would be revived by the next upsert, so its retire is refused by name
            # on every ground, before any write. A route row is a person's and is admitted.
            dkey = str((c.get("match") or {}).get("key") or c.get("key") or "")
            if c["table"] == "haDevice" and dkey.startswith(DISCOVERED_PREFIXES):
                unmatched.append((c, (f"REFUSED: {dkey} lies in a key space a composer "
                                     f"discovers, and the next publish would revive it")))
                continue
            if c["table"] == "haDevice" and dkey.startswith("mac:") \
                    and dkey[4:].upper() in swept:
                unmatched.append((c, (f"REFUSED: the sweep row of {dkey[4:]} is live, and the "
                                     f"next publish would revive {dkey}")))
                continue
            # A RETIRE WITH `while` is sent only while the live row holds those cells; a row
            # holding others is the post's, and the retire has landed.
            if c.get("while") and hits and len(hits) == 1:
                live = {_norm_key(k): v for k, v in hits[0].items()}
                if any(_norm_val(live.get(_norm_key(col))) != _norm_val(val)
                       for col, val in c["while"].items()):
                    resolved.append(c)
                    continue
            # A ROUTE MOVE'S RETIRE is sent only while the live row holds the reach it
            # retires; a row holding another is the post's, and the retire has landed.
            if "reach" in c and hits and len(hits) == 1:
                held = _norm_val({_norm_key(k): v for k, v in hits[0].items()}.get("reach"))
                if held != _norm_val(c["reach"]):
                    resolved.append(c)
                    continue
            # LANDED IS ABSENT. A retirement's work is done when no live row carries the key,
            # so here — and only here — finding nothing is success rather than UNMATCHED.
            if not hits:
                resolved.append(c)
            elif len(hits) > 1:
                unmatched.append((c, (f"{len(hits)} live rows in {c['table']} carry {addr} "
                                     f"— this will not choose between them")))
            else:
                outstanding.append((c, _key(c["table"], hits[0]), "live"))
                if c["table"] in PERSON_TABLES and c.get("match"):
                    retiring.add(_mkey(c))
            continue
        if c.get("door") == "post":
            # A PERSON'S ROW, CARRIED BY THE DOOR THAT MARKS. Absent, or freed by a
            # retire declared before it: outstanding, and the POST inserts it. Live and
            # listed, its cells as declared: landed, never written again. Live and unlisted
            # (an upsert wrote it — a publish composing the key):
            # outstanding, and the PATCH door writes the declared cells and lists them.
            if not hits or _mkey(c) in retiring:
                outstanding.append((c, None, "absent"))
                continue
            if len(hits) > 1:
                unmatched.append((c, (f"{len(hits)} live rows in {c['table']} carry {addr} "
                                     f"— this will not choose between them")))
                continue
            row = {_norm_key(k): v for k, v in hits[0].items()}
            listed = row.get(_norm_key("curated_columns"))
            if isinstance(listed, str):
                try:
                    listed = json.loads(listed)
                except ValueError:
                    listed = None
            if not listed:
                outstanding.append((c, _key(c["table"], hits[0]), "unlisted"))
                continue
            differ = [col for col, val in c["columns"].items()
                      if _norm_val(row.get(_norm_key(col))) != _norm_val(val)]
            if differ:
                unmatched.append((c, (f"the live row at {addr} is listed and differs on "
                                     f"{', '.join(differ)} — a person's row is moved by a "
                                     f"retire and a post, never written over")))
            else:
                resolved.append(c)
            continue
        if not hits and c.get("insert"):
            # A ROW THAT SHOULD EXIST AND DOES NOT. Declared, never inferred: the row door
            # upserts by natural key, so writing it inserts — and a later run finds the row
            # and reads it as landed like any other correction.
            outstanding.append((c, None, "absent"))
            continue
        if not hits:
            unmatched.append((c, (f"no live row in {c['table']} carries {addr} "
                                 f"({len(rows)} row(s) read)")))
            continue
        if len(hits) > 1:
            # NOT A GUESS. Two rows on one address is a store defect, and picking one would
            # write a correction into an arbitrary half of it. This is the arm that makes
            # `match` safe: a natural key someone declared too loosely reports itself here
            # instead of writing to whichever row sorted first.
            unmatched.append((c, (f"{len(hits)} live rows in {c['table']} carry {addr} "
                                 f"— this will not choose between them")))
            continue
        row = {_norm_key(k): v for k, v in hits[0].items()}
        row_key = _key(c["table"], hits[0])
        if row_key is None:
            unmatched.append((c, (f"the row at {addr} has an empty cell in its key, so nothing "
                                 f"can be written to it")))
            continue
        wanted = c.get("columns") or {c["column"]: c["value"]}
        differs = {col: row.get(_norm_key(col)) for col, val in wanted.items()
                   if _norm_val(row.get(_norm_key(col))) != _norm_val(val)}
        if not differs:
            resolved.append(c)
        else:
            standing: typing.Any = differs if c.get("columns") else next(iter(differs.values()))
            outstanding.append((c, row_key, standing))
    return outstanding, resolved, unmatched


def _changes(c):
    """The cells a correction writes, as the store takes them."""
    # A JSON column travels as TEXT, the same as everywhere else in this module. The
    # door writes what it is handed; handing it a list would store a Python repr. A column
    # of the store's own json kind is the exception: it travels as the object.
    kind = _json_kind(re.sub(r"(?<!^)(?=[A-Z])", "_", c["table"]).lower())
    return {k: (_dumps(v) if isinstance(v, (list, dict)) and k not in kind else v)
            for k, v in (c.get("columns") or {c["column"]: c["value"]}).items()}


def apply_corrections(outstanding, timeout=30, done=None):
    """Write each outstanding correction through the door it DECLARES. [(c, reply)] in order.

    `done`, when the caller hands one, is filled AS EACH WRITE LANDS, so a refusal part way
    down the list still leaves the caller every write that landed before it — the list a
    `return` would have carried is lost to the raise.

    Deliberately takes the OUTSTANDING list rather than computing it: the caller has
    already read the store, and a writer that re-derives its own work list can disagree
    with the report it just printed.

    CHOSEN BY DECLARATION AND NEVER BY RETRY: `patch` writes a person's columns, `row` the
    program's, `retire` removes the row, and `post` puts a person's row in where its key is absent
    and says its cells where the row is live and nobody said them.

    ALL ARE GRADED BEFORE THE FIRST IS SENT. One that breaks its row's shape is not sent; the
    others are, and the refusals are raised after them. A move is a retire and a post, of a route
    often under another driver: where a post is refused, no retire and no post of that device's
    is sent, so nothing is taken away that does not come back.
    """
    done = [] if done is None else done
    refused, held_back = [], set()
    for c, _row_key, _have in outstanding:
        if c.get("door") == "retire":
            continue
        changes = _changes(c)
        try:
            if c.get("door", "patch") == "patch":
                other = sorted(set(changes) - keep.persons(c["table"]))
                if other:
                    raise PublishError(f"{', '.join(other)} of {c['table']} is a program's column, "
                                       f"and door 'patch' writes a person's")
                _fits(c["table"], changes, whole=False)
            else:
                _fits(c["table"], {**c["match"], **changes}, whole=c["door"] == "row")
        except PublishError as e:
            refused.append((c, f"{correction_address(c)}: {e}"))
            if c.get("door") == "post":
                held_back.add(_moved(c))
    left = [o for o in outstanding if not any(o[0] is r for r, _why in refused)
            and not (o[0].get("door") in ("retire", "post") and _moved(o[0]) in held_back)]
    try:
        _send(left, timeout, done)
    except PublishError as e:
        raise PublishError(" | ".join([str(e), *(why for _c, why in refused)])) from e
    if refused:
        raise PublishError("not sent, the others were: " + " | ".join(why for _c, why in refused))
    return done


def _moved(c):
    """What a retire and a post are of together: the device, for its routes; else the row."""
    m = c["match"]
    return c["table"], m["device_key"] if "device_key" in m else correction_address(c)


def _send(corrections, timeout, done):
    """Each through its door, in order; `done` is filled as each lands."""
    for c, row_key, _have in corrections:
        if c.get("door") == "retire":
            done.append((c, retire_row(c["table"], c["match"], timeout=timeout)))
            continue
        if c.get("door") == "post" and row_key is None:
            done.append((c, insert_row(c["table"], {**c["match"], **c["columns"]},
                                       timeout=timeout)))
            continue
        changes = _changes(c)
        if c.get("door") == "row":
            # The body IS the row: its natural key plus what changes. The key comes from
            # `match`, which is the same thing that found the row — so the write cannot
            # address a different row than the report named.
            reply = upsert_row(c["table"], {**c["match"], **changes}, timeout=timeout)
        else:
            reply = patch_row(c["table"], row_key, changes, timeout=timeout)
        done.append((c, reply))


def correction_cells(path=None):
    """[(row address, column)] every declared correction is going to change.

    The address is the declared `key` string, or — for a composite `match` — the tuple of
    its values, sorted by column name.

    For a check that must tell a PENDING correction apart from real drift. Returns the pairs
    rather than the values, because the caller is deciding whether a complaint is expected,
    not whether it is right — and handing it the values would invite it to accept a store
    that merely looks close.
    """
    out = []
    for c in declared_corrections(path):
        # A `match` correction yields its VALUES as a tuple, not the rendered address: the
        # caller compares against a row identity the compare printed as a tuple, and
        # "house=A+name=A device LAN" is not a substring of "('A', 'A device LAN')".
        # Values are what both sides actually share.
        m = c.get("match")
        addr = tuple(m[k] for k in sorted(m)) if m else c.get("key")
        for col in (c.get("columns") or {c.get("column"): None}):
            if col:
                out.append((addr, col))
    return out
