"""A process knows its entry from its own argv, and the derivation is graded over every form.

The write selector and the start-up reader of `required_by` read ONE fact: the manifest entry
this process's command line derives. It is never read from the environment. This grades the
derivation over

  * every manifest `command` (each derives its own entry),
  * every `check_command` (`api --check -> api` and `presence --check -> presence` by name),
  * the three runs a person makes (the walk, the jog, `presence --once --force`),
  * a server's own forms — a venv interpreter, an absolute script path, `rakhwala.py api` (a
    uvicorn command line derives nothing),
  * and the refusals: a subcommand two entries share with neither's flags present, and a
    command that is no entry at all, derive nothing.

    python3 tests-entry-derivation.py
"""
import json
import pathlib
import shlex
import sys

REPO = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(REPO / "api"))

import entry  # noqa: E402

fail = 0


def check(label, ok, detail=""):
    global fail
    print(f"{'ok  ' if ok else 'FAIL'}  {label}" + (f"\n          {detail}" if detail and not ok
                                                    else ""))
    if not ok:
        fail = 1


manifest = json.loads((REPO / "service.json").read_text())
entries = manifest["identity"]["entrypoints"]


def d(cmd):
    return entry.derive(shlex.split(cmd), manifest)


# ── every manifest command and check_command derives its own entry ────────────────────────────
for e in entries:
    got = d(e["command"])
    check(f"command of {e['name']!r} derives {e['name']!r}", got == e["name"],
          f"{e['command']!r} -> {got!r}")
    if e.get("check_command"):
        got = d(e["check_command"])
        check(f"check_command of {e['name']!r} derives {e['name']!r}", got == e["name"],
              f"{e['check_command']!r} -> {got!r}")

# ── by name, the two the record names ─────────────────────────────────────────────────────────
check("`rakhwala.py api --check` derives api", d("rakhwala.py api --check") == "api")
check("`rakhwala.py presence --check` derives presence",
      d("rakhwala.py presence --check") == "presence")

# ── a person's runs ───────────────────────────────────────────────────────────────────────────
check("the walk `command-check --house COTTAGE` derives command-check",
      d("rakhwala.py command-check --house COTTAGE") == "command-check")
check("the jog — `shades` without --no-jog — derives shades", d("rakhwala.py shades") == "shades")
check("`presence --once --force` derives presence",
      d("rakhwala.py presence --once --force") == "presence")

# ── a server's own forms ──────────────────────────────────────────────────────────────────────
check("a venv interpreter and an absolute script path",
      d("/srv/rakhwala/.venv/bin/python3 /srv/rakhwala/rakhwala.py ups") == "ups")
check("an interpreter flag before the script",
      d("python3 -u /usr/lib/x/rakhwala.py sweep") == "sweep")
check("`rakhwala.py api` derives api", d("python3 rakhwala.py api") == "api")
check("  ...from a server's own form of it",
      d("/srv/rakhwala/.venv/bin/python3 /usr/lib/rakhwala/rakhwala.py api") == "api")

# ── what derives nothing ──────────────────────────────────────────────────────────────────────
check("`presence` bare derives presence — the one entry of its subcommand",
      d("rakhwala.py presence") == "presence", repr(d("rakhwala.py presence")))
two = {"identity": {"entrypoints": [
    {"name": "a", "type": "job", "command": "python3 rakhwala.py same --one"},
    {"name": "b", "type": "worker", "command": "python3 rakhwala.py same --two"}]}}
check("a subcommand two entries share, neither's flags present, derives nothing",
      entry.derive(shlex.split("rakhwala.py same"), two) is None)
check("a subcommand that is no entry (`env`) derives nothing", d("rakhwala.py env") is None)
check("a test file derives nothing", d("tests-entry-derivation.py") is None)
# A UVICORN COMMAND LINE IS NO ENTRY'S: the server is `rakhwala.py api`.
check("the uvicorn line derives nothing",
      d("/srv/rakhwala/.venv/bin/uvicorn main:app --app-dir api --host 1 --port 2") is None)
check("`python -m uvicorn main:app` derives nothing",
      d("/srv/rakhwala/.venv/bin/python3 -m uvicorn main:app --app-dir api") is None)

# ── is_check: a check is never refused at start ──────────────────────────────────────────────
check("is_check knows a check_command", entry.is_check(shlex.split("rakhwala.py ups --check"),
                                                       manifest))
check("  ...and not a command", not entry.is_check(shlex.split("python3 rakhwala.py ups"),
                                                    manifest))

# ── the retired entries are gone ──────────────────────────────────────────────────────────────
names = {e["name"] for e in entries}
for gone in ("oven", "alarm", "available"):
    check(f"{gone!r} is no manifest entry", gone not in names)
check("'presence-listen' is no manifest entry", "presence-listen" not in names)
check("`arrive` declares its check_command",
      next(e for e in entries if e["name"] == "arrive").get("check_command")
      == "rakhwala.py arrive --check")

print("\nstatus:", "ok" if not fail else "FAILED")
sys.exit(fail)
