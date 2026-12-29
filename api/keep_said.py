"""What a person said of a row, kept as a thing of its own and laid over the program's cells."""
import json
import typing

import keep
import keep_wire

# The tables a person's words are laid over, and what names a row of each in `said`.
SAID_OF = {"device": ("key",), "device_route": ("device_key", "kind", "driver"),
           "sweep_mac": ("mac",)}


def which_said(table: str, row: dict[str, typing.Any]) -> str:
    """How `said` names a row: its key's values, as JSON."""
    return json.dumps([row.get(c) for c in SAID_OF[keep.kind_of(table)]], ensure_ascii=False)


def _said(role: str, timeout: float, copy_ok: bool = False) -> tuple[dict[tuple[str, str], tuple[dict[str, typing.Any], str]], int]:
    """{(kind, which): (cells, mark)}, and the answer's age."""
    things, _mark, age = keep.whole("said", role=role, timeout=timeout, copy_ok=copy_ok)
    return ({(t["thing"]["kind"], t["thing"]["which"]): (t["thing"]["cells"] or {}, t["mark"])
             for t in things}, age)


def _over(table: str, row: dict[str, typing.Any], said: dict[tuple[str, str], tuple[dict[str, typing.Any], str]]) -> dict[str, typing.Any]:
    """The person's cells over the program's row, and their names."""
    cells: dict = (said.get((keep.kind_of(table), which_said(table, row))) or ({}, None))[0]
    out = dict(row)
    out.update({c: keep._got(table, c, v) for c, v in cells.items()})
    out["curated_columns"] = sorted(cells)
    return out


def _name(table: str, row: dict[str, typing.Any]) -> str:
    return "/".join(str(row.get(c)) for c in keep.key_of(table))


def said_by_person(table: str, key: dict[str, str], cells: dict[str, typing.Any], role: str = "jobs",
                   timeout: int = 30) -> dict[str, typing.Any] | str:
    """A person's cells on one live row. In a table with `said` they are laid over the row and
    stay there whatever a program saves; in another they are its person's columns."""
    keep._whole_key(table, key)
    k = keep.kind_of(table)
    allowed = set(keep.columns(table)) - set(keep.key_of(table)) if k in SAID_OF else set(keep.persons(table))
    other = sorted(c for c in cells if c not in allowed)
    if other:
        raise keep_wire.Malformed(f"{', '.join(other)}: not a person's to write in {keep.table_of(table)}")
    sent = {c: keep._sent(table, c, v) for c, v in cells.items()}

    def act() -> dict[str, typing.Any]:
        if k in SAID_OF:
            if not keep._live(table, key, role, timeout):
                raise keep_wire.KeepError(f"{keep.table_of(table)} {_name(table, key)} is not a live row")
            which = {"kind": k, "which": which_said(table, key)}
            there, mark = keep.one("said", which, role=role, timeout=timeout)
            before = (there or {}).get("cells") or {}
            thing = keep._put("said", {**which, "cells": {**before, **sent}}, mark)
        else:
            new = {**keep.thing_of(table, {c: key[c] for c in keep.key_of(table)}), **sent}
            before, mark = keep.one(table, keep._id(table, new), role=role, timeout=timeout)
            if before is None:
                raise keep_wire.KeepError(f"{keep.table_of(table)} {_name(table, key)} is not a live row")
            thing = keep._put(table, new, mark)
        keep.save([thing], role=role, timeout=timeout)
        return {"table": keep.table_of(table), "id": _name(table, key), "changed": sorted(cells)}
    return keep.deciding(act)
