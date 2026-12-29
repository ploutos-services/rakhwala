"""The corrections a home declares in its row-corrections.json, each read and refused by name before anything is written.

A publish writes the store back to itself, so a wrong curated value has one writer, the correction: a person's word, saved over the
row it names by its key. A correction is a migration, and not a store: an entry that has landed everywhere is deleted.
"""
import json
import os
import typing

import keep
import keep_wire
import register_publish

import fault_log
from settings_folder import FOLDER

went_on_logger = fault_log.went_on_logger

_CORRECTIONS_PATH = FOLDER / "row-corrections.json"

# The two tables whose rows a person inserts and the composition overlays.
Correction = dict[str, typing.Any]

PERSON_TABLES = ("haDevice", "haDeviceRoute")


def declared_corrections(path: str | os.PathLike | None = None) -> list[Correction]:
    """The corrections this build carries, as a list. Empty is the finished state.

    A missing file is EMPTY and not an error: the whole point of the file is that it
    shrinks to nothing as entries land and is then deleted.
    """
    try:
        with open(path or _CORRECTIONS_PATH, encoding="utf-8") as f:
            body = json.load(f)
    except FileNotFoundError:   # a home may have no corrections
        return []
    except (OSError, ValueError) as e:
        raise register_publish.PublishError(f"row-corrections.json will not read: {e}") from e
    return declared_corrections_from(body.get("corrections") or [])


def _check_retire(i: int, c: Correction) -> None:
    """Refuse a retirement that is more, or less, than a row's address."""
    # A RETIREMENT CARRIES AN ADDRESS AND NOTHING ELSE. The store's retire door takes the
    # table's natural key as its whole body and refuses any other column, so a retire
    # correction that named a column would be two instructions.
    if not c.get("table") or not isinstance(c.get("match"), dict) or not c["match"]:
        raise register_publish.PublishError(
            f"correction {i}: door 'retire' needs `table` and `match` — the row's "
            f"whole natural key, which is the door's whole body")
    if c.get("columns") or c.get("column") or c.get("value") or c.get("renamed"):
        raise register_publish.PublishError(
            f"correction {i}: door 'retire' takes no columns — it retires the row "
            f"its `match` names and changes nothing else")
    # A ROUTE MOVE'S RETIRE CARRIES THE REACH IT RETIRES: a route that
    # keeps its kind and driver keeps its key, so the retire is sent only while the
    # live row under that key holds this reach, and the post that follows it is the
    # row a later read finds.
    if "reach" in c and c.get("table") != "haDeviceRoute":
        raise register_publish.PublishError(
            f"correction {i}: a retire names `reach` only on a route row")
    # A RETIRE MAY CARRY `while`, the cells the live row holds while it is still the
    # row to retire: a route that keeps its key and its reach and changes another cell
    # is moved by a retire sent only while those cells hold, and the post after it.
    if "while" in c and (not isinstance(c["while"], dict) or not c["while"]):
        raise register_publish.PublishError(
            f"correction {i}: a retire's `while` is an object of column -> value")


def _check_post(i: int, c: Correction) -> None:
    """Refuse a person's row that is not carried whole."""
    # THE POST DOOR: a person-inserted device or route row, carried whole by
    # the POST a person makes on a development ground — the one door that marks the columns it
    # writes.
    if c.get("table") not in PERSON_TABLES:
        raise register_publish.PublishError(
            f"correction {i}: door 'post' carries a person-inserted device or route "
            f"row, not a row of {c.get('table')!r}")
    if not isinstance(c.get("match"), dict) or not c["match"] \
            or not isinstance(c.get("columns"), dict) or not c["columns"]:
        raise register_publish.PublishError(
            f"correction {i}: door 'post' needs `match` — the row's whole key — and "
            f"`columns`, the cells the POST carries beside it")
    if c.get("column") or c.get("value") or c.get("renamed") or c.get("insert"):
        raise register_publish.PublishError(
            f"correction {i}: door 'post' takes `match` and `columns` and nothing else")


def _check_cells(i: int, c: Correction) -> list[str]:
    """Refuse two instructions or two addresses for one row; return the names of what is missing."""
    # ONE COLUMN OR SEVERAL, and never both. A row whose correction is three columns —
    # a property entry needs name, attrs and gaps together — is ONE decision, and
    # splitting it into three entries would let a run land two of them and stop. The
    # door takes a body of columns, so this hands it one.
    if c.get("columns"):
        if c.get("column") or c.get("value"):
            raise register_publish.PublishError(
                f"correction {i} names both `columns` and a single `column`/`value` — "
                f"that is two instructions for one row and this will not choose.")
        if not isinstance(c["columns"], dict) or not c["columns"]:
            raise register_publish.PublishError(f"correction {i}: `columns` is an object of column -> value")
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
            raise register_publish.PublishError(
                f"correction {i} names both `key` and `match` — that is two addresses "
                f"for one row and this will not choose.")
        if not isinstance(c["match"], dict) or not c["match"]:
            raise register_publish.PublishError(
                f"correction {i}: `match` is an object of column -> value naming the "
                f"row's natural key")
    elif not c.get("key"):
        missing.append("key or match")
    if c.get("renamed") is not None and (
            not isinstance(c["renamed"], dict) or not c["renamed"]
            or not isinstance(c.get("match"), dict)
            or not set(c["renamed"]) <= set(c["match"])):
        raise register_publish.PublishError(
            f"correction {i}: `renamed` is an object naming the new value of columns "
            f"already in its `match` — where the row lives once the rename lands")
    return missing


def _check_door(i: int, c: Correction) -> None:
    """Refuse a door that would not write what the correction says."""
    # THE DOOR IS DECLARED, never inferred. `row` writes a DISCOVERED column by the
    # row's natural key and so requires `match`; `patch` (the default) writes a CURATED
    # column by row id. Naming the wrong one answers the store's 422 by name, which is the
    # point — a correction that quietly re-tried the other door would keep a dead path
    # alive and untested.
    door = c.get("door", "patch")
    if door not in ("patch", "row"):
        raise register_publish.PublishError(
            f"correction {i}: door must be 'patch' (a curated column, by row id), 'row' "
            f"(a discovered column, by natural key), 'post' or 'retire', got {door!r}")
    # A DEVICE OR ROUTE ROW IS NEVER CARRIED BY THE ROW DOOR. An upsert
    # writes no list, so a person's row landed that way would be unlisted and compose as
    # nothing; and a composed row is the publish's to write. A person's row is a `post`.
    if door == "row" and c.get("table") in PERSON_TABLES:
        raise register_publish.PublishError(
            f"correction {i}: {c.get('table')} is never written by the row door — a "
            f"person-inserted device or route row is a `post`, which marks what it writes")
    if c.get("insert") and door != "row":
        raise register_publish.PublishError(
            f"correction {i}: `insert` writes a whole row by its natural key, which is "
            f"door 'row' — the patch door has no row id to write to")
    if door == "row" and not c.get("match"):
        raise register_publish.PublishError(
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
        raise register_publish.PublishError(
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
            raise register_publish.PublishError(
                f"correction {i}: door 'row' replaces every discovered column of "
                f"{c['table']}, and this body leaves out {short} — the door would write "
                f"them NULL. Carry the whole row.")


def declared_corrections_from(corrections: list[Correction]) -> list[Correction]:
    """A list of corrections, validated: the same refusals the file's entries meet."""
    out = []
    for i, c in enumerate(corrections):
        if c.get("door") == "retire":
            _check_retire(i, c)
        elif c.get("door") == "post":
            _check_post(i, c)
        else:
            missing = _check_cells(i, c)
            _check_door(i, c)
            if missing:
                # BY NAME AND BY ORDINAL. A correction with no address would otherwise be
                # applied to whatever row happened to sort first, the worst available failure.
                raise register_publish.PublishError(f"correction {i} is missing: {', '.join(missing)}")
        out.append(c)
    return out


def _row_short(c: Correction) -> list[str]:
    """The program's columns of the correction's table its `match` and `columns` leave out. A
    table the schema does not declare is refused by name when it is saved."""
    try:
        cols = keep.tables()[keep.table_of(c.get("table") or "")]["columns"]
    except keep_wire.Malformed:
        went_on_logger.exception("corrections_declared: _left_out")
        return []
    have = set(c.get("columns") or {}) | set(c.get("match") or {})
    return sorted(k for k, v in cols.items() if v.get("class") == "discovered" and k not in have)


def correction_name(c: Correction) -> str:
    """table.column for a single-column correction, table.[a, b, c] for a multi-column one.

    ONE PLACE, because the multi-column form was added in five printers and crashed in the
    two I did not change: `register --check` died on KeyError 'column' the first time it met
    a correction declared with `columns`. A shape that exists in two forms needs one reader,
    or every printer is a place the next form can crash.
    """
    if c.get("door") == "retire":
        return f"{c.get('table')}.(retire)"
    cols = c.get("columns")
    where = f"[{', '.join(sorted(cols))}]" if cols else c.get("column")
    return f"{c.get('table')}.{where}"


def correction_address(c: Correction) -> str:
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
