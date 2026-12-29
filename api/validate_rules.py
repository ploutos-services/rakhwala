"""The rules of the register, one function each: what is wrong with a set of rows, a line for each fault."""
import json
import re
import typing

import register_validate


def shape_refusals(kind: str, rows: list[dict[str, typing.Any]]) -> list[tuple[str, str]]:
    """[(name, reason)] for every row of one kind its schema definition refuses."""
    defname, name_of = register_validate.KINDS[kind]
    v = register_validate._validator(defname)
    out = []
    for r in rows or []:
        subject = register_validate.served(r) if kind == "devices" else r
        errors = sorted(v.iter_errors(subject), key=lambda e: list(e.absolute_path))
        if errors:
            out.append((name_of(r), "; ".join(register_validate._where(e) for e in errors[:3])
                        + (f"; and {len(errors) - 3} more" if len(errors) > 3 else "")))
    return out


def _placeholders(value: list[typing.Any] | str) -> set[str]:
    return set(re.findall(r"\{(\w+)\}", json.dumps(value, ensure_ascii=False)))


def _params_of(types: list[dict[str, typing.Any]]) -> set[str]:
    return {p.get("name") for t in types for a in t.get("actions") or []
            for p in a.get("params") or [] if p.get("name")}


def param_refusals(device_types: list[dict[str, typing.Any]]) -> list[tuple[str, str]]:
    """A type param named `reading`, or for a key `_wire_values` fills."""
    import calls
    refused = calls.refused_param_names()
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


def _texts(value: typing.Any) -> list[str]:
    """Every text inside a template."""
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, list):
        return [t for v in value for t in _texts(v)]
    return [value] if isinstance(value, str) else []


def template_refusals(drivers: list[dict[str, typing.Any]], device_types: list[dict[str, typing.Any]]) -> list[tuple[str, str]]:
    """A `wire: http` template naming a placeholder outside its driver's inputs."""
    import calls
    by_type = {t.get("type"): t for t in device_types or []}
    out = []
    for d in drivers or []:
        if d.get("wire") != "http":
            continue          # a branch wire's template is a description its branch never reads
        carries = d.get("carries")
        types = ([by_type[t] for t in carries if t in by_type] if isinstance(carries, dict)
                 else list(by_type.values()))
        inputs = _params_of(types) | calls.wire_inputs(d.get("driver"))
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


def gateway_refusals(device_types: typing.Any) -> list[tuple[str, str]]:
    """Each gateway type declares `members` as `json`; the solar gateway also `tz`."""
    out = []
    for t in device_types or []:
        want = register_validate.GATEWAY_FIELDS.get(t.get("type"))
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


def _in_range(field: dict[str, typing.Any], value: bool | float | str | None) -> bool:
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
        except (TypeError, ValueError):   # no number is in no range
            return False
    return True


def _route_reach(device: dict[str, typing.Any]) -> typing.Any:
    routes = device.get("routes") or []
    pref = [r for r in routes if r.get("preferred")] or routes
    return pref[0].get("reach") if pref else None


def requires_refusals(device_types: list[dict[str, typing.Any]],
                      devices: list[dict[str, typing.Any]] | None = None) -> list[tuple[str, str]]:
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


def _carried(driver: typing.Any, type_name: typing.Any, fields: dict[str, dict[str, typing.Any]]) -> set[str]:
    """The fields a route of this driver carries for a type: its `carries`, or every field
    where the driver declares none for the type (unmeasured, not a narrowing)."""
    carries = (driver or {}).get("carries")
    if isinstance(carries, dict) and type_name in carries:
        return set(carries[type_name] or [])
    return set(fields)


def derived_periods(device_types: list[dict[str, typing.Any]], drivers: list[dict[str, typing.Any]],
                    devices: list[dict[str, typing.Any]], reaches: dict[str, dict[str, typing.Any]]) -> dict[str, dict[str, typing.Any]]:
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


def age_reports(device_types: list[dict[str, typing.Any]], drivers: list[dict[str, typing.Any]],
                devices: list[dict[str, typing.Any]],
                reaches: dict[str, dict[str, typing.Any]]) -> list[tuple[typing.Any, str, float, float]]:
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


def not_carried(device_types: list[dict[str, typing.Any]], drivers: list[dict[str, typing.Any]],
                devices: list[dict[str, typing.Any]]) -> list[tuple[typing.Any, typing.Any, typing.Any, str]]:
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
