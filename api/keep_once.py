"""Rows that are written once and never changed: readings, commands and decisions."""
import json
import re
import typing

import keep
import keep_wire


def once(table: str, new_rows: list[dict[str, typing.Any]], role: str, timeout: int = 15) -> list[tuple[dict[str, typing.Any], str]]:
    """Save write-once rows. Returns [(row, why)]: the rows that can never be kept, after the
    others have been. Anything that may pass is raised, and the same rows are sent again.

    A ROW IS GIVEN UP ONLY WHEN IT IS THE ROW'S OWN FAULT. The same answer comes from a store
    that has not been told of the kind, and there the row waits: treating that as the row's fault
    would lose a whole outage's readings."""
    new_rows = list(new_rows)
    if not new_rows:
        return []
    try:
        keep.save([keep._put(table, keep.thing_of(table, r)) for r in new_rows], role=role, timeout=timeout)
        return []
    except keep_wire.Clash as e:
        bad = {keep._text(w.get("which")): w.get("reason") for w in e.why if w.get("which")}
        lost: list = []
        rest: list = []
        for r in new_rows:
            t = keep.thing_of(table, r)
            why = next((reason for which, reason in bad.items()
                        if _same_id(table, t, json.loads(which))), None)
            (rest if why is None else lost).append(r if why is None else (r, why))
        if not lost:
            raise keep_wire.Away(f"{keep.table_of(table)} refused, naming none of the rows sent: {e}") from e
        return lost + once(table, rest, role, timeout)
    except keep_wire.Malformed as e:
        try:
            told = [w for w in keep.undescribed(role, timeout) if re.split(r"[.:]", w)[0] == keep.kind_of(table)]
            known = keep.kind_of(table) in (keep_wire.ask("GET", "/v1/kinds", role=role, timeout=timeout)
                                       .get("kinds") or {})
        except keep_wire.KeepError as again:
            raise keep_wire.Away(str(again)) from e
        if told or not known:
            raise keep_wire.Away(f"khajana has not been told of {keep.kind_of(table)} as it is here: "
                       f"{'; '.join(told) or 'not at all'}") from e
        if len(new_rows) == 1:
            return [(new_rows[0], str(e))]
        half = len(new_rows) // 2
        return once(table, new_rows[:half], role, timeout) + once(table, new_rows[half:], role, timeout)


def _same_id(table: str, thing: dict[str, typing.Any], which: dict[str, str]) -> bool:
    import datetime
    for f, theirs in which.items():
        mine = thing.get(f)
        if keep._types(table)[f][0] == "time":
            try:
                if datetime.datetime.fromisoformat(str(mine)) != datetime.datetime.fromisoformat(str(theirs)):
                    return False
            except (ValueError, TypeError):   # one of them is no time, so they differ
                return False
        elif mine != theirs:
            return False
    return True
