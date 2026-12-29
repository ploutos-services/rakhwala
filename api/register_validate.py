"""The validator: the store's rows and the composed devices against schema.json.

WHAT IT GRADES. Every row the register serves, against the shape the schema declares for its
kind — the type, driver, knowledge and reach rows, the six information tables, and the composed
devices in their SERVED form (`key` removed, as `compose.everything()` serves them). Keys and
values both: a key no shape declares is refused, and so is a value its enum does not admit. The
shapes are closed (`additionalProperties: false`), so a row grows a key only when the schema does.

Beside the shapes, the rules a JSON Schema cannot say, each graded here by name:

    params      a param named `reading`, or for a key `_wire_values` fills (the door writes over
                those), is refused; `…` in a param's range is the schema's
    templates   a `wire: http` driver's template naming a placeholder outside that driver's
                inputs — its types' params, its `_wire_values` keys, the values `act()` derives —
                is refused; a branch wire's template is a description and is exempt
    gateways    each gateway type declares `members` as `json`, and the solar gateway `tz`
    requires    `device` is `self` or a type, and with the composition in hand that type
                resolves to exactly one device on the reach of each routed device of the acting
                type; the field is one the target type declares; `equals` lies in its range

WHERE IT RUNS, AND WHAT A REFUSAL DOES THERE. Before a save it REFUSES: `register_publish.py` saves
no row that breaks its shape (`write_refusals`, `rows_that_do_not_fit`; design rakhwala-rows-that-fit).
In the owner at compose it REPORTS: the
composition is still served and health names the rows, because the rows that turn it green are
written by the `register` job after the deploy's gate. `api --check` writes each refused row
INCONCLUSIVE (rc 3). The `register` job grades the store's rows itself after its corrections'
after-pass, read directly from the store. `register --check` FAILS on a refused row, and so does
the suite over the snapshot.

THE NUMBERS IT DERIVES. Each reach's refresh period: `derived = min(half the smallest
max_age_seconds, the smallest history_seconds)` over the fields its routes carry, and
`period = max(derived, min_period_seconds)`. A field whose age is under twice its reach's floor
is reported, never refused — it is served `stale` between cycles.
"""

import collections.abc
import json
import pathlib
import typing

import validate_rules

import homes

SCHEMA_PATH = pathlib.Path(__file__).resolve().parent / "data" / "register" / "schema.json"

# Each kind the validator grades: the schema's definition and how a refused row is named.
KINDS = {
    "device_types": ("device_type", lambda r: f"type:{r.get('type')}"),
    "drivers": ("driver", lambda r: f"driver:{r.get('driver')}"),
    "knowledge": ("knowledge", lambda r: f"knowledge:{r.get('subject')}: {str(r.get('fact'))[:60]}"),
    "reaches": ("reach", lambda r: f"reach:{r.get('key')}"),
    "things": ("thing", lambda r: f"thing:{r.get('house')}/{r.get('name')}"),
    "networks": ("network", lambda r: f"network:{r.get('house')}/{r.get('name')}"),
    "endpoints": ("endpoint", lambda r: f"endpoint:{r.get('house')}/{r.get('name')}"),
    "artefacts": ("artefact", lambda r: f"artefact:{r.get('name')}"),
    "services": ("service", lambda r: f"service:{r.get('house')}/{r.get('name')}"),
    "credentials": ("credential", lambda r: f"credential:{r.get('key')}"),
    "devices": ("device", lambda r: f"device:{r.get('key') or r.get('name')}"),
}

# THE GATEWAY TYPES AND THE FIELDS EACH MUST DECLARE: `members` on every
# gateway type, as `json`, and the solar gateway's offset `tz`.
GATEWAY_FIELDS = {
    "hue-bridge": ("members",),
    "shade-gateway": ("members",),
    "lighting-gateway": ("members",),
    "drape-gateway": ("members",),
    "solar-gateway": ("members", "tz"),
}

_VALIDATORS: dict = {}


class NotAvailable(Exception):
    """The validator cannot run here — the library is absent. Named, never a silent pass."""


def _schema() -> dict[str, typing.Any]:
    """The schema, each of its `house` cells taking the homes of homes.json beside what it lists."""
    s = json.loads(SCHEMA_PATH.read_text())
    for d in s["$defs"].values():
        house = (d.get("properties") or {}).get("house") or {}
        if "enum" in house:
            house["enum"] = [*homes.NAMES, *house["enum"]]
    return s


def _validator(defname: str) -> typing.Any:
    """One compiled validator per definition, against the whole schema's `$defs`."""
    v = _VALIDATORS.get(defname)
    if v is None:
        try:
            import jsonschema
        except ImportError as e:
            raise NotAvailable(
                "jsonschema is not installed — api/requirements.txt declares it, and the "
                "validator does not run without it") from e
        s = _schema()
        v = jsonschema.Draft202012Validator(
            {"$schema": s["$schema"], "$defs": s["$defs"], "$ref": f"#/$defs/{defname}"},
            format_checker=jsonschema.FormatChecker(["date"]))
        _VALIDATORS[defname] = v
    return v


def served(device: dict[str, typing.Any]) -> dict[str, typing.Any]:
    """A composed device in its served form: `key` removed, as `everything()` serves it."""
    return {k: v for k, v in device.items() if k != "key"}


def _where(err: typing.Any) -> str:
    path = "/".join(str(p) for p in err.absolute_path)
    return f"{path}: {err.message}" if path else err.message


# ── the rules a JSON Schema cannot say ─────────────────────────────────────────────────


def grade(sets: dict[str, list[dict[str, typing.Any]]]) -> list[tuple[str, str]]:
    """[(name, reason)] — every row the validator refuses, sorted by name.

    `sets` holds the kinds of `KINDS` that are graded: each a list of rows in the shape the
    register serves them (`reaches` a list of reach rows; `devices` the composed rows, `key`
    included — they are graded in their served form). A kind absent from `sets` is not graded.
    """
    out = []
    for kind in KINDS:
        if kind in sets and sets[kind] is not None:
            out.extend(validate_rules.shape_refusals(kind, sets[kind]))
    types = sets.get("device_types") or []
    out.extend(validate_rules.param_refusals(types))
    out.extend(validate_rules.template_refusals(sets.get("drivers") or [], types))
    out.extend(validate_rules.gateway_refusals(types))
    out.extend(validate_rules.requires_refusals(types, sets.get("devices")))
    return sorted(set(out))


# The six information kinds the schema shapes, by their estate_publish set names.
INFORMATION = ("things", "networks", "endpoints", "artefacts", "services", "credentials")


def shaped(rows: dict[str, list[dict[str, typing.Any]]]) -> dict[str, list[dict[str, typing.Any]]]:
    """{kind: rows} in the register's served shapes, from raw store rows keyed by set name —
    the register store's six sets and the information tables, through each one's own reader."""
    import estate_store
    import register_store
    rows = {**register_store.shipped(), **rows}
    out = {"device_types": register_store.device_types(rows=rows),
           "drivers": register_store.drivers(rows=rows),
           "knowledge": register_store.knowledge(rows=rows),
           "reaches": list(register_store.reaches(rows=rows).values())}
    for k in INFORMATION:
        out[k] = getattr(estate_store, k)(rows=rows)
    return out


def from_store(read_rows: collections.abc.Callable[..., typing.Any]) -> dict[str, list[dict[str, typing.Any]]]:
    """{kind: rows} read DIRECTLY from the store — `register_publish.read_rows`, the read the
    corrections pass uses, never a hold. A read that fails raises its own refusal."""
    import estate_publish
    import register_store
    tables = dict(register_store.HOLD_TABLES)
    tables.update({k: estate_publish.TABLES[k] for k in INFORMATION})
    return shaped(read_rows(tables=tables))


def from_holds() -> dict[str, list[dict[str, typing.Any]]]:
    """{kind: rows} as this process holds them — the owner's inputs at compose."""
    import register
    import register_store
    out = {"device_types": register.device_types(), "drivers": register.drivers(),
           "knowledge": register.knowledge(),
           "reaches": list(register_store.reaches().values())}
    for k in INFORMATION:
        out[k] = getattr(register, k)()
    return out


# ── before a save (design rakhwala-rows-that-fit) ──────────────────────────────────────

# The columns of a stored device that its shape holds inside an object.
_INSIDE = {**{c: ("ids", c) for c in ("mac", "serial", "gateway_id", "dhcp_hostname", "vendor_id")},
           "network_segment": ("network", "segment"), "ip": ("network", "ip"),
           "ip_kind": ("network", "ip_kind"), "reachable_from": ("network", "reachable_from")}


def _shape_of(table: str) -> str | None:
    """The kind of `KINDS` a table's rows are, or None where the schema states no shape for them."""
    import estate_publish
    import keep
    import register_publish
    names = {**{k: t for k, t in register_publish.SETS_TO_TABLE.items()}, "reaches": "haReach",
             **{k: estate_publish.TABLES[k] for k in INFORMATION}}
    return next((k for k, t in names.items() if keep.table_of(t) == keep.table_of(table)), None)


def _device_cells(row: dict[str, typing.Any]) -> dict[str, typing.Any]:
    """The cells of one stored device row, each at its own place in the shape."""
    import register_store
    out: dict = {}
    for c, v in row.items():
        if c == "key":
            continue
        if c == "reachable_from":
            v = [] if v is None else register_store._un(v)   # composed as an empty list
        if c in _INSIDE:
            top, name = _INSIDE[c]
            out.setdefault(top, {})[name] = v
        else:
            out[c] = v
    return out


def _as_served(kind: str, row: dict[str, typing.Any]) -> dict[str, typing.Any]:
    """One stored row of a kind the register reads by itself, as its reader gives it."""
    import estate_store
    import register_store
    if kind == "reaches":
        # With the home's own listed reaches beside it: this row, by its key.
        return register_store.reaches(rows={"reach": [row]}).get(row.get("key"), {})
    reader = getattr(estate_store if kind in INFORMATION else register_store, kind)
    return next(iter(reader(rows={kind: [row]})), {})


def write_refusals(table: str, row: dict[str, typing.Any], whole: bool) -> list[str]:
    """[reason] — why this write may not be saved; [] where it fits or its table has no shape.

    `whole`: the write empties every column of the program's that it leaves out, so the row is
    graded as it will stand, and only a person's column it does not carry is not held against it.
    Otherwise the cells it carries are graded and no other."""
    import keep
    kind = _shape_of(table)
    if kind is None:
        return []
    if kind in ("devices", "routes"):
        whole = False                     # completed when it is composed; the publish grades it whole
        subject = (_device_cells(row) if kind == "devices" else
                   {c: v for c, v in row.items() if c != "device_key"})
        errors = _validator("device" if kind == "devices" else "route").iter_errors(subject)
        errors = [e for e in errors if not (e.validator == "required" and not e.absolute_path)]
    else:
        subject = _as_served(kind, row)
        absent = (set(keep.persons(table)) if whole else set(subject)) - set(row)
        errors = [e for e in _validator(KINDS[kind][0]).iter_errors(subject)
                  if not _of_absent(e, subject, absent, whole)]
    return ([_where(e) for e in sorted(errors, key=lambda e: [str(p) for p in e.absolute_path])]
            or _against_the_types(kind, subject, row))


def _against_the_types(kind: str, subject: dict[str, typing.Any], row: dict[str, typing.Any]) -> list[str]:
    """[reason] — what a type or a driver that is written alone names and no type has, as a publish grades it."""
    import register_store
    if not (kind == "device_types" and "actions" in row or kind == "drivers" and "calls" in row):
        return []
    types = register_store.device_types(rows=register_store.shipped())
    if kind == "drivers":
        return [w for _n, w in validate_rules.template_refusals([subject], types)]
    types = [t for t in types if t.get("type") != subject.get("type")] + [subject]
    ruled = (validate_rules.param_refusals(types) + validate_rules.gateway_refusals(types)
             + validate_rules.requires_refusals(types))
    return [w for n, w in ruled if n == f"type:{subject.get('type')}"]


def _of_absent(err: typing.Any, subject: dict[str, typing.Any], absent: set[str], whole: bool) -> bool:
    """Is this fault about nothing but cells the write does not carry?"""
    if err.absolute_path:
        return err.absolute_path[0] in absent
    if err.validator == "required":
        gone = {c for c in err.validator_value if c not in subject}
        return not whole or gone <= absent
    return not whole


def rows_that_do_not_fit(sets: dict[str, list[dict[str, typing.Any]]],
                         devices: list[dict[str, typing.Any]] | tuple[typing.Any, ...]) -> dict[str, dict[typing.Any, str]]:
    """{set: {the key of a row: reason}} — what a publish of these sets leaves out. `devices` are
    the composed rows the sets were made of, graded with their routes."""
    import register_store
    out: dict[str, dict] = {"devices": {}, "device_types": {}, "drivers": {}, "knowledge": {}}
    for d in devices:
        for _name, why in validate_rules.shape_refusals("devices", [d]):
            out["devices"][d.get("key")] = why
    # Only the sets that came: a publish of the facts alone says nothing of the types.
    types = register_store.device_types(rows=sets if sets.get("device_types") else register_store.shipped())
    drivers = register_store.drivers(rows=sets) if sets.get("drivers") else []
    facts = register_store.knowledge(rows=sets) if sets.get("knowledge") else []
    ruled = (validate_rules.param_refusals(types) + validate_rules.gateway_refusals(types)
             + validate_rules.requires_refusals(types))
    for t in types:
        whys = [w for _n, w in validate_rules.shape_refusals("device_types", [t])]
        whys += [w for n, w in ruled if n == f"type:{t.get('type')}"]
        if whys:
            out["device_types"][t.get("type")] = "; ".join(whys)
    ruled = validate_rules.template_refusals(drivers, types)
    for d in drivers:
        whys = [w for _n, w in validate_rules.shape_refusals("drivers", [d])]
        whys += [w for n, w in ruled if n == f"driver:{d.get('driver')}"]
        if whys:
            out["drivers"][d.get("driver")] = "; ".join(whys)
    for k in facts:
        for _name, why in validate_rules.shape_refusals("knowledge", [k]):
            out["knowledge"][(k.get("subject"), k.get("fact"))] = why
    return out


def refused_names(refusals: list[tuple[str, str]] | tuple[typing.Any, ...] | collections.abc.Sequence[tuple[str, str]]) -> list[str]:
    """The refused rows' names, each once, in order."""
    seen = []
    for name, _why in refusals:
        if name not in seen:
            seen.append(name)
    return seen


# ── what is reported and never refused ────────────────────────────────────────────────


# ── the arm line the `register` job writes last ──────────────────────────────────

# One journal message after the run door's prefix: 1024 bytes less `[<run id>] `, the run id at
# most 80 characters — `ops_job` admits `[A-Za-z0-9._-]{1,80}`. Every line the job writes about
# a refused row is held to it, so `logger` never splits one and drops the pieces after the first.
LINE_BYTES = 941


def fit(line: str, limit: int = LINE_BYTES) -> str:
    """The line cut to `limit` bytes of UTF-8, never inside a character."""
    raw = line.encode("utf-8")
    if len(raw) <= limit:
        return line
    return raw[:limit - 3].decode("utf-8", "ignore") + "..."


def arm_line(published: bool, names: list[str] | None = None, grade_error: str | None = None) -> str:
    """The job's final write, one of four forms, at most LINE_BYTES bytes."""
    if not published:
        return "nothing published"
    if grade_error is not None:
        return fit(f"published; the grade did not run: {grade_error}")
    if not names:
        return "published; the validator refuses nothing"
    head = f"published; the validator refuses {len(names)} row(s): "
    shown: list = []
    for i, n in enumerate(names):
        rest = len(names) - i - 1
        tail = f", +{rest} more" if rest else ""
        trial = head + ", ".join(shown + [n]) + tail
        if len(trial.encode("utf-8")) > LINE_BYTES:
            break
        shown.append(n)
    more = len(names) - len(shown)
    if not shown:
        return fit(head + f"+{more} more")
    return fit(head + ", ".join(shown) + (f", +{more} more" if more else ""))


def row_lines(refusals: list[tuple[str, str]] | tuple[typing.Any, ...] | collections.abc.Sequence[tuple[str, str]]) -> list[str]:
    """One line per refused row, above the arm line, each within one journal message."""
    by: dict = {}
    for name, why in refusals:
        by.setdefault(name, []).append(why)
    return [fit(f"REFUSED {name} — {'; '.join(whys)}") for name, whys in by.items()]
