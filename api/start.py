"""What a process checks before it starts — its role's needs, read from what it was handed.

THE ROLE IS THE ENTRY THE ARGV DERIVES (entry.py), never a value read from the environment. Three
refusals, each by name, each before the process does anything:

  1. THE `required_by` READER. The handed required-set (RAKHWALA_REQUIRED_SET, generated
     from this manifest and placement) says which needs are `required` on this ground; which
     roles a need names is this code's own manifest's `required_by`, never the set's copy of it.
     A need that is required on this ground, whose manifest need names this role, and is unset
     refuses the start by its name. A need whose `reach` this instance does not own is not required,
     whatever the set says — the render withholds a reach's credentials where it is not owned.

  2. THE NO-REACH DECLARATION. A process whose entry owns no reach and whose declared needs name a
     vendor credential refuses to start, naming it. An entry exempted by name is let through.

  3. THE OWNER'S OWNED SET (`api` alone). It is handed RAKHWALA_OWNS_REACHES and the reach
     directory or refuses by the need's name, and never infers one. A reach in the owned set
     with no credential rendered for it, or a credential rendered for a reach not in the set,
     refuses naming the reach. And the world is one need: an instance handed no
     RAKHWALA_ENVIRONMENT refuses naming it.

A CHECK IS NOT REFUSED HERE. A check_command's whole job is to report what is missing by name,
row by row — it reads `problems()` and prints them instead of dying on the first.
"""

import collections.abc
import json
import os
import pathlib
import typing
from collections.abc import Mapping

import entry
import ownership

from settings_folder import FOLDER

MANIFEST = FOLDER / "service.json"

# Exemptions from the no-reach declaration, by name. None remain: credstore
# reads the health body and holds no vendor credential.
EXEMPT_FROM_7_2: dict = {}


def _manifest() -> dict[str, typing.Any]:
    return json.loads(MANIFEST.read_text())


def _needs(manifest: dict[str, typing.Any] | None = None) -> list[dict[str, typing.Any]]:
    m = manifest if manifest is not None else _manifest()
    return [r for r in m.get("requires", []) if r.get("key")]


def _set(environ: collections.abc.MutableMapping[str, str] | dict[str, typing.Any]) -> str | None:
    v = environ.get("RAKHWALA_REQUIRED_SET")
    return v if v else None


def _owned(environ: collections.abc.MutableMapping[str, str] | dict[str, str] | collections.abc.Mapping[str, str]) -> frozenset[str]:
    """The owned set as this process was handed it, or an empty set when none was handed — a
    need whose reach this instance does not own is not required."""
    raw = environ.get("RAKHWALA_OWNS_REACHES")
    if not raw:
        return frozenset()
    try:
        got = json.loads(raw)
    except ValueError:   # no readable list owns nothing
        return frozenset()
    return frozenset(x for x in got if isinstance(x, str)) if isinstance(got, list) else frozenset()


def _owners_own(env: Mapping[str, str], needs: list[dict]) -> list[str]:
    """What the owner itself cannot start without: its world, its reaches and their directory, and numbers that read."""
    out = []
    if not (env.get("RAKHWALA_ENVIRONMENT") or "").strip():
        out.append("RAKHWALA_ENVIRONMENT is not set — the world is one need, and an instance "
                   "that does not know its world does not start")
    for need in (ownership.OWNS_NEED, ownership.DIRECTORY_NEED):
        if not (env.get(need) or "").strip():
            out.append(f"{need} is not set — a declared need of the owner, rendered from "
                       f"placement; it is never inferred")
    import history
    import person
    import reads
    for read, need in ((history.queue_cycles, "HISTORY_QUEUE_CYCLES"),
                       (person.keys_seconds, "RAKHWALA_SIGN_IN_KEYS_SECONDS"),
                       (reads.setting, "RAKHWALA_READS")):
        try:
            read(env.get(need))
        except ValueError as e:
            out.append(str(e))
    raw = env.get(ownership.OWNS_NEED)
    owned = None
    if raw:
        try:
            owned = ownership._read_list(raw)
        except ValueError as e:
            out.append(f"{ownership.OWNS_NEED} is not usable: {e}")
    raw_dir = env.get(ownership.DIRECTORY_NEED)
    if raw_dir:
        try:
            ownership._read_directory(raw_dir)
        except ValueError as e:
            out.append(f"{ownership.DIRECTORY_NEED} is not usable: {e}")
    if owned is not None:
        out += owned_against_rendered(owned, env, needs)
    return out


def _unset_here(role: str, env: Mapping[str, str], by_key: dict[str, dict], required_set: dict) -> list[str]:
    """Each need the handed set marks required on this server, that this role reads and that is not set."""
    out = []
    owned = _owned(env)
    for need in required_set.get("requires", []):
        key = need.get("key")
        if not key or need.get("condition") or not need.get("required"):
            continue
        # WHO NEEDS IT IS THE MANIFEST'S, shipped with this code; the set is asked only whether
        # the need is required ON THIS GROUND. The set's own `required_by` is a copy of the
        # manifest's made when the set was generated, and a copy outlives the code it was made
        # from: a set that still names a role the manifest has dropped would refuse its start.
        if role not in ((by_key.get(key) or {}).get("required_by") or []):
            continue
        reach = (by_key.get(key) or {}).get("reach")
        if reach and reach not in owned:
            continue
        if not (env.get(key) or "").strip():
            out.append(f"{key} is required on this ground, names {role!r} in required_by, "
                       f"and is not set")
    return out


def problems(role: str | None, environ: dict[str, str] | None = None, manifest: dict[str, typing.Any] | None = None,
             required_set: dict[str, list[dict[str, typing.Any]]] | None = None) -> list[str]:
    """Every refusal this role would start with, as sentences. Empty means it may start.

    `required_set` is the parsed artefact; None reads it from RAKHWALA_REQUIRED_SET."""
    env = os.environ if environ is None else environ
    if role is None:
        return []
    needs = _needs(manifest)
    by_key = {r["key"]: r for r in needs}
    out = []

    # 3 — the owner's own needs, read first: the owned set decides what (1) requires.
    if role == entry.API:
        out += _owners_own(env, needs)

    # 2 — a role that owns no reach declares no vendor credential.
    if role != entry.API and role not in EXEMPT_FROM_7_2:
        for r in needs:
            if r.get("reach") and role in (r.get("required_by") or []):
                out.append(f"{r['key']} is a credential of {r['reach']} and entry {role!r} owns "
                           f"no reach — only the owner holds a credential")

    # 1 — the required_by reader. It refuses a need the handed set marks required on this
    # ground; with no set handed there is nothing it marks, so nothing is refused here — the
    # ground that hands none (a house-sweep ground does not) is told so on stderr by enforce().
    if required_set is None:
        path = _set(env)
        if not path:
            return out
        try:
            required_set = json.loads(pathlib.Path(path).read_text())
        except (OSError, ValueError) as e:
            out.append(f"RAKHWALA_REQUIRED_SET cannot be read: {type(e).__name__}: {e}")
            return out
    out += _unset_here(role, env, by_key, required_set)
    return out


def required_here(key: str, environ: dict[str, str] | None = None) -> bool:
    """Whether the handed required-set marks `key` required on this ground — False where it
    marks it not required, where it does not name it, and where none was handed or it cannot
    be read."""
    env = os.environ if environ is None else environ
    path = _set(env)
    if not path:
        return False
    try:
        got = json.loads(pathlib.Path(path).read_text())
    except (OSError, ValueError):   # no manifest names it as required
        return False
    return any(e.get("key") == key and e.get("required") and not e.get("condition")
               for e in got.get("requires", []))


def owned_against_rendered(owned: frozenset[str],
                           environ: collections.abc.MutableMapping[str, str] | dict[str, str] | collections.abc.Mapping[str, str], needs: list[dict[str, typing.Any]] | None = None) -> list[str]:
    """The owner's grade of its owned set against the credentials rendered: a reach in
    the set with none of its credentials rendered, or a credential rendered for a reach not in
    the set, is red — named by the reach."""
    needs = needs if needs is not None else _needs()
    by_reach: dict = {}
    for r in needs:
        if r.get("reach"):
            by_reach.setdefault(r["reach"], []).append(r["key"])
    out = []
    for reach in sorted(owned):
        keys = by_reach.get(reach)
        if keys and not any((environ.get(k) or "").strip() for k in keys):
            out.append(f"reach {reach} is in the owned set and none of its credentials is "
                       f"rendered ({', '.join(keys)})")
    for reach in sorted(by_reach):
        if reach in owned:
            continue
        rendered = [k for k in by_reach[reach] if (environ.get(k) or "").strip()]
        if rendered:
            out.append(f"reach {reach} is not in the owned set and its credential is rendered "
                       f"here ({', '.join(rendered)}) — the render hands a reach's credentials "
                       f"only where placement says it is owned")
    return out


class RefusedToStart(SystemExit):
    pass


def enforce(role: typing.Any = None, environ: dict[str, str] | None = None) -> None:
    """Refuse to start, by name, on any problem — or return quietly."""
    import sys
    role = entry.current() if role is None else role
    env = os.environ if environ is None else environ
    if role is not None and not _set(env):
        print(f"rakhwala: entry {role!r} was handed no RAKHWALA_REQUIRED_SET, so no need of its "
              f"role is marked required on this ground and none is refused at start",
              file=sys.stderr)
    got = problems(role, environ)
    if got:
        lines = "\n".join("  " + p for p in got)
        raise RefusedToStart(f"rakhwala: entry {role!r} refuses to start:\n{lines}")
