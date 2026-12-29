"""The snapshot — a stamped copy of the store's curated tables, for the suite.

WHAT IT IS. Twelve table files and one stamp under `tests-fixtures/register-seed/`: the four
register tables (what the publish writes less the drivers and types, which ship with the code, and
`reach`) and the eight curated information
tables (the six kinds, the catalogue, the classifier). `register --snapshot` writes them, run on
a development box against the world the stamp names. This record calls it "the snapshot", never "the
seed".

WHO READS IT. Nothing in the application. The suite grades its readers against it; a
placement check reads the reach rows and every curated route's `reach` from it; the owner's
`register --check` grades the deployed snapshot against the store row for row and reports
`snapshot-behind` naming the table and the row. The stamp is printed beside that verdict and
never compared, because a store row carries its insert time and no edit time.

THE ROW SHAPE IS THE STORE'S. Columns by their schema names (snake_case), every declared
column present with null where it holds nothing, the
store's bookkeeping gone except `curated_columns`, which is the person's list and part of what
a row says. A JSON column is kept exactly as the store served it — text for the columns the
flattener serialises, an object for the store's json kind — so the comparison never re-encodes.
"""
import collections.abc
import datetime
import json
import pathlib
import typing

from settings_folder import FOLDER

HERE = pathlib.Path(__file__).resolve().parent
SCHEMA = HERE / "data" / "register" / "schema.json"
DIR = FOLDER / "tests-fixtures" / "register-seed"
STAMP = "stamp.json"

# The twelve, in the order a reader meets them. The table names are the schema's; the
# camelCase is the read door's path segment.
REGISTER = ("ha_device", "ha_device_route", "ha_knowledge", "ha_reach")
INFORMATION = ("ha_estate_thing", "ha_estate_network", "ha_estate_endpoint",
               "ha_estate_artefact", "ha_estate_service", "ha_estate_credential",
               "ha_estate_entry", "ha_item_type")
TABLES = REGISTER + INFORMATION

# The store's bookkeeping, which is no fact about the house. `curated_columns` is
# store-assigned too and is KEPT: it is the list of cells a person wrote.
KEPT_STORE_ASSIGNED = ("curated_columns",)


def camel(table: str) -> str:
    head, *rest = table.split("_")
    return head + "".join(w.title() for w in rest)


def _snake(k: str) -> str:
    return "".join("_" + ch.lower() if ch.isupper() else ch for ch in k)


def declaration(path: str | None = None) -> dict[str, typing.Any]:
    return json.loads(pathlib.Path(path or SCHEMA).read_text())["tables"]


def columns(table: str, decl: dict[str, typing.Any] | None = None) -> list[str]:
    """The columns a snapshot row carries, in the schema's order."""
    decl = declaration() if decl is None else decl
    spine = decl.get("$every_table") or {}
    cols = dict(spine)
    cols.update(decl[table]["columns"])
    return [c for c, v in cols.items()
            if v.get("class") != "store-assigned" or c in KEPT_STORE_ASSIGNED]


def key_of(table: str, decl: dict[str, typing.Any] | None = None) -> tuple[typing.Any, ...]:
    decl = declaration() if decl is None else decl
    return tuple(decl[table]["key"] or ())


def normalise(table: str, served: list[dict[str, typing.Any]], decl: dict[str, typing.Any] | None = None) -> list[dict[str, typing.Any]]:
    """The door's rows as snapshot rows, sorted by the table's key."""
    decl = declaration() if decl is None else decl
    cols = columns(table, decl)
    key = key_of(table, decl)
    out = []
    for r in served:
        n = {_snake(k): v for k, v in r.items()}
        out.append({c: n.get(c) for c in cols})
    return sorted(out, key=lambda r: tuple("" if r.get(k) is None else str(r.get(k)) for k in key))


def take(read_rows: collections.abc.Callable[..., typing.Any], decl: dict[str, typing.Any] | None = None) -> dict[str,
         list[dict[str, typing.Any]]]:
    """{table: rows} read through `read_rows(tables={table: camel})`, normalised."""
    decl = declaration() if decl is None else decl
    served = read_rows(tables={t: camel(t) for t in TABLES})
    return {t: normalise(t, served.get(t) or [], decl) for t in TABLES}


def write(rows: dict[str, list[dict[str, typing.Any]]], world: str, read_at: str | None = None,
          out: typing.Any = None) -> dict[str, typing.Any]:
    """Write the fourteen files and the stamp. Returns the stamp."""
    out = pathlib.Path(out or DIR)
    out.mkdir(parents=True, exist_ok=True)
    read_at = read_at or datetime.datetime.now(datetime.UTC).isoformat(
        timespec="seconds")
    for t in TABLES:
        (out / f"{t}.json").write_text(
            json.dumps({"table": t, "rows": rows[t]}, indent=1, ensure_ascii=False,
                       sort_keys=False) + "\n")
    stamp = {"world": world, "read_at": read_at,
             "counts": {t: len(rows[t]) for t in TABLES},
             "written_by": "rakhwala.py register --snapshot"}
    (out / STAMP).write_text(json.dumps(stamp, indent=1) + "\n")
    return stamp


def load(where: typing.Any = None) -> tuple[dict[str, list[dict[str, typing.Any]]], dict[str, typing.Any] | None]:
    """(rows, stamp) as the tree holds them. A table file absent is an empty table, and an
    absent stamp is `None` — the reader says UNSTAMPED, never fresh."""
    where = pathlib.Path(where or DIR)
    rows = {}
    for t in TABLES:
        p = where / f"{t}.json"
        rows[t] = json.loads(p.read_text())["rows"] if p.exists() else []
    s = where / STAMP
    return rows, (json.loads(s.read_text()) if s.exists() else None)


def _canon(v: list[str] | str | None) -> str | None:
    """One spelling for a value either side may encode differently: JSON text and the object
    it holds compare equal, as do an int and its string."""
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except ValueError:   # the text itself is the value
            return v
    if isinstance(v, (dict, list)):
        return json.dumps(v, sort_keys=True, ensure_ascii=False)
    if isinstance(v, bool) or v is None:
        return v
    return str(v)


def behind(snapshot: dict[str, list[dict[str, typing.Any]]], store: dict[str, list[dict[str, typing.Any]]],
           decl: dict[str, typing.Any] | None = None) -> list[tuple[str, tuple[str], str]]:
    """[(table, key, what)] — every row the deployed snapshot and the store differ on.

    `what` is `absent-from-store`, `absent-from-snapshot` or the columns that differ.
    """
    decl = declaration() if decl is None else decl
    out = []
    for t in TABLES:
        key = key_of(t, decl)
        cols = columns(t, decl)

        def by_key(rows: list[dict[str, typing.Any]], key: tuple[typing.Any, ...] = key) -> dict[tuple[typing.Any, ...],
                   dict[str, typing.Any]]:
            return {tuple(_canon(r.get(k)) for k in key): r for r in rows}

        a, b = by_key(snapshot.get(t) or []), by_key(store.get(t) or [])
        for k in sorted(set(a) | set(b), key=str):
            if k not in b:
                out.append((t, k, "absent-from-store"))
            elif k not in a:
                out.append((t, k, "absent-from-snapshot"))
            else:
                diff = [c for c in cols if _canon(a[k].get(c)) != _canon(b[k].get(c))]
                if diff:
                    out.append((t, k, ",".join(diff)))
    return out
