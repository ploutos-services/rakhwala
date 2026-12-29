"""rakhwala's rows, kept in khajana: save this, get that (design rakhwala-khajana).

THE ONE MODULE THAT SAVES AND GETS A ROW. Every other one asks it, most of them through the functions
of register_publish, estate_publish and ledger. Nobody else knows khajana's marks or its answers, or
presents a key to it. Health and the checks read its address, and the checks whether a key is set.

    a row        a dict of the table's columns, every one named, an empty one None. A time is
                 text with its offset; a column marked `holds: json` is the JSON as text
    a table      `haDevice`, `ha_device` and `device` are one table; khajana calls it `device`
    the columns  data/register/schema.json, section `tables`. The kinds are described to khajana
                 from it, so there is no second list
    a role       api, logic or jobs: which key the call presents, so each process reaches only
                 what its work needs

A ROW IS NEVER ALTERED. A change and a removal are new rows, and a get answers with the newest.

WHAT A PERSON SAID IS A THING OF ITS OWN. A device, a route or a scanned MAC a person
named has a `said` thing: the cells the person wrote. A get lays them over the program's cells and
names them in `curated_columns`. A program saves only the program's row, so no order of events can
make it write over a person.
"""

import functools
import json
import os
import pathlib
import re
import ssl
import time
import urllib.error
import urllib.request

SCHEMA = pathlib.Path(__file__).resolve().parent / "data" / "register" / "schema.json"

# The tables a person's words are laid over, and what names a row of each in `said`.
SAID_OF = {"device": ("key",), "device_route": ("device_key", "kind", "driver"),
           "sweep_mac": ("mac",)}

# The columns a row carries that are no column of the thing: worked out here, or khajana's.
_NOT_SAVED = ("curated_columns",)
_OWN = {"sweep_mac": ("house",)}

_TYPES = {"string": "text", "int": "whole", "bool": "flag", "date": "date", "datetime": "time",
          "quantity": "number(6)", "money": "number(6)", "json": "json"}

TRIES = 3
MOVE_KEY = ""       # handed to move-to-khajana.py for the move alone, and declared nowhere
READS = {"requests": 0}


class KeepError(Exception):
    """A save or a get that did not happen; the words say why and for whom."""


class NotConfigured(KeepError):
    """A need is not placed on this ground; named."""


class Away(KeepError):
    """khajana, or its database, did not take the call this time; the same call may be sent again."""


class Refused(KeepError):
    """khajana does not know this key, or the key may not do this."""


class Malformed(KeepError):
    """The call holds something khajana cannot keep, or a kind it has not been told of."""


class Clash(KeepError):
    """Not saved: what is there is not what the caller had got. `why` is khajana's list."""

    def __init__(self, why):
        self.why = why or []
        super().__init__("; ".join(
            f"{w.get('kind')} {json.dumps(w.get('which'), ensure_ascii=False)}: {w.get('reason')}"
            for w in self.why[:5]) or "not saved")


# ── the tables, and what khajana is told of them ───────────────────────────────────────────────

@functools.cache
def tables():
    """{table: its entry} as schema.json declares them."""
    return {t: v for t, v in json.loads(SCHEMA.read_text())["tables"].items()
            if not t.startswith("$")}


def table_of(name):
    """`haDevice`, `ha_device` or `device` -> `ha_device`; refused by name where there is none."""
    snake = re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()
    for t in (snake, "ha_" + snake):
        if t in tables():
            return t
    raise Malformed(f"{name} is no table of rakhwala's")


def kind_of(name):
    return table_of(name).removeprefix("ha_")


@functools.cache
def columns(table):
    """The columns a row of the table carries and a writer may write, in order."""
    return tuple(c for c, v in tables()[table_of(table)]["columns"].items()
                 if v.get("class") != "store-assigned")


@functools.cache
def persons(table):
    """The columns that are a person's in every row."""
    return frozenset(c for c, v in tables()[table_of(table)]["columns"].items()
                     if v.get("class") == "curated")


def key_of(table):
    return tuple(tables()[table_of(table)]["key"])


def identity_of(table):
    t = tables()[table_of(table)]
    return tuple(t.get("identity") or t["key"])


@functools.cache
def _types(table):
    """{column: (khajana's type, whether readers get it as text)}"""
    t = tables()[table_of(table)]
    out = {c: (("json", True) if v.get("holds") == "json" else
               (v["holds"] if v.get("holds") else _TYPES[v["type"]], False))
           for c, v in t["columns"].items() if v.get("class") != "store-assigned"}
    out.update({c: ("text", False) for c in _OWN.get(kind_of(table), ())})
    return out


def description(table):
    """What khajana is told of the kind."""
    t = tables()[table_of(table)]
    out = {"identity": list(identity_of(table)),
           "fields": {c: ty for c, (ty, _) in _types(table).items()},
           "write_once": bool(t.get("write_once"))}
    if t.get("clear_by"):
        out.update(clear=True, clear_by=t["clear_by"])
    return out


# ── the call ───────────────────────────────────────────────────────────────────────────────────

def _key(role):
    """The role's key. Each name is spelled here literally: the env emitter sees no other."""
    if role == "api":
        return "KHAJANA_KEY_API", os.environ.get("KHAJANA_KEY_API") or ""   # pragma: allowlist secret
    if role == "logic":
        return "KHAJANA_KEY_LOGIC", os.environ.get("KHAJANA_KEY_LOGIC") or ""   # pragma: allowlist secret
    if role == "jobs":
        return "KHAJANA_KEY_JOBS", os.environ.get("KHAJANA_KEY_JOBS") or ""   # pragma: allowlist secret
    if role == "move":
        return "the move's key", MOVE_KEY
    raise ValueError(f"{role} is no role of rakhwala's")


def missing(role):
    """The names this role needs and this ground does not hold."""
    name, key = _key(role)
    return [n for n, v in (("KHAJANA_URL", os.environ.get("KHAJANA_URL")), (name, key)) if not v]


def ask(method, path, body=None, role="jobs", timeout=30):
    """One call. The world is checked before the first byte leaves (environment.py)."""
    gone = missing(role)
    if gone:
        raise NotConfigured(f"not configured: {', '.join(gone)} — declared in service.json, "
                            f"placed per ground; no defaults")
    import environment
    ok, why = environment.store_world_verdict()
    if not ok:
        raise environment.StoreWorldRefusal(why)
    import request_trace
    url = os.environ["KHAJANA_URL"].rstrip("/")
    if not url.startswith(("http://", "https://")):
        raise NotConfigured(f"KHAJANA_URL is {url!r}, which is no address")
    req = urllib.request.Request(
        f"{url}{path}", method=method,
        data=None if body is None else json.dumps(body, ensure_ascii=False, allow_nan=False).encode(),
        headers={"Content-Type": "application/json", "X-Khajana-Key": _key(role)[1],
                 **request_trace.headers()})
    READS["requests"] += 1
    context = ssl.create_default_context() if url.startswith("https:") else None
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=context) as r:
            return json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        raw = e.read().decode(errors="replace")
        try:
            said = json.loads(raw)
        except ValueError:
            said = {}
        said = said if isinstance(said, dict) else {}
        words = said.get("refused") or "; ".join(
            str(w.get("reason")) for w in said.get("why") or [] if isinstance(w, dict)) or raw[:300]
        words = f"{method} {path} refused {e.code}: {words[:600]}"
        if e.code == 409:
            raise Clash(said.get("why")) from e
        if e.code in (401, 403):
            raise Refused(words) from e
        if e.code in (413, 422):
            raise Malformed(words) from e
        raise Away(words) from e
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise Away(f"{method} {path} did not answer: {e}") from e


def describe(role="jobs", only=None):
    """Tell khajana every kind. Told again it changes nothing. Returns the kinds."""
    done = []
    for t in tables():
        if only is None or t in only:
            ask("PUT", f"/v1/kinds/{kind_of(t)}", description(t), role=role)
            done.append(kind_of(t))
    return done


def undescribed(role="jobs", timeout=15):
    """A sentence for each kind this role reaches that khajana holds otherwise than ours."""
    theirs = ask("GET", "/v1/kinds", role=role, timeout=timeout).get("kinds") or {}
    out = []
    for t in tables():
        k, mine = kind_of(t), description(t)
        if k not in theirs:
            if role in ("jobs", "move"):
                out.append(f"{k}: khajana has not been told of it")
            continue
        for part in ("identity", "write_once"):
            if theirs[k].get(part) != mine[part]:
                out.append(f"{k}: its {part} is {theirs[k].get(part)!r} there and "
                           f"{mine[part]!r} here")
        if theirs[k].get("clear_by") != mine.get("clear_by"):
            out.append(f"{k}: it is cleared by {theirs[k].get('clear_by')!r} there and "
                       f"{mine.get('clear_by')!r} here")
        for f, ty in mine["fields"].items():
            if theirs[k].get("fields", {}).get(f) != ty:
                out.append(f"{k}.{f}: {theirs[k].get('fields', {}).get(f)!r} there, {ty!r} here")
    return out


# ── one value, in khajana's form and in rakhwala's ─────────────────────────────────────────────

def _sent(table, column, v):
    ty, as_text = _types(table)[column]
    if v is None:
        return None
    if ty == "json":
        if as_text and isinstance(v, str):
            try:
                return json.loads(v)
            except ValueError:
                return v                 # prose in a column that may also hold an object
        return v
    if ty in ("text", "long"):
        if isinstance(v, str):
            return v
        return json.dumps(v, ensure_ascii=False)
    if ty == "number(6)":
        # khajana rounds too; here it makes what is sent equal to what is got, so an unchanged
        # row is not told as changed. A difference of two counters carries noise past them.
        return round(float(v), 6)
    if ty == "whole":
        return int(v)
    if ty == "flag":
        return bool(v) if isinstance(v, int) else v
    if ty == "date":
        return str(v)[:10]
    return str(v)


def _got(table, column, v):
    ty, as_text = _types(table)[column]
    if v is None:
        return None
    if ty == "json" and as_text:
        return json.dumps(v, ensure_ascii=False)
    if ty == "time":
        # ONE FORM, which also sorts as text beside what this program minted: UTC with its
        # offset, no spare zeros.
        return v.replace(".000000Z", "Z").replace("Z", "+00:00")
    return v


def thing_of(table, row, whole=False):
    """The row as khajana takes it. An unknown column is refused by name. With `whole`, every
    column not in the row is sent empty."""
    known = _types(table)
    extra = sorted(c for c in row if c not in known and c not in _NOT_SAVED)
    if extra:
        raise Malformed(f"{table_of(table)} has no column {', '.join(extra)}")
    out = {}
    for c in known:
        if c in row:
            try:
                out[c] = _sent(table, c, row[c])
            except (TypeError, ValueError, OverflowError) as e:
                raise Malformed(f"{table_of(table)}.{c}: {e}") from e
    if whole:
        out = {**{c: None for c in known}, **out}
    return out


def row_of(table, thing):
    own = _OWN.get(kind_of(table), ())
    return {c: _got(table, c, thing.get(c)) for c in _types(table) if c not in own}


def _id(table, thing):
    return {f: thing.get(f) for f in identity_of(table)}


def _text(which):
    return json.dumps(which, sort_keys=True, ensure_ascii=False)


# ── get ────────────────────────────────────────────────────────────────────────────────────────

def _get(role, timeout, copy_ok, **q):
    """The newest. Only when khajana says its database is away, and the caller may take a copy's
    answer, is a copy asked, no older than KHAJANA_AGE_OK_SECONDS."""
    try:
        return ask("POST", "/v1/get", q, role=role, timeout=timeout)
    except Away:
        age = (os.environ.get("KHAJANA_AGE_OK_SECONDS") or "").strip()
        if not (copy_ok and age.isdigit()):
            raise
        return ask("POST", "/v1/get", {**q, "age_ok": int(age)}, role=role, timeout=timeout)


def whole(table, role="jobs", where=(), timeout=60, copy_ok=False):
    """Every thing of the kind, or of those `where` names, in one answer: ([{thing, mark}], the
    list's mark, its age in seconds). An answer that says there are more is refused: it carries
    no mark, and half a list saved back would remove the rest."""
    got = _get(role, timeout, copy_ok, kind=kind_of(table), where=[list(w) for w in where])
    if got.get("more"):
        raise KeepError(f"{table_of(table)}: khajana answered {len(got['things'])} and says there "
                        f"are more; a whole list is got in one answer (its KHAJANA_MOST)")
    return got["things"], got.get("mark"), got.get("age_seconds") or 0


def one(table, which, role="jobs", timeout=30):
    """(thing, mark) or (None, None)."""
    got = ask("POST", "/v1/get", {"kind": kind_of(table), "which": which}, role=role,
              timeout=timeout)["things"]
    return (got[0]["thing"], got[0]["mark"]) if got else (None, None)


def page(table, where=(), order=(), limit=1000, skip=0, role="jobs", timeout=30):
    """(rows, whether there are more) — for the kinds that grow without end."""
    q = {"kind": kind_of(table), "where": [list(w) for w in where],
         "order": list(order) or list(identity_of(table)), "limit": limit}
    if skip:
        q["skip"] = skip
    got = ask("POST", "/v1/get", q, role=role, timeout=timeout)
    return [row_of(table, t["thing"]) for t in got["things"]], bool(got.get("more"))


def which_said(table, row):
    """How `said` names a row: its key's values, as JSON."""
    return json.dumps([row.get(c) for c in SAID_OF[kind_of(table)]], ensure_ascii=False)


def _said(role, timeout, copy_ok=False):
    """{(kind, which): (cells, mark)}, and the answer's age."""
    things, _mark, age = whole("said", role=role, timeout=timeout, copy_ok=copy_ok)
    return ({(t["thing"]["kind"], t["thing"]["which"]): (t["thing"]["cells"] or {}, t["mark"])
             for t in things}, age)


def _over(table, row, said):
    """The person's cells over the program's row, and their names."""
    cells: dict = (said.get((kind_of(table), which_said(table, row))) or ({}, None))[0]
    out = dict(row)
    out.update({c: _got(table, c, v) for c, v in cells.items()})
    out["curated_columns"] = sorted(cells)
    return out


def one_list(things):
    """The two houses' rows of each scanned MAC as one row. Where it is and when it
    was last seen are the house's that saw it last; what that row leaves empty of the MAC's own
    facts comes from the other; it was first seen when the first of them saw it."""
    by_mac: dict = {}
    for t in things:
        by_mac.setdefault(t["mac"], []).append(t)
    out = []
    for mac in sorted(by_mac):
        rows = sorted(by_mac[mac], key=lambda t: t.get("last_seen") or "", reverse=True)
        got = dict(rows[0])
        for c in ("name", "vendor", "hostname", "note"):
            got[c] = next((t[c] for t in rows if t.get(c)), got.get(c))
        firsts = [t["first_seen"] for t in rows if t.get("first_seen")]
        got["first_seen"] = min(firsts) if firsts else None
        out.append(got)
    return out


def rows(asked, role="jobs", timeout=60, budget=None, on_table=None, copy_ok=False, ages=None):
    """{name: every live row} for {name: table}, each table got once and whole.

    `budget` bounds the whole read. `ages`, a dict the caller hands, is filled with how old a
    table's answer is where a copy gave it."""
    out: dict = {}
    started, said = time.monotonic(), None
    for name, table in asked.items():
        if budget is not None and time.monotonic() - started > budget:
            raise Away(f"the store did not finish within {budget:.0f}s — {len(out)} of "
                       f"{len(asked)} table(s) read, stopped before {table}")
        at = time.monotonic()
        things, _mark, age = whole(table, role=role, timeout=timeout, copy_ok=copy_ok)
        things = [t["thing"] for t in things]
        if kind_of(table) in SAID_OF:
            if said is None:
                said, said_age = _said(role, timeout, copy_ok)
                age = max(age, said_age)
            if kind_of(table) == "sweep_mac":
                things = one_list(things)
            out[name] = [_over(table, row_of(table, t), said) for t in things]
        else:
            out[name] = [row_of(table, t) for t in things]
        if ages is not None and age:
            ages[name] = age
        if on_table is not None:
            on_table(table, time.monotonic() - at)
    return out


# ── save ───────────────────────────────────────────────────────────────────────────────────────

def save(things, alls=(), role="jobs", timeout=60):
    body = {"things": list(things)}
    if alls:
        body["all"] = list(alls)
    return ask("POST", "/v1/save", body, role=role, timeout=timeout)


def _put(table, thing, mark=None, remove=False):
    out = {"kind": kind_of(table), "thing": _id(table, thing) if remove else thing}
    if mark:
        out["mark"] = mark
    if remove:
        out["remove"] = True
    return out


def deciding(act):
    """Do `act`, which gets what is there, decides and saves. When somebody else saved in between
    it is done again from the newest, a few times."""
    for n in range(TRIES):
        try:
            return act()
        except Clash:
            if n == TRIES - 1:
                raise


def _whole_key(table, row):
    empty = [c for c in key_of(table) if row.get(c) in (None, "")]
    if empty:
        raise Malformed(f"a row of {table_of(table)} is identified by {', '.join(key_of(table))}, "
                        f"and this one has no {', '.join(empty)}")


def upsert(table, row, role="jobs", timeout=30):
    """The program's row by its key, whole: a column of the program's that the row leaves out
    becomes empty. The person's columns of a row that is there are left as they are."""
    _whole_key(table, row)

    def act():
        new = thing_of(table, row, whole=True)
        there, mark = one(table, _id(table, new), role=role, timeout=timeout)
        if there is not None:
            left = persons(table) - set(identity_of(table))
            new = {c: v for c, v in new.items() if c not in left}
        got = save([_put(table, new, mark)], role=role, timeout=timeout)
        return {"table": table_of(table), "id": _name(table, row), "outcome":
                "inserted" if there is None else ("updated" if got["added"] else "unchanged"),
                "changed": sorted(c for c in new if (there or {}).get(c) != new[c])}
    return deciding(act)


def _name(table, row):
    return "/".join(str(row.get(c)) for c in key_of(table))


def said_by_person(table, key, cells, role="jobs", timeout=30):
    """A person's cells on one live row. In a table with `said` they are laid over the row and
    stay there whatever a program saves; in another they are its person's columns."""
    _whole_key(table, key)
    k = kind_of(table)
    allowed = set(columns(table)) - set(key_of(table)) if k in SAID_OF else set(persons(table))
    other = sorted(c for c in cells if c not in allowed)
    if other:
        raise Malformed(f"{', '.join(other)}: not a person's to write in {table_of(table)}")
    sent = {c: _sent(table, c, v) for c, v in cells.items()}

    def act():
        if k in SAID_OF:
            if not _live(table, key, role, timeout):
                raise KeepError(f"{table_of(table)} {_name(table, key)} is not a live row")
            which = {"kind": k, "which": which_said(table, key)}
            there, mark = one("said", which, role=role, timeout=timeout)
            before = (there or {}).get("cells") or {}
            thing = _put("said", {**which, "cells": {**before, **sent}}, mark)
        else:
            new = {**thing_of(table, {c: key[c] for c in key_of(table)}), **sent}
            before, mark = one(table, _id(table, new), role=role, timeout=timeout)
            if before is None:
                raise KeepError(f"{table_of(table)} {_name(table, key)} is not a live row")
            thing = _put(table, new, mark)
        save([thing], role=role, timeout=timeout)
        return {"table": table_of(table), "id": _name(table, key), "changed": sorted(cells)}
    return deciding(act)


def _live(table, key, role, timeout):
    """[(thing, mark)] of the row `key` names; a scanned MAC has one for each house."""
    where = [[c, "=", _sent(table, c, key[c])] for c in key_of(table)]
    got = ask("POST", "/v1/get", {"kind": kind_of(table), "where": where}, role=role,
              timeout=timeout)["things"]
    return [(t["thing"], t["mark"]) for t in got]


def insert(table, row, role="jobs", timeout=30):
    """A row a person puts in: every cell it carries is the person's word."""
    _whole_key(table, row)
    k = kind_of(table)
    if k not in SAID_OF:
        raise Malformed(f"{table_of(table)} takes no row put in by a person")

    def act():
        if _live(table, row, role, timeout):
            raise KeepError(f"{table_of(table)} {_name(table, row)} is there already")
        key = {c: row[c] for c in key_of(table)}
        if k == "sweep_mac":
            key["house"] = ""
        which = {"kind": k, "which": which_said(table, row)}
        _old, mark = one("said", which, role=role, timeout=timeout)
        cells = {c: _sent(table, c, v) for c, v in row.items() if c not in key_of(table)}
        thing_of(table, row)                       # an unknown column is refused by name
        # ALL OF IT, so a row that was removed does not come back with its old cells.
        save([_put(table, thing_of(table, key, whole=True)),
              _put("said", {**which, "cells": cells}, mark)], role=role, timeout=timeout)
        return {"table": table_of(table), "id": _name(table, row), "changed": sorted(row)}
    return deciding(act)


def retire(table, key, role="jobs", timeout=30):
    """Remove the row its whole key names, in every house, and what was said of it."""
    _whole_key(table, key)

    def act():
        # A KEY MAY BE LONG PROSE (a fact), so the row is found by what identifies it.
        if kind_of(table) == "sweep_mac":
            there = _live(table, key, role, timeout)
        else:
            found = one(table, _id(table, thing_of(table, key)), role=role, timeout=timeout)
            there = [found] if found[0] is not None else []
        if not there:
            return {"table": table_of(table), "outcome": "absent"}
        things = [_put(table, t, m, remove=True) for t, m in there]
        if kind_of(table) in SAID_OF:
            which = {"kind": kind_of(table), "which": which_said(table, key)}
            said, mark = one("said", which, role=role, timeout=timeout)
            if said is not None:
                things.append(_put("said", which, mark, remove=True))
        save(things, role=role, timeout=timeout)
        return {"table": table_of(table), "outcome": "retired"}
    return deciding(act)


# ── the register, whole ────────────────────────────────────────────────────────────────────────

def lists(names, role="jobs", timeout=60):
    """{table: (things, the list's mark)}, got BEFORE a register is composed: a row saved after
    this makes the save of the whole be refused, and nothing it does not know of is removed."""
    return {table_of(n): whole(n, role=role, timeout=timeout)[:2] for n in names}


def publish(sets, held, role="jobs", timeout=120, stays=lambda table, thing: False):
    """`{table: rows}`, each table's rows being all there are, in one save. Returns {table:
    {written, retired}}. A Clash is the caller's: the register is composed again, not re-sent.

    A held row of which `stays(table, thing)` is true is sent back as it is stored: no new row of
    it came, and it is not removed."""
    said, _age = _said(role, timeout)
    things, alls, out = [], [], {}
    for table, new_rows in sets.items():
        table = table_of(table)
        had, mark = held[table]
        there = {_text(_id(table, t["thing"])) for t in had}
        named = set()
        for r in new_rows:
            _whole_key(table, r)
            new = thing_of(table, r, whole=True)
            who = _text(_id(table, new))
            named.add(who)
            left: set = set()
            if kind_of(table) in SAID_OF:
                left = set((said.get((kind_of(table), which_said(table, r))) or ({},))[0])
            elif who in there:
                left = set(persons(table))
            left = left - set(identity_of(table))
            things.append(_put(table, {c: v for c, v in new.items() if c not in left}))
        for t in had:
            who = _text(_id(table, t["thing"]))
            if who not in named and stays(table, t["thing"]):
                named.add(who)
                things.append(_put(table, {c: t["thing"].get(c) for c in _types(table)}))
        alls.append({"kind": kind_of(table), "mark": mark})
        out[table] = {"written": len(new_rows), "retired": len(there - named)}
    save(things, alls, role=role, timeout=timeout)
    return out


# ── the scans ──────────────────────────────────────────────────────────────────────────────────

def scanned(role="jobs", timeout=60):
    """The one list of scanned MACs as the programs have it, without a person's words: what a
    scan starts a new row from, so a name or a first sighting is carried into the other house."""
    things, _mark, _age = whole("sweep_mac", role=role, timeout=timeout)
    return [row_of("sweep_mac", t) for t in one_list([t["thing"] for t in things])]


def save_scan(house, macs, leases=None, role="jobs", timeout=60):
    """One house's scan: the MACs it saw, and its leases as all there are. No other house's row is
    read for it or changed by it. Returns {table: {written, retired}}."""
    if not house:
        raise Malformed("a scan is one house's, and no house is named")

    def act():
        had, _m, _a = whole("sweep_mac", role=role, where=[["house", "=", house]], timeout=timeout)
        marks = {t["thing"]["mac"]: t["mark"] for t in had}
        things = [_put("sweep_mac", {**thing_of("sweep_mac", r, whole=True), "house": house},
                       marks.get(r["mac"])) for r in macs]
        alls, out = [], {"ha_sweep_mac": {"written": len(things), "retired": 0}}
        if leases is not None:
            theirs, mark, _a = whole("sweep_lease", role=role, where=[["site", "=", house]],
                                     timeout=timeout)
            new = [thing_of("sweep_lease", {**r, "site": house}, whole=True) for r in leases]
            named = {_text(_id("sweep_lease", t)) for t in new}
            gone = [t for t in theirs if _text(_id("sweep_lease", t["thing"])) not in named]
            things += [_put("sweep_lease", t) for t in new]
            alls = [{"kind": "sweep_lease", "where": {"site": house}, "mark": mark}]
            out["ha_sweep_lease"] = {"written": len(new), "retired": len(gone)}
        if things or alls:
            save(things, alls, role=role, timeout=timeout)
        return out
    return deciding(act)


# ── write-once rows ────────────────────────────────────────────────────────────────────────────

def once(table, new_rows, role, timeout=15):
    """Save write-once rows. Returns [(row, why)]: the rows that can never be kept, after the
    others have been. Anything that may pass is raised, and the same rows are sent again.

    A ROW IS GIVEN UP ONLY WHEN IT IS THE ROW'S OWN FAULT. The same answer comes from a store
    that has not been told of the kind, and there the row waits: treating that as the row's fault
    would lose a whole outage's readings."""
    new_rows = list(new_rows)
    if not new_rows:
        return []
    try:
        save([_put(table, thing_of(table, r)) for r in new_rows], role=role, timeout=timeout)
        return []
    except Clash as e:
        bad = {_text(w.get("which")): w.get("reason") for w in e.why if w.get("which")}
        lost: list = []
        rest: list = []
        for r in new_rows:
            t = thing_of(table, r)
            why = next((reason for which, reason in bad.items()
                        if _same_id(table, t, json.loads(which))), None)
            (rest if why is None else lost).append(r if why is None else (r, why))
        if not lost:
            raise Away(f"{table_of(table)} refused, naming none of the rows sent: {e}") from e
        return lost + once(table, rest, role, timeout)
    except Malformed as e:
        try:
            told = [w for w in undescribed(role, timeout) if re.split(r"[.:]", w)[0] == kind_of(table)]
            known = kind_of(table) in (ask("GET", "/v1/kinds", role=role, timeout=timeout)
                                       .get("kinds") or {})
        except KeepError as again:
            raise Away(str(again)) from e
        if told or not known:
            raise Away(f"khajana has not been told of {kind_of(table)} as it is here: "
                       f"{'; '.join(told) or 'not at all'}") from e
        if len(new_rows) == 1:
            return [(new_rows[0], str(e))]
        half = len(new_rows) // 2
        return once(table, new_rows[:half], role, timeout) + once(table, new_rows[half:], role, timeout)


def _same_id(table, thing, which):
    import datetime
    for f, theirs in which.items():
        mine = thing.get(f)
        if _types(table)[f][0] == "time":
            try:
                if datetime.datetime.fromisoformat(str(mine)) != datetime.datetime.fromisoformat(str(theirs)):
                    return False
            except (ValueError, TypeError):
                return False
        elif mine != theirs:
            return False
    return True


def clashed(role, timeout=15):
    """What khajana took while its database was away and could not keep afterwards."""
    return ask("GET", "/v1/clashed", role=role, timeout=timeout).get("clashed") or []
