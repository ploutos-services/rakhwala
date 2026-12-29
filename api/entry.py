"""Which manifest entry this process IS — derived from its own argv, never handed.

WHY A PROCESS MUST KNOW ITS ENTRY. Where the units on a ground read one env file as one uid,
every unit is handed the same needs: the owned set, the
owner's store token, the vendor credentials. What a process may do with them cannot be read off
what it was handed. It is read off what it is — the manifest entry its own command line derives —
and two readers ask that one fact: the write selector (ownership.py) and the start-up reader of
`required_by` (start.py). Nothing reads an entry from the environment; a value a ground places
could name any role at all.

THE DERIVATION, in the order the record gives it:

    1. the argv after the interpreter, matched EXACTLY against every entry's `check_command`
       (`api --check` derives `api`, `presence --check` derives `presence`);
    2. then against every entry's `command`: an entry matches when its subcommand is equal and
       every flag its command declares is present;
    3. where no entry's flags are all present, the ONE entry whose subcommand is equal — so a
       person's runs (`command-check --house`, `shades` without `--no-jog`, `presence --once
       --force`) derive the entry they are a run of;
    4. a subcommand two entries share with neither's flags present derives no entry.

`api` is `rakhwala.py api`: the process runs its server in-process, so it derives
from its own command by the rule above like every other entry. The server's command line is no
entry's and derives nothing.
"""

import json
import os
import shlex
import sys
import typing

from settings_folder import FOLDER

MANIFEST = FOLDER / "service.json"

# The entry the uvicorn app is. Spelled once; the manifest's own `api` row is what it names.
API = "api"


def _manifest_entries(manifest: dict[str, typing.Any] | None = None) -> list[dict[str, typing.Any]]:
    m = manifest if manifest is not None else json.loads(MANIFEST.read_text())
    return (m.get("identity") or {}).get("entrypoints") or []


def _is_interpreter(word: str) -> bool:
    base = os.path.basename(word)
    return base.startswith("python") or base == "env"


def _normalise(tokens: list[str]) -> list[str]:
    """The argv after the interpreter: the script by basename, then the rest as given."""
    toks = list(tokens)
    while toks and _is_interpreter(toks[0]):
        toks = toks[1:]
        # `python3 -u rakhwala.py …`: an interpreter flag is not the script
        while toks and toks[0].startswith("-") and toks[0] not in ("-m",):
            toks = toks[1:]
    if not toks:
        return []
    return [os.path.basename(toks[0])] + toks[1:]


def _flags(tokens: list[str]) -> set[str]:
    return {t for t in tokens if t.startswith("-")}


def derive(argv: list[str], manifest: dict[str, typing.Any] | None = None) -> typing.Any:
    """The entry name the argv derives, or None. `argv` is the whole command line as a list,
    the interpreter included or not."""
    tokens = list(argv)
    got = _normalise(tokens)
    if not got:
        return None
    entries = _manifest_entries(manifest)

    # 1 — a check_command, exactly
    for e in entries:
        cc = e.get("check_command")
        if cc and _normalise(shlex.split(cc)) == got:
            return e["name"]

    # 2 — a command whose subcommand is equal and whose every flag is present
    sub = got[1] if len(got) > 1 else None
    have = _flags(got[2:])
    same_sub, full = [], []
    for e in entries:
        cmd = e.get("command")
        if not cmd:
            continue
        c = _normalise(shlex.split(cmd))
        if not c or c[0] != got[0]:
            continue
        csub = c[1] if len(c) > 1 else None
        if csub != sub:
            continue
        same_sub.append(e["name"])
        if _flags(c[2:]) <= have:
            full.append(e["name"])
    if len(full) == 1:
        return full[0]
    if len(full) > 1:
        # Two entries whose declared flags are all present derive neither: the record names no
        # tie-break, and a guess here would pick which gate a write meets.
        return None
    # 3 — no entry's flags are all present: the one entry whose subcommand is equal
    if len(same_sub) == 1:
        return same_sub[0]
    # 4 — none, or two sharing a subcommand
    return None


def is_check(argv: list[str], manifest: dict[str, typing.Any] | None = None) -> bool:
    """True when the argv is exactly some entry's `check_command` — a check reports what is
    missing by name, row by row, and is never refused at start (start.py)."""
    got = _normalise(list(argv))
    return bool(got) and any(
        e.get("check_command") and _normalise(shlex.split(e["check_command"])) == got
        for e in _manifest_entries(manifest))


_CURRENT = {"set": False, "entry": None}


def current() -> typing.Any:
    """This process's entry, derived once from sys.argv and held for the process's life."""
    if not _CURRENT["set"]:
        _CURRENT["entry"] = derive(sys.argv)
        _CURRENT["set"] = True
    return _CURRENT["entry"]


def pin(name: typing.Any) -> None:
    """Fix this process's entry — for the suite, which runs drivers in-process under a test's
    own argv, and for nothing else."""
    _CURRENT["entry"] = name
    _CURRENT["set"] = True


def reset() -> None:
    _CURRENT["set"] = False
    _CURRENT["entry"] = None
