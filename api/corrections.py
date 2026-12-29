"""The declared corrections of rows: read from a home's row-corrections.json, compared with the store, and written.

A correction is a migration, and not a store: an entry that has landed everywhere is deleted.
"""
import json
import re
import typing

import corrections_declared
import keep
import register_publish

import homes

Correction = corrections_declared.Correction
Row = dict[str, typing.Any]
# outstanding, resolved or unmatched; and with it the row's key and what stands there, or why.
Grade = tuple[str, typing.Any]


def _cells(row: Row) -> Row:
    """A stored row under the names the comparison reads."""
    return {register_publish._norm_key(k): v for k, v in row.items()}


def _is(row: Row, cells: Row) -> bool:
    """Whether the row holds each of these cells."""
    return not _differs(row, cells)


def _differs(row: Row, cells: Row) -> Row:
    """{column: what the row holds} of each cell it holds otherwise."""
    held, norm = _cells(row), register_publish._norm_val
    got = {col: held.get(register_publish._norm_key(col)) for col in cells}
    return {col: v for col, v in got.items() if norm(v) != norm(cells[col])}


def _own_key(table: str, row: Row) -> Row | None:
    """The live row's own key, which is how it is written; None where a cell of it is empty."""
    held = _cells(row)
    out = {col: held.get(register_publish._norm_key(col)) for col in keep.key_of(table)}
    return None if any(v in (None, "") for v in out.values()) else out


def _match_key(c: Correction) -> tuple:
    return (c["table"], tuple(sorted((k, register_publish._norm_val(v)) for k, v in c["match"].items())))


def _hits(c: Correction, rows: list[Row]) -> tuple[list[Row], str]:
    """The live rows at the correction's address, and the address in words."""
    match = c.get("match")
    if not match:
        return [r for r in rows if _is(r, {"key": c["key"]})], f"key {c['key']!r}"
    hits = [r for r in rows if _is(r, match)]
    # A RENAME MOVES THE ROW'S OWN ADDRESS. A correction that renames a row (or rides
    # with one) declares where the row lives afterwards; once it has landed the old
    # key names nothing, and without this it would read UNMATCHED for ever on a row
    # that is exactly as declared. The new address is tried only when the old one
    # finds nothing, so a correction never chooses between two live rows.
    if not hits and c.get("renamed"):
        match = {**match, **c["renamed"]}
        hits = [r for r in rows if _is(r, match)]
    return hits, ", ".join(f"{k}={v!r}" for k, v in sorted(match.items()))


def _several(c: Correction, hits: list[Row], addr: str) -> Grade:
    # NOT A GUESS. Two rows on one address is a store defect, and picking one would
    # write a correction into an arbitrary half of it. This is the arm that makes
    # `match` safe: a natural key someone declared too loosely reports itself here
    # instead of writing to whichever row sorted first.
    return "unmatched", f"{len(hits)} live rows in {c['table']} carry {addr} — this will not choose between them"


def _grade_retire(c: Correction, hits: list[Row], addr: str, swept: set[str]) -> Grade:
    # THE REFUSAL READS THE KEY, NOT THE COMPOSITION. A device key in a key
    # space a composer discovers — a family's prefix, or a `mac:` key whose sweep row
    # is live — would be revived by the next upsert, so its retire is refused by name
    # on every ground, before any write. A route row is a person's and is admitted.
    dkey = str((c.get("match") or {}).get("key") or c.get("key") or "")
    if c["table"] == "haDevice" and dkey.startswith(DISCOVERED_PREFIXES):
        return "unmatched", (f"REFUSED: {dkey} lies in a key space a composer discovers, and the next "
                             f"publish would revive it")
    if c["table"] == "haDevice" and dkey.startswith("mac:") and dkey[4:].upper() in swept:
        return "unmatched", f"REFUSED: the sweep row of {dkey[4:]} is live, and the next publish would revive {dkey}"
    # A RETIRE WITH `while`, OR A ROUTE MOVE'S WITH `reach`, is sent only while the live row holds
    # those cells; a row holding others is the post's, and the retire has landed.
    if len(hits) == 1 and (c.get("while") or "reach" in c):
        held = {**(c.get("while") or {}), **({"reach": c["reach"]} if "reach" in c else {})}
        if not _is(hits[0], held):
            return "resolved", None
    # LANDED IS ABSENT. A retirement's work is done when no live row carries the key,
    # so here — and only here — finding nothing is success rather than UNMATCHED.
    if not hits:
        return "resolved", None
    if len(hits) > 1:
        return _several(c, hits, addr)
    return "outstanding", (_own_key(c["table"], hits[0]), "live")


def _grade_post(c: Correction, hits: list[Row], addr: str, freed: bool) -> Grade:
    # A PERSON'S ROW, CARRIED BY THE DOOR THAT MARKS. Absent, or freed by a
    # retire declared before it: outstanding, and the POST inserts it. Live and
    # listed, its cells as declared: landed, never written again. Live and unlisted
    # (an upsert wrote it — a publish composing the key):
    # outstanding, and the PATCH door writes the declared cells and lists them.
    if not hits or freed:
        return "outstanding", (None, "absent")
    if len(hits) > 1:
        return _several(c, hits, addr)
    listed = _cells(hits[0]).get(register_publish._norm_key("curated_columns"))
    if isinstance(listed, str):
        try:
            listed = json.loads(listed)
        except ValueError:   # no list there: refused below
            listed = None
    if not listed:
        return "outstanding", (_own_key(c["table"], hits[0]), "unlisted")
    differ = _differs(hits[0], c["columns"])
    if differ:
        return "unmatched", (f"the live row at {addr} is listed and differs on {', '.join(differ)} — a person's "
                             f"row is moved by a retire and a post, never written over")
    return "resolved", None


def _grade_cells(c: Correction, hits: list[Row], addr: str, read: int) -> Grade:
    if not hits and c.get("insert"):
        # A ROW THAT SHOULD EXIST AND DOES NOT. Declared, never inferred: the row door
        # upserts by natural key, so writing it inserts — and a later run finds the row
        # and reads it as landed like any other correction.
        return "outstanding", (None, "absent")
    if not hits:
        return "unmatched", f"no live row in {c['table']} carries {addr} ({read} row(s) read)"
    if len(hits) > 1:
        return _several(c, hits, addr)
    row_key = _own_key(c["table"], hits[0])
    if row_key is None:
        return "unmatched", f"the row at {addr} has an empty cell in its key, so nothing can be written to it"
    differs = _differs(hits[0], c.get("columns") or {c["column"]: c["value"]})
    if not differs:
        return "resolved", None
    return "outstanding", (row_key, differs if c.get("columns") else next(iter(differs.values())))


def _tables_read(corrections: list[Correction]) -> list[str]:
    """The tables to read. A `mac:` retire is refused while the sweep row of its MAC is live, so the
    sweep's table is read beside the corrections' own whenever one is declared."""
    tables = {c["table"] for c in corrections}
    if any(c.get("door") == "retire" and c["table"] == "haDevice"
           and str((c.get("match") or {}).get("key") or c.get("key") or "").startswith("mac:")
           for c in corrections):
        tables.add("haSweepMac")
    return sorted(tables)


def outstanding_corrections(corrections: list[Correction] | None = None, stored: dict[str, list[Row]] | None = None,
                            timeout: float = 60) -> tuple[list[tuple], list[Correction], list[tuple[Correction, str]]]:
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
    corrections = corrections_declared.declared_corrections() if corrections is None else corrections
    if not corrections:
        return [], [], []
    if stored is None:
        stored = register_publish.read_rows(timeout=timeout, tables={t: t for t in _tables_read(corrections)})
    outstanding, resolved, unmatched = [], [], []
    swept = {register_publish._norm_val(_cells(r).get("mac")).upper() for r in (stored.get("haSweepMac") or [])}
    # The keys an OUTSTANDING retire frees in this same declaration, filled as the retires
    # are graded — a move's retire is declared before its post, so the post that follows lands
    # on the key the retire frees and is outstanding although the key is live as it is read.
    retiring = set()
    # NO KEYED WRITE BEFORE THE SEED. A `row` correction on a credential row is the
    # one keyed write made to that table, and the row door inserts a key it has not seen —
    # so while any live credential row carries a null `key`, every such correction is refused by
    # name and nothing is written. A `patch` correction carries no key and is not gated.
    unkeyed = [r for r in (stored.get("haEstateCredential") or []) if not _cells(r).get("key")]
    for c in corrections:
        rows = stored.get(c["table"]) or []
        hits, addr = _hits(c, rows)
        if c["table"] == "haEstateCredential" and c.get("door") == "row" and unkeyed:
            grade, got = "unmatched", (f"REFUSED: the seed has not landed — {len(unkeyed)} live credential row(s) "
                                       f"carry no key, and a keyed write would insert a twin beside them")
        elif c.get("door") == "retire":
            grade, got = _grade_retire(c, hits, addr, swept)
            if grade == "outstanding" and c["table"] in corrections_declared.PERSON_TABLES and c.get("match"):
                retiring.add(_match_key(c))
        elif c.get("door") == "post":
            grade, got = _grade_post(c, hits, addr, _match_key(c) in retiring)
        else:
            grade, got = _grade_cells(c, hits, addr, len(rows))
        if grade == "outstanding":
            outstanding.append((c, *got))
        elif grade == "resolved":
            resolved.append(c)
        else:
            unmatched.append((c, got))
    return outstanding, resolved, unmatched


def _changes(c: Correction) -> Row:
    """The cells a correction writes, as the store takes them."""
    # A JSON column travels as TEXT, the same as everywhere else in this module. The
    # door writes what it is handed; handing it a list would store a Python repr. A column
    # of the store's own json kind is the exception: it travels as the object.
    kind = register_publish._json_kind(re.sub(r"(?<!^)(?=[A-Z])", "_", c["table"]).lower())
    return {k: (register_publish._dumps(v) if isinstance(v, (list, dict)) and k not in kind else v)
            for k, v in (c.get("columns") or {c["column"]: c["value"]}).items()}


def apply_corrections(outstanding: list[tuple[dict[str, typing.Any], typing.Any, typing.Any]], timeout: int = 30,
                      done: list[typing.Any] | None = None) -> list[tuple[dict[str, typing.Any], dict[str, typing.Any]]]:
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
                    raise register_publish.PublishError(f"{', '.join(other)} of {c['table']} is a program's column, "
                                       f"and door 'patch' writes a person's")
                register_publish._fits(c["table"], changes, whole=False)
            else:
                register_publish._fits(c["table"], {**c["match"], **changes}, whole=c["door"] == "row")
        except register_publish.PublishError as e:
            refused.append((c, f"{corrections_declared.correction_address(c)}: {e}"))
            if c.get("door") == "post":
                held_back.add(_moved(c))
    left = [o for o in outstanding if not any(o[0] is r for r, _why in refused)
            and not (o[0].get("door") in ("retire", "post") and _moved(o[0]) in held_back)]
    try:
        _send(left, timeout, done)
    except register_publish.PublishError as e:
        raise register_publish.PublishError(" | ".join([str(e), *(why for _c, why in refused)])) from e
    if refused:
        raise register_publish.PublishError("not sent, the others were: " + " | ".join(why for _c, why in refused))
    return done


def _moved(c: dict[str, typing.Any]) -> tuple[str, str]:
    """What a retire and a post are of together: the device, for its routes; else the row."""
    m = c["match"]
    return c["table"], m["device_key"] if "device_key" in m else corrections_declared.correction_address(c)


def _send(corrections: list[tuple[dict[str, typing.Any], typing.Any, typing.Any]], timeout: int, done: list[typing.Any]) -> None:
    """Each through its door, in order; `done` is filled as each lands."""
    for c, row_key, _have in corrections:
        if c.get("door") == "retire":
            done.append((c, register_publish.retire_row(c["table"], c["match"], timeout=timeout)))
            continue
        if c.get("door") == "post" and row_key is None:
            done.append((c, register_publish.insert_row(c["table"], {**c["match"], **c["columns"]},
                                       timeout=timeout)))
            continue
        changes = _changes(c)
        if c.get("door") == "row":
            # The body IS the row: its natural key plus what changes. The key comes from
            # `match`, which is the same thing that found the row — so the write cannot
            # address a different row than the report named.
            reply = register_publish.upsert_row(c["table"], {**c["match"], **changes}, timeout=timeout)
        else:
            reply = register_publish.patch_row(c["table"], row_key, changes, timeout=timeout)
        done.append((c, reply))


# THE KEY SPACES A COMPOSER DISCOVERS: a retire of a device key in one of them is
# refused by name on every ground, because the next upsert of that key revives the row.
DISCOVERED_PREFIXES = tuple(sorted({g["key_prefix"].split(":")[0] + ":" for g in homes.GATEWAYS}))
