"""The curated register, read from the store.

It turns the store's rows back into the shapes `compose.py` composes from.

WHAT THIS IS NOT. It is not a second authority. The store is the only one:
a person's word is saved there and lies over what the nightly publish writes.

THE SHAPES ARE NOT SYMMETRICAL AND THAT IS THE WHOLE DIFFICULTY, stated here because it
cost an hour to see:

    devices-overlay.json   entries, each an OVERRIDE keyed by register key, plus a
                           `defaults` block of per-type route templates
    ha_device / ha_device_route
                           the rows and routes — the COMPOSED OUTPUT, where every
                           default has already been expanded

So this does not reconstruct the overlay. It reconstructs what the overlay PRODUCES, which
is what `_compose` actually consumes. `defaults` comes back empty because every route it
would have expanded is already a row.

NOTHING HERE FALLS BACK TO A FILE. A read that fails raises, named, and the caller decides: a compose
that silently finds nothing is worse than a refusal.
"""

import collections.abc
import json
import logging
import pathlib
import typing

import register_publish
import store_cache

import homes

_log = logging.getLogger("rakhwala")


# THE DRIVERS AND THE DEVICE TYPES SHIP WITH THE CODE: what a driver sends and what a type can say are this build's, and change by a commit. The
# register job still saves them beside the devices; nothing that serves reads that copy.
SHIPPED = {"device_types": ("device-types.json", "type", register_publish.flatten_type),
           "drivers": ("drivers.json", "driver", register_publish.flatten_driver)}
_SHIPPED_DIR = pathlib.Path(__file__).resolve().parent / "data" / "register"
_shipped_cache: dict = {}


def shipped() -> dict[str, list[dict[str, typing.Any]]]:
    """{set: its rows}, as the store would hand them. A key no column holds is refused by name."""
    if not _shipped_cache:
        for name, (file, _key, flatten) in SHIPPED.items():
            dropped: dict = {}
            rows = [flatten(r, dropped) for r in json.loads((_SHIPPED_DIR / file).read_text())]
            if dropped:
                raise ValueError(f"{file} carries {sorted(dropped[name])}, which no column holds")
            _shipped_cache[name] = [{k: v for k, v in r.items() if v is not None} for r in rows]
    return dict(_shipped_cache)


_listed_cache: dict = {}


def _file() -> dict[str, dict[str, dict[str, typing.Any]]]:
    """What the home's own `devices.json` lists, its columns, types and drivers checked once: a word
    this build does not know is refused by name. The store's cells stand over the file's."""
    if not _listed_cache:
        said = homes.listed()
        types = {t["type"] for t in shipped()["device_types"]}
        drivers_ = {d["driver"] for d in shipped()["drivers"]}
        for key, d in said["devices"].items():
            alien = sorted(set(d) - {"key", "routes"} - set(DEVICE_CELLS))
            alien += sorted({c for r in d.get("routes") or [] for c in r} - set(ROUTE_CELLS))
            if alien:
                raise homes.BadSettings(f"devices.json: {key} carries {alien}, which is no cell of a device "
                                        f"or a route")
            if d["type"] not in types:
                raise homes.BadSettings(f"devices.json: {key} is a {d['type']!r}, which is no type here")
            for r in d.get("routes") or []:
                if r["driver"] not in drivers_:
                    raise homes.BadSettings(f"devices.json: {key} is driven by {r['driver']!r}, which is no "
                                            f"driver here")
        _listed_cache.update(said)
    return _listed_cache


class StoreUnavailable(Exception):
    """The register store did not answer. Named, never silently emptied."""


# ONE READ PER TTL, SHARED. `_compose` is already cached at 45s, and this sits under
# it — without a cache of its own every cold composition would page five tables. The number
# is deliberately longer than the composition's: what a thing IS changes when somebody edits
# the register, not when a light turns on.
# A CONSTANT, NOT AN ENVIRONMENT READ: a cache interval is a property of this code, not a
# deployment fact. DEVICES_TTL_SECONDS above it is a constant for the same reason.

# WHAT A SERVING DOOR WAITS FOR THE STORE, and it is not what a publish waits.
# read_rows() defaults to 60s PER PAGE and pages fifteen tables, so one slow store could
# hold a door for minutes: requests are admitted and do not complete while the unit stays
# running. Every door that hangs — /v1/register,
# /health, /actuator/info — needs these rows. A serving read is therefore BOUNDED, and the
# offline paths (publish, --check, corrections) keep their own longer timeouts, because a
# check that gives up early reports a defect that is not there.
# HELD AND REFRESHED BEHIND THE CALLER — the policy is store_cache.Held, shared with
# estate_store so there is ONE copy of it; the numbers are this hold's.
SERVE_TIMEOUT_SECONDS = 15
SLOW_TABLE_SECONDS = 5.0
SLOW_READ_SECONDS = 3.0

# THE HOLD'S FOUR NUMBERS, chosen from what a day of them costs
# the store: four tables and what a person said of them, one request each, every period.
# period = ttl − budget − the reader's request timeout = 600 − 90 − 15 = 495s, so about 880 requests a day; the
# ceiling is the number for this hold.
TTL_SECONDS = 600
BUDGET_SECONDS = 90
FLOOR_SECONDS = SERVE_TIMEOUT_SECONDS
CEILING_REQUESTS_A_DAY = 2000

# THE TABLES THIS HOLD READS: those the publish writes, less what ships with the code, and `reach`
#, which every route names and the composition grades each route against.
HOLD_TABLES = {**{k: t for k, t in register_publish.SETS_TO_TABLE.items() if k not in SHIPPED},
               "reach": "haReach"}
# How old each table's answer is where a copy gave it, by table; empty while the newest is held.
_ages: dict = {}


def _read(budget: int, on_table: collections.abc.Callable[..., typing.Any]) -> dict[str, list[dict[str, typing.Any]]]:
    _ages.clear()
    return {**register_publish.read_rows(timeout=SERVE_TIMEOUT_SECONDS, budget=budget,
                                         on_table=on_table, tables=HOLD_TABLES, copy_ok=True,
                                         ages=_ages), **shipped()}

_held = store_cache.Held(
    name="register-store",
    read=_read,
    unavailable=lambda why: StoreUnavailable(
        f"the register store {why}. This process composes the curated register from khajana "
        f"and holds no local copy — there is nothing to fall back to and it "
        f"will not invent one."),
    log=_log, ttl=TTL_SECONDS, budget=BUDGET_SECONDS, floor=FLOOR_SECONDS,
    ceiling=CEILING_REQUESTS_A_DAY, request_timeout=SERVE_TIMEOUT_SECONDS,
    requests_per_attempt=len(HOLD_TABLES) + 1, slow_read=SLOW_READ_SECONDS,
    slow_table=SLOW_TABLE_SECONDS)


def _rows(fresh: bool = False) -> dict[str, list[dict[str, typing.Any]]]:
    return _held.fresh() if fresh else _held.get()


def reread() -> dict[str, list[dict[str, typing.Any]]] | None:
    """The hold's rows read NOW, from the store's writer and never from a copy — for a
    composition that is saved whole: old rows would go over new ones under a mark that still
    matches, and it must carry what a writer just put in the store. The register job's before-pass posts a person's
    row and then publishes the front's composition; a front hold older than that post composes
    without the row, and the whole-set PUT retires what the pass had just written."""
    def read(budget: int) -> dict[str, list[dict[str, typing.Any]]]:
        rows = register_publish.read_rows(timeout=SERVE_TIMEOUT_SECONDS, budget=budget,
                                          tables=HOLD_TABLES)
        _ages.clear()
        return {**rows, **shipped()}
    return _held.newest(read)


def _norm(row: dict[str, typing.Any]) -> dict[str, typing.Any]:
    """A store row by its snake_case column names, with the store's own bookkeeping gone."""
    out = {}
    for k, v in row.items():
        n = register_publish._norm_key(k)
        if n in ("id", "isdeleted", "created"):
            continue
        out[n] = v
    return out


def _un(v: list[str] | str | None) -> typing.Any:
    """A JSON column comes back as TEXT — the flattener serialised it (see _JSON_COLUMNS).

    THIS MUST BE THE EXACT INVERSE OF `register_publish._dumps`: parsing only text that opens
    with `[` or `{` leaves a JSON column holding a STRING scalar still carrying its quotes, and
    the next publish serialises it AGAIN. For example, `drivers.limits` on
    `hue` and `powerview`, the two whose limits are prose rather than an object:

        store holds   "A move takes about 20 s ..."
        compose sent  "\\"A move takes about 20 s ...\\""

    and a third publish would have added a third layer. It could only appear once the
    composer READ from the store — while the drivers came from a file, the
    value was a Python string on both sides and nothing round-tripped it. `register
    --check`'s row-for-row comparison caught it on the first run after the deploy, which
    is the whole reason that check compares cells rather than counts.

    So: parse anything that is valid JSON, because `_dumps` never emits anything else. A
    value that does NOT parse was written by something other than this flattener and is
    returned untouched rather than guessed at.
    """
    if not isinstance(v, str):
        return v
    try:
        return json.loads(v)
    except ValueError:   # the text itself is the value
        return v


def _pick(row: dict[str, typing.Any], *names: str) -> typing.Any:
    for n in names:
        k = register_publish._norm_key(n)
        if k in row:
            return row[k]
    return None


def _listed(n: dict[str, typing.Any]) -> list[str]:
    """The row's `curated_columns` — the cells a person's door wrote — as a list of names."""
    v = _un(_pick(n, "curated_columns"))
    return [c for c in v if isinstance(c, str)] if isinstance(v, list) else []


# The device cells a listed row can carry, curated and discovered alike: a person-inserted row
# is composed whole from its listed cells, so the overlay serves whatever the
# list names, not only the curated set.
DEVICE_CELLS = tuple(c for c in register_publish.DEVICE_COLUMNS if c != "key")
ROUTE_CELLS = tuple(c for c in register_publish.ROUTE_COLUMNS if c != "device_key")


def overlay(fresh: bool = False) -> dict[str, dict[str, dict[str, typing.Any]]]:
    """`{"devices": {key: {...}}, "defaults": {...}}` — the cells a PERSON wrote, and nothing else.

    THE OVERLAY IS THE SET OF CELLS A PERSON WROTE. Every device and route
    row carries `curated_columns`, the list of columns a person's door has written; this reads
    the listed cells and nothing else. A value the publish itself inserted is never read back
    as a decision — before the list, every cell the last publish wrote came back here and was
    served as though somebody had chosen it.

    A route is served when its row lists anything: its listed cells, beside its `kind` and
    `driver`, which are its key. A device row is served when it lists a cell or holds a listed
    route. An unlisted row is not served: the publish wrote it, and the next composition
    writes it again from its sources.

    The templates are not in the store and cannot be: `defaults` is the family route templates
    of homes.json, configuration rather than inventory.
    """
    rows = _rows(fresh)
    routes_by_key: dict = {}
    for r in rows.get("routes") or []:
        n = _norm(r)
        listed = _listed(n)
        if not listed:
            continue
        # A LISTED ROUTE COMPOSES WHOLE (the whole row when a person inserted
        # it): every cell its list names, and every other cell its row holds a value for —
        # kind and driver (its key), reach, gateway_id, auth_ref, auth_env, set when a person
        # inserts the row and never by PATCH. The store's insert door lists only the curated cells
        # it was handed, and a driver cannot address a device without its
        # gateway_id; a null stored cell never blanks what a template gives.
        cells = {c: _pick(n, c) for c in ROUTE_CELLS
                 if c in listed or _pick(n, c) not in (None, "")}
        routes_by_key.setdefault(_pick(n, "device_key"), []).append(cells)
    devices = {k: {c: v for c, v in d.items() if c != "key"} for k, d in _file()["devices"].items()}
    for d in rows.get("devices") or []:
        n = _norm(d)
        key = _pick(n, "key")
        if not key:
            continue
        listed = _listed(n)
        own = {c: _pick(n, c) for c in DEVICE_CELLS if c in listed}
        if key in routes_by_key:
            own["routes"] = routes_by_key[key]
        if own:
            devices[key] = {**devices.get(key, {}), **own}
    return {"defaults": homes.TEMPLATES, "devices": devices}


# NULL IS AN ANSWER, and dropping the key is not the same as declaring it null. The read
# door omits a column that holds nothing, so a
# reconstruction that only emits what came back turns `"headline": null` — which
# device_types declares deliberately, and which tests-grid.py grades — into a MISSING key.
# So every kind is rebuilt over its full declared column list, with None where the door was
# silent. Caught by tests-grid.py on five types: hue-bridge, drape, solar-gateway, camera,
# appliance.
# `rows`, WHERE A CALLER HANDS THEM, ARE READ INSTEAD OF THE HOLD: the `register` job's grade
# reads the store directly after its corrections land and shapes those rows here,
# never through a hold filled before them.
def device_types(fresh: bool = False, rows: dict[str, list[dict[str, typing.Any]]] | None = None) -> list[dict[str, typing.Any]]:
    out = []
    for r in (_rows(fresh) if rows is None else rows).get("device_types") or []:
        n = _norm(r)
        t = {"type": _pick(n, "type"),
             "headline": _pick(n, "headline"), "label": _pick(n, "label"),
             "state": _un(_pick(n, "state")), "actions": _un(_pick(n, "actions"))}
        c = _pick(n, "comment")
        if c:
            t["$comment"] = c
        # `sleeps` IS A CURATED COLUMN: carried when the store
        # serves it, and absent from the row where the store holds nothing for it.
        if _pick(n, "sleeps") is not None:
            t["sleeps"] = _pick(n, "sleeps")
        out.append(t)
    return out


def drivers(fresh: bool = False, rows: dict[str, list[dict[str, typing.Any]]] | None = None) -> list[dict[str, typing.Any]]:
    out = []
    for r in (_rows(fresh) if rows is None else rows).get("drivers") or []:
        n = _norm(r)
        d = {c: (_un(_pick(n, c)) if c in register_publish._JSON_COLUMNS else _pick(n, c))
             for c in register_publish.DRIVER_COLUMNS}
        out.append(d)
    return out


def knowledge(fresh: bool = False, rows: dict[str, list[dict[str, typing.Any]]] | None = None) -> list[dict[str, typing.Any]]:
    out = []
    for r in (_rows(fresh) if rows is None else rows).get("knowledge") or []:
        n = _norm(r)
        out.append({c: _pick(n, c) for c in register_publish.KNOWLEDGE_COLUMNS})
    return out


def reaches(fresh: bool = False, rows: dict[str, list[dict[str, typing.Any]]] | None = None) -> dict[typing.Any, dict[str, typing.Any]]:
    """{key: row} — the reach table. A route names one of these keys, and a route
    whose reach has no row here is refused at compose and at publish."""
    cells = ("key", "kind", "depth_ceiling", "min_period_seconds", "min_period_source", "locality")
    out = {k: {c: r.get(c) for c in cells} for k, r in _file()["reaches"].items()}
    for r in (_rows(fresh) if rows is None else rows).get("reach") or []:
        n = _norm(r)
        key = _pick(n, "key")
        if key:
            out[key] = {c: _pick(n, c) for c in cells}
    return out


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
            "register-store": {**_held.state(),
                               **({"copy_age_seconds": max(_ages.values())} if _ages else {})},
    }
