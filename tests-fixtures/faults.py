"""What ruff finds in a tree. There is nothing to find: a change that adds a fault is refused.

ruff is told to look through every mark that silences it, and the
marks are counted too, as `silenced`. It reads each Python file git knows or would add, whatever its folder. An engine
that is absent, at another version or failing is an error, never a count of none.
"""
import collections
import json
import pathlib
import re
import subprocess
import sys
import tempfile

RUFF = "0.17.8"
ENGINE = (sys.executable, "-P", "-m", "ruff")   # -P: a ruff.py in the tree is not the engine
MARK = re.compile(r"#\s*(?:noqa\b|(?:ruff|flake8|isort)\s*:)", re.IGNORECASE)


class CannotCount(Exception):
    """Something the count needs did not run, so nothing is known."""


def said_by(tree, *command, good=(0,)):
    """What a command started in `tree` prints. ruff takes that folder for the home of the tree's own modules."""
    try:
        p = subprocess.run(command, cwd=tree, capture_output=True, text=True, timeout=120, check=False)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise CannotCount(f"{command[0]}: {e}") from e
    if p.returncode not in good:
        raise CannotCount(p.stderr.strip()[-400:] or f"{command[0]} ended {p.returncode}")
    return p.stdout


def python_files(tree):
    """Each Python file of the tree by its name in it: `.py`, or a first line that calls python."""
    out = []
    for name in said_by(tree, "git", "ls-files", "-z", "--cached", "--others", "--exclude-standard").split("\0"):
        path = tree / name
        if not name or not path.is_file():
            continue
        with path.open("rb") as f:
            first = f.readline(200)
        if path.suffix == ".py" or (first.startswith(b"#!") and b"python" in first):
            out.append(name)
    if not out:
        raise CannotCount(f"no Python file under {tree}")
    return sorted(set(out))


def places(tree, names):
    """{(file, rule): [line, ...]} for every fault and every silencing mark in the named files."""
    tree = pathlib.Path(tree).resolve()
    said = said_by(tree, *ENGINE, "--version").split()
    if said[-1:] != [RUFF]:
        raise CannotCount(f"this check counts with ruff {RUFF}, and {' '.join(said) or 'none'} is installed")
    found = collections.defaultdict(list)
    listed = said_by(tree, *ENGINE, "check", "--isolated", "--no-cache", "--ignore-noqa",
                     "--output-format", "json", "--", *names, good=(0, 1))
    for f in json.loads(listed):
        found[str((tree / f["filename"]).relative_to(tree)), f["code"] or "invalid-syntax"].append(f["location"]["row"])
    for name in names:
        for n, line in enumerate((tree / name).read_text().splitlines(), 1):
            if MARK.search(line):
                found[name, "silenced"].append(n)
    return dict(found)


def planted():
    """The kinds seen in a small tree with one fault in the open and one behind each sort of mark."""
    hidden = {"open.py": "", "noqa.py": "  # no" + "qa", "ruff.py": "  # ru" + "ff: ignore[F401]"}
    with tempfile.TemporaryDirectory() as d:
        for name, mark in hidden.items():
            pathlib.Path(d, name).write_text(f"import os{mark}\n")
        return set(places(d, sorted(hidden)))


PLANTED = {("open.py", "F401"), ("noqa.py", "F401"), ("ruff.py", "F401"), ("noqa.py", "silenced"), ("ruff.py", "silenced")}


def main(tree):
    """The test of one tree. Returns the exit code."""
    try:
        found, seen = places(tree, python_files(pathlib.Path(tree))), planted()
    except CannotCount as e:
        print(f"FAIL  the count was made\nFAIL      {e}")
        return 1
    results = [("the planted faults are seen, hidden or not", sorted(map(str, PLANTED - seen))),
               ("the tree has no fault and hides none",
                [f"{name}: {rule} at line {', '.join(map(str, lines))}" for (name, rule), lines in sorted(found.items())])]
    for label, wrong in results:
        print(f"{'FAIL' if wrong else 'ok  '}  {label}" + "".join(f"\nFAIL      {w}" for w in wrong))
    return 1 if any(wrong for _label, wrong in results) else 0
