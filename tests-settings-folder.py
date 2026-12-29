#!/usr/bin/env python3
"""A home's files are read from the folder RAKHWALA_SETTINGS names, and the code beside them is not looked at.

The real program is run in a process of its own, with a home that is not the one shipped here."""
import json
import os
import pathlib
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent
FAILED = []


def check(what, got, want=True):
    ok = got == want
    print(f"{'ok  ' if ok else 'FAIL'} {what}" + ("" if ok else f"\n       got  {got!r}\n       want {want!r}"))
    if not ok:
        FAILED.append(what)


def run(code, folder=None, args=()):
    env = {k: v for k, v in os.environ.items() if k != "RAKHWALA_SETTINGS"}
    if folder is not None:
        env["RAKHWALA_SETTINGS"] = str(folder)
    argv = [sys.executable, "-c", code] if code else [sys.executable, str(ROOT / "rakhwala.py"), *args]
    return subprocess.run(argv, cwd=ROOT, env=env, capture_output=True, text=True, timeout=60, check=False)


READS = """
import sys; sys.path.insert(0, "api")
import json, homes, start, entry, actuator, liveness, corrections_declared, register_snapshot, standing
from logic import settings
print(json.dumps({"homes": homes.NAMES, "own": bool(homes.own("hello")), "nobody": homes.own("absent") is None,
  "listed": sorted(homes.listed()["devices"]), "rules": str(settings.PATH), "start": str(start.MANIFEST),
  "entry": str(entry.MANIFEST), "actuator": str(standing.MANIFEST), "corrections": str(corrections_declared._CORRECTIONS_PATH),
  "snapshots": str(register_snapshot.DIR), "running": actuator.RUNNING_COMMIT, "code": liveness.CODE_COMMIT,
  "alive": liveness._commit()}))
"""


def git(folder, *args):
    return subprocess.run(["git", "-C", str(folder), "-c", "user.name=t", "-c", "user.email=t@example.org", *args],
                          capture_output=True, text=True, check=True).stdout.strip()


with tempfile.TemporaryDirectory() as tmp:
    home = pathlib.Path(tmp).resolve() / "home"
    (home / "ours").mkdir(parents=True)
    said = json.loads((ROOT / "homes.json").read_text())
    said.update(homes=[{"name": "BARN", "zone": "Europe/Oslo"}], gateways=[], templates={})
    (home / "homes.json").write_text(json.dumps(said))
    (home / "rules.json").write_text("{}")
    (home / "devices.json").write_text(json.dumps(
        {"reaches": [], "devices": [{"key": "lamp:1", "name": "Lamp", "house": "BARN", "type": "hue-light"}]}))
    manifest = json.loads((ROOT / "service.json").read_text())
    (home / "service.json").write_text(json.dumps(manifest))
    (home / "ours" / "__init__.py").write_text('COMMANDS = {"hello": (lambda argv: print("hello from the barn"), "says it")}\n')
    (home / "ours" / "hello.py").write_text("")
    # A file of the same name as one of the code's: the code's is the one that is imported.
    (home / "heartbeat.py").write_text("raise RuntimeError('the home took the place of the code')\n")
    git(home, "init", "-q")
    git(home, "add", "-A")
    git(home, "commit", "-qm", "a home")

    r = run(READS, home)
    check("the program starts on a home in another folder", (r.returncode, r.stderr[-600:]), (0, ""))
    got = json.loads(r.stdout or "{}")
    check("its homes are that folder's", got.get("homes"), ["BARN"])
    check("and its devices", got.get("listed"), ["lamp:1"])
    check("a module of its own is found, one that is not there is None", (got.get("own"), got.get("nobody")), (True, True))
    for name, file in (("rules", "rules.json"), ("start", "service.json"), ("entry", "service.json"),
                       ("actuator", "service.json"), ("corrections", "row-corrections.json"),
                       ("snapshots", "tests-fixtures/register-seed")):
        check(f"{name} reads {file} there", got.get(name), str(home / file))
    check("the running commit is the home's, and the code's is told beside it",
          (got.get("running"), got.get("alive")), (git(home, "rev-parse", "HEAD"),) * 2)
    check("the code's commit is this repository's", got.get("code"), git(ROOT, "rev-parse", "HEAD"))

    # The code inside the home, as a submodule: there `.git` is a file.
    code = home.parent / "code"
    code.mkdir()
    (code / "a.py").write_text("")
    git(code, "init", "-q")
    git(code, "add", "-A")
    git(code, "commit", "-qm", "the code")
    git(home, "-c", "protocol.file.allow=always", "submodule", "--quiet", "add", str(code), "core")
    git(home / "core", "checkout", "-q", "--detach")
    r = run(f"import liveness, pathlib; print(liveness._commit(pathlib.Path({str(home / 'core')!r})))", home)
    check("the commit of code kept as a submodule is read", r.stdout.strip(), git(code, "rev-parse", "HEAD"))

    r = run(None, home, ["hello"])
    check("a command of its own runs", (r.returncode, r.stdout.strip()), (0, "hello from the barn"))

    r = run(None, pathlib.Path(tmp) / "absent", ["--help"])
    check("a folder that is not there stops the program and is named",
          (r.returncode != 0, "RAKHWALA_SETTINGS names" in r.stderr), (True, True))

r = run(READS)
got = json.loads(r.stdout or "{}")
check("not set, everything is read beside the code",
      (got.get("rules"), got.get("start"), got.get("running") == got.get("code")),
      (str(ROOT / "rules.json"), str(ROOT / "service.json"), True))

print()
if FAILED:
    print(f"{len(FAILED)} FAILED: {FAILED}")
    sys.exit(1)
print("all settings-folder checks pass")
