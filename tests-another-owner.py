#!/usr/bin/env python3
"""The program runs where its code belongs to another account: it writes nothing beside the code,
and git still tells it its commit.

    python3 tests-another-owner.py
"""
import ast
import os
import pathlib
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent
sys.path[:0] = [str(ROOT), str(ROOT / "api")]
FAILED = []


def check(what, got, want=True):
    ok = got == want
    print(f"{'ok  ' if ok else 'FAIL'}  {what}" + ("" if ok else f"  — got {got!r}, want {want!r}"))
    if not ok:
        FAILED.append(what)


print("git, in a folder of somebody else's")
import standing

folder = pathlib.Path(tempfile.mkdtemp(prefix="another-owner."))
who = {f"GIT_{r}_{w}": v for r in ("AUTHOR", "COMMITTER") for w, v in (("NAME", "t"), ("EMAIL", "t@example.org"))}
for args in (("init", "-q"), ("commit", "-q", "--allow-empty", "-m", "one")):
    subprocess.run(["git", "-C", str(folder), *args], env={**os.environ, **who}, check=True)
commit = standing.subprocess.run(["git", "-C", str(folder), "rev-parse", "HEAD"], capture_output=True,
                                 text=True, check=True).stdout.strip()
other = {**os.environ, "GIT_TEST_ASSUME_DIFFERENT_OWNER": "1"}      # git's own switch for its tests
bare = subprocess.run(["git", "-C", str(folder), "rev-parse", "HEAD"], capture_output=True, text=True,
                      check=False, env=other)
check("git alone refuses it", (bare.returncode != 0, "dubious ownership" in bare.stderr), (True, True))
standing.FOLDER = folder
real = subprocess.run
subprocess.run = lambda *a, **k: real(*a, **k, env=other)
try:
    check("the program still learns its commit", standing._git("rev-parse", "HEAD"), commit)
finally:
    subprocess.run = real

print("\nthe sweep's lock")
source = (ROOT / "commands" / "sweep.py").read_text()
lock = next(n for n in ast.walk(ast.parse(source)) if isinstance(n, ast.FunctionDef) and n.name == "single_run")
# The function as it stands in the program, in a file that may only be read.
only = folder / "program.py"
only.write_text("import contextlib, fcntl, sys\nfrom collections.abc import Iterator\n\n\n" + "\n".join(
    line[lock.col_offset:] for line in source.splitlines()[lock.decorator_list[0].lineno - 1:lock.end_lineno])
    + "\n\n\nif __name__ == '__main__':\n    with single_run():\n        print('ran')\n")
only.chmod(0o400)
folder.chmod(0o500)
import importlib.util

spec = importlib.util.spec_from_file_location("program", only)
program = importlib.util.module_from_spec(spec)
sys.dont_write_bytecode = True
spec.loader.exec_module(program)


def second():
    r = subprocess.run([sys.executable, "-B", str(only)], capture_output=True, text=True, check=False)
    return r.returncode, r.stdout.strip() or r.stderr.strip()


with program.single_run():
    check("a second sweep goes away while one runs", second(),
          (1, "another sweep is running in this clone — exiting"))
check("and runs when it has ended", second(), (0, "ran"))
check("nothing is left beside the code", sorted(p.name for p in folder.iterdir()), [".git", "program.py"])
folder.chmod(0o700)

print()
if FAILED:
    print(f"FAILED: {len(FAILED)} — " + ", ".join(FAILED))
    sys.exit(1)
print("all checks pass")
