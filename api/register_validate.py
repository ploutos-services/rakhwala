"""The validator: the store's rows and the composed devices against schema.json.

WHAT IT GRADES. Every row the register serves, against the shape the schema declares for its
kind — the type, driver, knowledge and reach rows, the six information tables, and the composed
devices in their SERVED form (`key` removed, as `register.everything()` serves them). Keys and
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

import json
import pathlib
import re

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


def _schema():
    """The schema, each of its `house` cells taking the homes of homes.json beside what it lists."""
    s = json.loads(SCHEMA_PATH.read_text())
    for d in s["$defs"].values():
        house = (d.get("properties") or {}).get("house") or {}
        if "enum" in house:
            house["enum"] = [*homes.NAMES, *house["enum"]]
    return s


def _validator(defname):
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


def served(device):
    """A composed device in its served form: `key` removed, as `everything()` serves it."""
    return {k: v for k, v in device.items() if k != "key"}


def _where(err):
    path = "/".join(str(p) for p in err.absolute_path)
    return f"{path}: {err.message}" if path else err.message


def shape_refusals(kind, rows):
    """[(name, reason)] for every row of one kind its schema definition refuses."""
    defname, name_of = KINDS[kind]
    v = _validator(defname)
    out = []
    for r in rows or []:
        subject = served(r) if kind == "devices" else r
        errors = sorted(v.iter_errors(subject), key=lambda e: list(e.absolute_path))
        if errors:
            out.append((name_of(r), "; ".join(_where(e) for e in errors[:3])
                        + (f"; and {len(errors) - 3} more" if len(errors) > 3 else "")))
    return out


# ── the rules a JSON Schema cannot say ─────────────────────────────────────────────────

def _placeholders(value):
    return set(re.findall(r"\{(\w+)\}", json.dumps(value, ensure_ascii=False)))


def _params_of(types):
    return {p.get("name") for t in types for a in t.get("actions") or []
            for p in a.get("params") or [] if p.get("name")}


def param_refusals(device_types):
    """A type param named `reading`, or for a key `_wire_values` fills."""
    import act
    refused = act.refused_param_names()
    out = []
    for t in device_types or []:
        for a in t.get("actions") or []:
            for p in a.get("params") or []:
                if p.get("name") in refused:
                    out.append((f"type:{t.get('type')}",
                                (f"action {a.get('verb')!r}: param {p.get('name')!r} is a name the "
                                f"door writes over a param — `reading` or a key `_wire_values` "
                                f"fills")))
    return out


def _texts(value):
    """Every text inside a template."""
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, list):
        return [t for v in value for t in _texts(v)]
    return [value] if isinstance(value, str) else []


def template_refusals(drivers, device_types):
    """A `wire: http` template naming a placeholder outside its driver's inputs."""
    import act
    by_type = {t.get("type"): t for t in device_types or []}
    out = []
    for d in drivers or []:
        if d.get("wire") != "http":
            continue          # a branch wire's template is a description its branch never reads
        carries = d.get("carries")
        types = ([by_type[t] for t in carries if t in by_type] if isinstance(carries, dict)
                 else list(by_type.values()))
        inputs = _params_of(types) | act.wire_inputs(d.get("driver"))
        for c in d.get("calls") or []:
            outside = sorted(_placeholders([c.get("path"), c.get("query"), c.get("body")])
                             - inputs)
            for text in _texts([c.get("query"), c.get("body")]):
                if _placeholders(text) and not re.fullmatch(r"\{\w+\}", text):
                    out.append((f"driver:{d.get('driver')}",
                                (f"call {c.get('verb')!r} has {text!r}: a query or a body takes a whole value, never "
                                 f"one inside a text")))
            if outside:
                out.append((f"driver:{d.get('driver')}",
                            (f"call {c.get('verb')!r} names {', '.join('{' + o + '}' for o in outside)}"
                            f", outside the driver's inputs ({', '.join(sorted(inputs))})")))
    return out


def gateway_refusals(device_types):
    """Each gateway type declares `members` as `json`; the solar gateway also `tz`."""
    out = []
    for t in device_types or []:
        want = GATEWAY_FIELDS.get(t.get("type"))
        if not want:
            continue
        fields = {f.get("field"): f for f in t.get("state") or []}
        for w in want:
            if w not in fields:
                out.append((f"type:{t.get('type')}", f"a gateway type declares no `{w}`"))
            elif w == "members" and fields[w].get("datatype") != "json":
                out.append((f"type:{t.get('type')}",
                            f"`members` is {fields[w].get('datatype')!r}, not `json`"))
    return out


def _in_range(field, value):
    """Is `value` one the field's range admits, under the range grammar?"""
    dt, rng = field.get("datatype"), field.get("range")
    if value is None:
        return bool(field.get("nullable"))
    if dt == "boolean":
        return isinstance(value, bool)
    if not rng or str(rng).rstrip().endswith("…"):
        return True
    rng = str(rng)
    if "|" in rng:
        text = json.dumps(value) if isinstance(value, bool) else str(value)
        return text in {o.strip() for o in rng.split("|")}
    m = re.fullmatch(r"\s*(-?[\d.]+)\s*\.\.\s*(-?[\d.]+)\s*", rng)
    if m:
        try:
            return float(m.group(1)) <= float(value) <= float(m.group(2))
        except (TypeError, ValueError):
            return False
    return True


def _route_reach(device):
    routes = device.get("routes") or []
    pref = [r for r in routes if r.get("preferred")] or routes
    return pref[0].get("reach") if pref else None


def requires_refusals(device_types, devices=None):
    """`requires`: its device resolves, its field is declared, its value is in range."""
    by_type = {t.get("type"): t for t in device_types or []}
    out = []
    for t in device_types or []:
        for a in t.get("actions") or []:
            for r in a.get("requires") or []:
                name = f"type:{t.get('type')}"
                target = t.get("type") if r.get("device") == "self" else r.get("device")
                if target not in by_type:
                    out.append((name, (f"action {a.get('verb')!r} requires device "
                                      f"{r.get('device')!r}, which is neither `self` nor a type")))
                    continue
                fields = {f.get("field"): f for f in by_type[target].get("state") or []}
                field = fields.get(r.get("field"))
                if field is None:
                    out.append((name, (f"action {a.get('verb')!r} requires {target}."
                                      f"{r.get('field')}, a field {target} does not declare")))
                    continue
                if not _in_range(field, r.get("equals")):
                    out.append((name, (f"action {a.get('verb')!r} requires {target}."
                                      f"{r.get('field')} == {r.get('equals')!r}, outside its range "
                                      f"{field.get('range')!r}")))
                if r.get("device") == "self" or devices is None:
                    continue
                for d in devices:
                    if d.get("type") != t.get("type") or not d.get("routes"):
                        continue
                    reach = _route_reach(d)
                    found = [x for x in devices if x.get("type") == target
                             and any(rt.get("reach") == reach for rt in x.get("routes") or [])]
                    if len(found) != 1:
                        out.append((name, (f"action {a.get('verb')!r} requires a {target} on "
                                          f"{reach} for {d.get('name')!r}, and that reach holds "
                                          f"{len(found)}")))
    return out


def grade(sets):
    """[(name, reason)] — every row the validator refuses, sorted by name.

    `sets` holds the kinds of `KINDS` that are graded: each a list of rows in the shape the
    register serves them (`reaches` a list of reach rows; `devices` the composed rows, `key`
    included — they are graded in their served form). A kind absent from `sets` is not graded.
    """
    out = []
    for kind in KINDS:
        if kind in sets and sets[kind] is not None:
            out.extend(shape_refusals(kind, sets[kind]))
    types = sets.get("device_types") or []
    out.extend(param_refusals(types))
    out.extend(template_refusals(sets.get("drivers") or [], types))
    out.extend(gateway_refusals(types))
    out.extend(requires_refusals(types, sets.get("devices")))
    return sorted(set(out))


# The six information kinds the schema shapes, by their estate_publish set names.
INFORMATION = ("things", "networks", "endpoints", "artefacts", "services", "credentials")


def shaped(rows):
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


def from_store(read_rows):
    """{kind: rows} read DIRECTLY from the store — `register_publish.read_rows`, the read the
    corrections pass uses, never a hold. A read that fails raises its own refusal."""
    import estate_publish
    import register_store
    tables = dict(register_store.HOLD_TABLES)
    tables.update({k: estate_publish.TABLES[k] for k in INFORMATION})
    return shaped(read_rows(tables=tables))


def from_holds():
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


def _shape_of(table):
    """The kind of `KINDS` a table's rows are, or None where the schema states no shape for them."""
    import estate_publish
    import keep
    import register_publish
    names = {**{k: t for k, t in register_publish.SETS_TO_TABLE.items()}, "reaches": "haReach",
             **{k: estate_publish.TABLES[k] for k in INFORMATION}}
    return next((k for k, t in names.items() if keep.table_of(t) == keep.table_of(table)), None)


def _device_cells(row):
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


def _as_served(kind, row):
    """One stored row of a kind the register reads by itself, as its reader gives it."""
    import estate_store
    import register_store
    if kind == "reaches":
        # With the home's own listed reaches beside it: this row, by its key.
        return register_store.reaches(rows={"reach": [row]}).get(row.get("key"), {})
    reader = getattr(estate_store if kind in INFORMATION else register_store, kind)
    return next(iter(reader(rows={kind: [row]})), {})


def write_refusals(table, row, whole):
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
    return [_where(e) for e in sorted(errors, key=lambda e: [str(p) for p in e.absolute_path])]


def _of_absent(err, subject, absent, whole):
    """Is this fault about nothing but cells the write does not carry?"""
    if err.absolute_path:
        return err.absolute_path[0] in absent
    if err.validator == "required":
        gone = {c for c in err.validator_value if c not in subject}
        return not whole or gone <= absent
    return not whole


def rows_that_do_not_fit(sets, devices):
    """{set: {the key of a row: reason}} — what a publish of these sets leaves out. `devices` are
    the composed rows the sets were made of, graded with their routes."""
    import register_store
    out: dict[str, dict] = {"devices": {}, "device_types": {}, "drivers": {}, "knowledge": {}}
    for d in devices:
        for _name, why in shape_refusals("devices", [d]):
            out["devices"][d.get("key")] = why
    # Only the sets that came: a publish of the facts alone says nothing of the types.
    types = register_store.device_types(rows=sets if sets.get("device_types") else register_store.shipped())
    drivers = register_store.drivers(rows=sets) if sets.get("drivers") else []
    facts = register_store.knowledge(rows=sets) if sets.get("knowledge") else []
    ruled = param_refusals(types) + gateway_refusals(types)
    for t in types:
        whys = [w for _n, w in shape_refusals("device_types", [t])]
        whys += [w for n, w in ruled if n == f"type:{t.get('type')}"]
        if whys:
            out["device_types"][t.get("type")] = "; ".join(whys)
    ruled = template_refusals(drivers, types)
    for d in drivers:
        whys = [w for _n, w in shape_refusals("drivers", [d])]
        whys += [w for n, w in ruled if n == f"driver:{d.get('driver')}"]
        if whys:
            out["drivers"][d.get("driver")] = "; ".join(whys)
    for k in facts:
        for _name, why in shape_refusals("knowledge", [k]):
            out["knowledge"][(k.get("subject"), k.get("fact"))] = why
    return out


def refused_names(refusals):
    """The refused rows' names, each once, in order."""
    seen = []
    for name, _why in refusals:
        if name not in seen:
            seen.append(name)
    return seen


def null_refusals(type_row, reading):
    """[(field, why)] — a served null graded by the field's `nullable`.

    `reading` maps a field to its value, or to the triple `(value, as_of, source)`. A null on a
    `nullable: false` field is red; on `nullable: true` it is a value. A null whose `as_of` is
    null is an ABSENCE — no reading exists, its source says why — and is outside this grade.
    This grades the readings it is handed."""
    out = []
    for f in (type_row or {}).get("state") or []:
        if f.get("field") not in (reading or {}):
            continue
        got = reading[f["field"]]
        if isinstance(got, (tuple, list)) and len(got) == 3:
            value, as_of, _source = got
            if value is None and as_of is None:
                continue
        else:
            value = got
        if value is None and not f.get("nullable"):
            out.append((f["field"], "served null on a field declared `nullable: false`"))
    return out


# ── what is reported and never refused ────────────────────────────────────────────────

def _carried(driver, type_name, fields):
    """The fields a route of this driver carries for a type: its `carries`, or every field
    where the driver declares none for the type (unmeasured, not a narrowing)."""
    carries = (driver or {}).get("carries")
    if isinstance(carries, dict) and type_name in carries:
        return set(carries[type_name] or [])
    return set(fields)


def derived_periods(device_types, drivers, devices, reaches):
    """{reach: {"derived", "floor", "period", "devices"}} — each reach's refresh period.

    derived = min(half the smallest max_age_seconds, the smallest history_seconds) over every
    field every device on the reach carries by that route; period = max(derived, the reach
    row's min_period_seconds). A reach whose fields are all `meta` has no period: it never
    cycles. `devices` are the composed rows."""
    by_type = {t.get("type"): t for t in device_types or []}
    by_driver = {d.get("driver"): d for d in drivers or []}
    ages: dict = {}
    hist: dict = {}
    count: dict = {}
    for dev in devices or []:
        t = by_type.get(dev.get("type")) or {}
        fields = {f.get("field"): f for f in t.get("state") or []}
        for r in dev.get("routes") or []:
            reach = r.get("reach")
            if not reach:
                continue
            count[reach] = count.get(reach, 0) + 1
            for name in _carried(by_driver.get(r.get("driver")), dev.get("type"), fields):
                f = fields.get(name)
                if not f:
                    continue
                if isinstance(f.get("max_age_seconds"), (int, float)):
                    ages.setdefault(reach, []).append(f["max_age_seconds"])
                if isinstance(f.get("history_seconds"), (int, float)):
                    hist.setdefault(reach, []).append(f["history_seconds"])
    out = {}
    for reach in sorted(count):
        terms = ([min(ages[reach]) / 2] if reach in ages else []) \
            + ([min(hist[reach])] if reach in hist else [])
        floor = ((reaches or {}).get(reach) or {}).get("min_period_seconds")
        derived = min(terms) if terms else None
        period = (None if derived is None else
                  max(derived, float(floor)) if floor is not None else derived)
        out[reach] = {"derived": derived, "floor": floor, "period": period,
                      "devices": count[reach]}
    return out


def age_reports(device_types, drivers, devices, reaches):
    """[(reach, type.field, max_age, floor)] — a field whose age is under twice its reach's
    floor is served `stale` between cycles: reported, never refused."""
    by_type = {t.get("type"): t for t in device_types or []}
    by_driver = {d.get("driver"): d for d in drivers or []}
    out = set()
    for dev in devices or []:
        t = by_type.get(dev.get("type")) or {}
        fields = {f.get("field"): f for f in t.get("state") or []}
        for r in dev.get("routes") or []:
            floor = ((reaches or {}).get(r.get("reach")) or {}).get("min_period_seconds")
            if floor is None:
                continue
            for name in _carried(by_driver.get(r.get("driver")), dev.get("type"), fields):
                age = (fields.get(name) or {}).get("max_age_seconds")
                if isinstance(age, (int, float)) and age < 2 * float(floor):
                    out.add((r.get("reach"), f"{dev.get('type')}.{name}", age, floor))
    return sorted(out)


def not_carried(device_types, drivers, devices):
    """[(device, driver, verb, field)] — a route where an action's `requires` or `verify`
    field is not carried by declaration (7.4: `--check` names each). There the attempt is the
    probe; it refuses nothing at compose."""
    import act
    by_type = {t.get("type"): t for t in device_types or []}
    by_driver = {d.get("driver"): d for d in drivers or []}
    out = set()
    for dev in devices or []:
        t = by_type.get(dev.get("type"))
        if not t:
            continue
        for a in t.get("actions") or []:
            wanted = {r.get("field") for r in a.get("requires") or []
                      if r.get("device") == "self"} \
                | {v.get("field") for v in act.verify_entries(a)}
            for r in dev.get("routes") or []:
                carries = (by_driver.get(r.get("driver")) or {}).get("carries")
                if not isinstance(carries, dict):
                    continue
                have = set(carries.get(dev.get("type")) or [])
                for f in sorted(x for x in wanted if x and x not in have):
                    out.add((dev.get("name"), r.get("driver"), a.get("verb"), f))
    return sorted(out)


# ── the arm line the `register` job writes last ──────────────────────────────────

# One journal message after the run door's prefix: 1024 bytes less `[<run id>] `, the run id at
# most 80 characters — `ops_job` admits `[A-Za-z0-9._-]{1,80}`. Every line the job writes about
# a refused row is held to it, so `logger` never splits one and drops the pieces after the first.
LINE_BYTES = 941


def fit(line, limit=LINE_BYTES):
    """The line cut to `limit` bytes of UTF-8, never inside a character."""
    raw = line.encode("utf-8")
    if len(raw) <= limit:
        return line
    return raw[:limit - 3].decode("utf-8", "ignore") + "..."


def arm_line(published, names=None, grade_error=None):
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


def row_lines(refusals):
    """One line per refused row, above the arm line, each within one journal message."""
    by: dict = {}
    for name, why in refusals:
        by.setdefault(name, []).append(why)
    return [fit(f"REFUSED {name} — {'; '.join(whys)}") for name, whys in by.items()]
