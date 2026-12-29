#!/usr/bin/env python3
"""`dirty` on /actuator/info: does the running tree differ from the commit it names?

The flag counts only TRACKED files that differ. `bool(git status --porcelain)` counts untracked
files too, and a deployed tree always carries some — `__pycache__`, a rendered `.env`, a
virtualenv — so such a flag reads `true` for ever and says nothing about the code that runs.

Each case is built on a scratch repository and the flag is read after each change, so the check is
SEEN to answer differently: clean, then residue, then a real modification.
"""
import json
import pathlib
import subprocess
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent / "api"))
import standing

failures = []


def check(name, ok, detail=""):
    print(f"{'ok  ' if ok else 'FAIL'}  {name}" + (f"  — {detail}" if detail else ""))
    if not ok:
        failures.append(name)


def git(root, *args):
    subprocess.run(["git", "-C", str(root), *args], check=True,
                   capture_output=True, text=True)


with tempfile.TemporaryDirectory() as tmp:
    # standing._git runs against FOLDER — the repository root of the deployed tree.
    root = pathlib.Path(tmp) / "tree"
    (root / "api").mkdir(parents=True)
    standing.FOLDER = root
    git(root.parent, "init", "-q", "tree")
    git(root, "config", "user.email", "t@t")
    git(root, "config", "user.name", "t")
    (root / "shipped.py").write_text("x = 1\n")
    git(root, "add", "shipped.py")
    git(root, "commit", "-qm", "the commit the door names")

    st = standing._tree_state()
    check("a tree that IS its commit reports dirty false", st["dirty"] is False, json.dumps(st))

    # RESIDUE is the normal state of every deployed tree: bytecode and a rendered environment file
    # nobody committed.
    (root / "__pycache__").mkdir()
    (root / "__pycache__" / "shipped.cpython-313.pyc").write_bytes(b"\x00")
    (root / ".env").write_text("A=1\n")
    st = standing._tree_state()
    check("build residue is NOT dirt, and is counted beside it",
          st["dirty"] is False and st["untracked_count"] == 2, json.dumps(st))

    # THE REAL THING. A tracked file that differs means the code is not the commit above, which
    # invalidates every verdict taken against it — and the path is named so the next reader can act
    # on it without a shell on the server.
    (root / "shipped.py").write_text("x = 2\n")
    st = standing._tree_state()
    check("a modified tracked file IS dirt, and the path is named",
          st["dirty"] is True and st["modified"] == ["shipped.py"], json.dumps(st))

    # `_git` strips its reply, so the first status line loses the leading space of ' M path'; a
    # fixed [3:] slice would eat one character of exactly that first path.
    (root / "api" / "second.py").write_text("y = 1\n")
    git(root, "add", "api/second.py")
    git(root, "commit", "-qm", "a second tracked file")
    (root / "api" / "second.py").write_text("y = 2\n")
    st = standing._tree_state()
    check("every path survives whole, including the first",
          st["modified"] == ["api/second.py", "shipped.py"], json.dumps(st))

    # GIT DOES NOT ANSWER: the folder is no repository any more. "Clean" would be a word nobody measured.
    (root / ".git").rename(root / "gone")
    st = standing._tree_state()
    check("where git does not answer, dirty is null and not false", st["dirty"] is None and st["untracked_count"] is None, json.dumps(st))

print()
if failures:
    print(f"FAILED: {len(failures)} — " + ", ".join(failures))
    sys.exit(1)
print("all checks passed")
