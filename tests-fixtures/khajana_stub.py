"""khajana for the suite: its save and get in memory, behind a real socket.

It answers as khajana 0.2.0 does for what rakhwala asks of it; tests-khajana.py runs one list of
questions against this and against khajana itself, so the two cannot drift apart unseen.

    k = Khajana().env()           a server, the environment naming it, every kind described
    k.rows("ha_device")           what is there now
    k.put("ha_device", {...})     a thing put there by nobody's code
    k.away = True                 its database is away: a write-once save is held, a get wants a copy
    k.down = True                 nothing answers but 503
"""
import copy
import datetime
import hashlib
import http.server
import json
import os
import pathlib
import sys
import threading

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "api"))

import keep   # noqa: E402

KEYS = {"api": "suite-api", "logic": "suite-logic", "jobs": "suite-jobs",
        "move": "suite-move"}   # pragma: allowlist secret
_ESTATE = ["estate_thing", "estate_network", "estate_endpoint", "estate_artefact",
           "estate_service", "estate_credential", "estate_entry", "item_type"]
_REGISTER = ["device", "device_route", "device_type", "driver", "knowledge", "reach", "said"]
_SCANS = ["sweep_mac", "sweep_lease", "sweep_identity"]
ALL = [t.removeprefix("ha_") for t in keep.tables()]
# WHO MAY DO WHAT: the list infra writes on a ground, as the design's section 7 says it.
PROGRAMS = {
    "api": {"save": ["command_ledger", "history"], "get": _REGISTER + _ESTATE + _SCANS,
            "describe": []},
    "logic": {"save": ["decision_ledger"], "get": ["decision_ledger", "command_ledger"],
              "describe": []},
    "jobs": {"save": [k for k in ALL if k not in ("command_ledger", "history", "decision_ledger",
                                                  "solar_enlighten")],
             "get": [k for k in ALL if k not in ("command_ledger", "decision_ledger")],
             "describe": ALL},
    # for the time of the move alone (move-to-khajana.py)
    "move": {"save": ALL, "get": ALL, "describe": ALL},
}


class _No(Exception):
    def __init__(self, status, body):
        self.status, self.body = status, body


def _wrong(words, **more):
    return _No(422, {**more, "why": [{"reason": words}]})


def _dumps(v):
    return json.dumps(v, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _plain(v):
    if isinstance(v, float) and v.is_integer():
        return int(v)
    if isinstance(v, dict):
        return {k: _plain(x) for k, x in v.items()}
    return [_plain(x) for x in v] if isinstance(v, list) else v


def _form(kind, field, ty, v, asked=False):
    if v is None:
        return None
    if ty in ("text", "long"):
        if isinstance(v, int) and not isinstance(v, bool):
            v = str(v)
        if not isinstance(v, str):
            raise _wrong(f"{kind}.{field} is not text")
    if ty == "flag" and not isinstance(v, bool):
        raise _wrong(f"{kind}.{field} is not true or false")
    if ty == "whole" or ty.startswith("number"):
        try:
            if isinstance(v, bool):
                raise ValueError
            v = _plain(float(v)) if not isinstance(v, int) else v
            if ty.startswith("number(") and not asked:
                v = _plain(round(v, int(ty[7:-1])))
        except (TypeError, ValueError):
            raise _wrong(f"{kind}.{field} is not a number") from None
    if ty == "date":
        try:
            return datetime.date.fromisoformat(v).isoformat()
        except (TypeError, ValueError):
            raise _wrong(f"{kind}.{field} is not a date") from None
    if ty == "time":
        try:
            t = datetime.datetime.fromisoformat(v)
        except (TypeError, ValueError):
            raise _wrong(f"{kind}.{field} is not a time") from None
        if t.tzinfo is None:
            raise _wrong(f"{kind}.{field} is a time without its zone")
        return t.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    return _plain(v)


class _Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _do(self):
        rig = self.server.rig
        n = int(self.headers.get("content-length") or 0)
        body = json.loads(self.rfile.read(n).decode()) if n else None
        status, said = rig.answer(self.command, self.path, body, self.headers.get("X-Khajana-Key"))
        raw = json.dumps(said, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    do_GET = do_POST = do_PUT = _do


class Khajana:
    def __init__(self, described=True, most=10_000):
        self.kinds, self.things, self.held, self.lost = {}, {}, [], []
        self.requests, self.most = [], most
        self.away = self.down = self.writes_down = False
        self.no_filter = False                   # answers whatever it holds, as asked by nobody
        self.copy_age = None                     # how old its copy is, while the database is away
        self.before_save = None                  # a test's hook: somebody else saves in between
        self.refuse_kind = None                  # saves of this kind answer 503 and are not held
        self.lock = threading.RLock()
        if described:
            for t in keep.tables():
                self.kinds[t.removeprefix("ha_")] = keep.description(t)
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.srv.daemon_threads, self.srv.rig = True, self
        self.port = self.srv.server_port
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    # ── what a test says ──
    def env(self, world="development"):
        os.environ.update(KHAJANA_URL=f"http://127.0.0.1:{self.port}", KHAJANA_ENVIRONMENT=world,
                          RAKHWALA_ENVIRONMENT=world, KHAJANA_KEY_API=KEYS["api"],
                          KHAJANA_KEY_LOGIC=KEYS["logic"], KHAJANA_KEY_JOBS=KEYS["jobs"])
        return self

    def stop(self):
        self.srv.shutdown()
        self.srv.server_close()

    def rows(self, table):
        """What is there, as keep.py's rows — without a person's words laid over them."""
        k = keep.kind_of(table)
        return [{**keep.row_of(table, t["thing"]),
                 **({"house": t["thing"]["house"]} if k == "sweep_mac" else {})}
                for t in self._now(k)]

    def put(self, table, *rows):
        """Things put there as they are, by the program `somebody`."""
        for r in rows:
            own = {"house": r["house"]} if keep.kind_of(table) == "sweep_mac" else {}
            thing = {**keep.thing_of(table, {c: v for c, v in r.items() if c not in own}), **own}
            self._keep({"things": [{"kind": keep.kind_of(table), "thing": thing, "any": True}]})
        return self

    def said(self, table, key, **cells):
        """A person's words, put there."""
        self._keep({"things": [{"kind": "said", "any": True, "thing": {
            "kind": keep.kind_of(table), "which": keep.which_said(table, key), "cells": cells}}]})
        return self

    def asked(self, path):
        return [r for r in self.requests if r["path"].startswith(path)]

    # ── the answers ──
    def answer(self, method, path, body, key):
        role = next((r for r, k in KEYS.items() if k == key), None)
        self.requests.append({"method": method, "path": path, "role": role, "body": body})
        try:
            if self.down:
                raise _No(503, {"saved": False, "why": [{"reason": "the database is away"}], "again": True})
            if path == "/v1/health":
                why = ["the database is not reached"] if self.away else []
                return (503 if why else 200), {"well": not why, "why": why, "version": "stub",
                                               "database": "away" if self.away else "reached",
                                               "copy": None, "held": len(self.held)}
            if role is None:
                raise _No(401, {"refused": "no program has this key"})
            p = PROGRAMS[role]
            if path == "/v1/kinds":
                may = set(p["save"]) | set(p["get"]) | set(p["describe"])
                return 200, {"kinds": {k: v for k, v in self.kinds.items() if k in may}}
            if path.startswith("/v1/kinds/"):
                k = path.rsplit("/", 1)[1]
                if k not in p["describe"]:
                    raise _No(403, {"refused": f"{role} does not describe {k}"})
                self.kinds[k] = body
                return 200, {"kind": k, **body}
            if path == "/v1/clashed":
                return 200, {"clashed": self.lost}
            if path == "/v1/save":
                return 200, self._save(role, p, body)
            if path == "/v1/get":
                return 200, self._get(role, p, body)
            raise _No(404, {"refused": "no such address"})
        except _No as e:
            return e.status, copy.deepcopy(e.body)

    def _now(self, kind):
        out = [t for t in self.things.get(kind, {}).values() if not t["removed"]]
        return sorted(out, key=lambda t: _dumps(self._id(kind, t["thing"])))

    def _id(self, kind, thing):
        return {f: thing.get(f) for f in self.kinds[kind]["identity"]}

    def _list_mark(self, things, kind):
        lines = sorted(f"{_dumps(self._id(kind, t['thing']))}:{t['seq']}" for t in things)
        return "all-" + hashlib.sha256("\n".join(lines).encode()).hexdigest()[:40]

    def _save(self, role, p, body):
        if self.before_save is not None:
            hook, self.before_save = self.before_save, None
            hook(body)
        kinds = [t["kind"] for t in body.get("things", []) + body.get("all", [])]
        for k in kinds:
            if k not in p["save"]:
                raise _No(403, {"refused": f"{role} does not save {k}"})
            if k not in self.kinds:
                raise _wrong(f"no kind {k!r} is described", saved=False)
        if self.writes_down or self.refuse_kind in kinds:
            raise _No(503, {"saved": False, "why": [{"reason": "the database is away"}], "again": True})
        if self.away:
            if not body.get("all") and all(self.kinds[k]["write_once"] for k in kinds):
                self._read(body)
                self.held.append(body)
                return {"saved": True, "held": True, "added": len(kinds), "things": []}
            raise _No(503, {"saved": False, "why": [{"reason": "the database is away"}], "again": True})
        self.deliver()
        return self._keep(body)

    def deliver(self):
        """What was held while the database was away, in order; what clashes is told apart."""
        with self.lock:
            while self.held:
                body = self.held.pop(0)
                try:
                    self._keep(body)
                except _No as e:
                    self.lost.append({"why": e.body["why"]})

    def _read(self, body):
        out, seen = [], {}
        for t in body.get("things", []):
            k, d = t["kind"], self.kinds[t["kind"]]
            for f in t["thing"]:
                if f not in d["fields"]:
                    raise _wrong(f"{k} has no field {f!r}", saved=False)
            thing = {f: _form(k, f, d["fields"][f], v) for f, v in t["thing"].items()}
            for f in d["identity"]:
                if thing.get(f) is None:
                    raise _wrong(f"{k} is identified by {', '.join(d['identity'])}, and {f} is "
                                 f"missing or empty", saved=False)
                if d["fields"][f] == "text" and len(thing[f].encode()) > 500:
                    raise _wrong(f"{k}.{f} is too long to identify a thing", saved=False)
            who = _dumps(self._id(k, thing))
            said = _dumps([thing, t.get("mark"), t.get("remove", False)])
            if (k, who) not in seen:
                seen[(k, who)] = said
                out.append((k, who, thing, t))
            elif seen[(k, who)] != said:
                raise _wrong(f"the same {k} is twice in one save, with other content", saved=False)
        return out

    def _keep(self, body):
        with self.lock:
            why, items, add, covered = [], self._read(body), [], set()

            def no(k, thing, reason, have=None):
                why.append({"kind": k, "which": thing and self._id(k, thing), "reason": reason,
                            "now": have and self._whole(k, have["thing"]),
                            "mark": have and str(have["seq"])})
            for a in body.get("all", []):
                k = a["kind"]
                there = [t for t in self._now(k)
                         if all(t["thing"].get(f) == v for f, v in a.get("where", {}).items())]
                named = {who: thing for kk, who, thing, _t in items if kk == k}
                if not named and there and not a.get("empty_is_meant"):
                    no(k, None, f"the list is empty and would remove {len(there)}; say empty_is_meant")
                    continue
                if a.get("mark") != self._list_mark(there, k):
                    no(k, None, "the list changed since it was got" if a.get("mark") else
                       "the list is not empty, and the save has no mark of it")
                    continue
                for t in there:
                    who = _dumps(self._id(k, t["thing"]))
                    covered.add((k, who))
                    if who not in named:
                        add.append((k, who, None, t))
            for k, who, thing, t in items:
                have = self.things.get(k, {}).get(who)
                there = have if have and not have["removed"] else None
                mark = str(there["seq"]) if there and ((k, who) in covered or t.get("any")) else t.get("mark")
                if t.get("remove"):
                    if there and mark != str(there["seq"]):
                        no(k, thing, "somebody else changed it since it was got" if mark else
                           "it is there, and the removal has no mark", there)
                    elif there:
                        add.append((k, who, None, there))
                    continue
                change = {f: v for f, v in thing.items()
                          if _dumps(((have or {}).get("thing") or {}).get(f)) != _dumps(v)}
                if there and not change:
                    continue
                if there and self.kinds[k]["write_once"]:
                    no(k, thing, f"{k} is write-once, and this one is kept with other content", there)
                elif there and mark != str(there["seq"]):
                    no(k, thing, "somebody else changed it since it was got" if mark else
                       "it is there already, and the save has no mark", there)
                elif not there and mark:
                    no(k, thing, "it was removed since it was got" if have else "nothing is there")
                else:
                    add.append((k, who, thing, have))
            if why:
                raise _No(409, {"saved": False, "why": why})
            for k, who, thing, have in add:
                self.things.setdefault(k, {})[who] = {
                    "thing": {**((have or {}).get("thing") or {}), **(thing or {})},
                    "seq": ((have or {}).get("seq") or 0) + 1, "removed": thing is None}
            return {"saved": True, "added": len(add), "things": []}

    def _whole(self, k, thing):
        return {f: thing.get(f) for f in self.kinds[k]["fields"]}

    def _get(self, role, p, q):
        k = q["kind"]
        if k not in p["get"]:
            raise _No(403, {"refused": f"{role} does not get {k}"})
        if k not in self.kinds:
            raise _wrong(f"no kind {k!r} is described")
        age = 0
        if self.away:
            age = self.copy_age
            if q.get("age_ok") is None or age is None or age > q["age_ok"]:
                raise _No(503, {"why": [{"reason": "the database is away"}], "again": True})
        else:
            self.deliver()
        fields = self.kinds[k]["fields"]
        where = [[f, "=", v] for f, v in (q.get("which") or {}).items()] + q.get("where", [])
        found, order = self._now(k), q.get("order", [])
        if self.no_filter:
            where, order = [], []
        for f, op, v in where:
            if f not in fields:
                raise _wrong(f"{k} has no field {f!r}")
            v = _form(k, f, fields[f], v, asked=True)
            found = [t for t in found if self._is(t["thing"].get(f), op, v)]
        for o in reversed(order):
            f, down = o.lstrip("-"), o.startswith("-")
            if fields.get(f, "json") == "json":
                raise _wrong(f"cannot order by {o!r}")
            full = sorted((t for t in found if t["thing"].get(f) is not None),
                          key=lambda t, f=f: t["thing"][f], reverse=down)
            found = full + [t for t in found if t["thing"].get(f) is None]
        skip, limit = q.get("skip") or 0, min(q.get("limit") or self.most, self.most)
        more, found = len(found) > skip + limit, found[skip:skip + limit]
        out = {"things": [{"thing": self._whole(k, t["thing"]), "mark": str(t["seq"])} for t in found],
               "more": more, "age_seconds": age}
        if not (q.get("which") or more or skip or self.kinds[k]["write_once"]) \
                and all(op == "=" for _f, op, _v in where):
            out["mark"] = self._list_mark(found, k)
        return copy.deepcopy(out)

    @staticmethod
    def _is(have, op, v):
        if op == "=":
            return _dumps(have) == _dumps(v)
        if op == "!=":
            return _dumps(have) != _dumps(v)
        if have is None:
            return False
        return {"<": have < v, "<=": have <= v, ">": have > v, ">=": have >= v}[op]
