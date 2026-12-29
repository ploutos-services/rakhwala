"""What mypy finds in a tree, by the settings of its mypy.ini, and the marks that would hide a fault from it.
The two tests-types.py use it: the core's, and that of a private part that holds the core as `core`."""
import pathlib
import re
import subprocess
import sys
import tempfile

MARKS = re.compile(r"#\s*type:\s*ignore|#\s*mypy:|no_type_check")
PLANTED = {
    "a wrong argument": ("def f(n: int) -> int:\n    return n\n\n\nf('a word')\n", "arg-type"),
    "a None that is used": ("import re\n\n\ndef g(text):\n    return re.match('a', text).group()\n", "union-attr"),
    "a line that is never reached": ("def h(n: int) -> int:\n    if isinstance(n, int):\n        return 1\n    return 2\n", "unreachable"),
}


def program(root):
    """Every Python file of the tree but its tests and their fixtures, and but the core's in a private part."""
    names = subprocess.run(["git", "-C", str(root), "ls-files", "--cached", "--others", "--exclude-standard", "*.py"],
                           capture_output=True, text=True, check=True).stdout.split()
    return [n for n in names if not n.startswith(("tests-", "tests-fixtures/", "tests/", "core/")) and (root / n).is_file()]


def mypy(root, files, *more):
    """The faults, a line for each."""
    with tempfile.TemporaryDirectory(prefix="types.") as cache:
        done = subprocess.run([sys.executable, "-m", "mypy", "--config-file", str(root / "mypy.ini"), "--cache-dir", cache,
                               "--no-error-summary", "--hide-error-context", *more, *files],
                              cwd=root, capture_output=True, text=True, check=False)
    faults = [line for line in done.stdout.splitlines() if ": error: " in line]
    if done.returncode not in (0, 1) and not faults:
        faults = [f"mypy did not run: {(done.stderr or done.stdout).strip()[:500]}"]
    return faults


def main(root, untyped):
    """`untyped` is how many functions do not say yet what they take and give. It goes down, and never up."""
    wrong = []

    def check(what, ok, detail=()):
        print(f"{'ok  ' if ok else 'FAIL'}  {what}")
        if not ok:
            wrong.append(what)
            for line in list(detail)[:40]:
                print(f"          {line}")

    files = program(root)
    check("there is a program to read", len(files) > 10, files)
    faults = mypy(root, files)
    check("the types of the program have no fault", faults == [], faults)
    marks = [f"{name}:{n}" for name in files for n, line in enumerate((root / name).read_text().splitlines(), 1) if MARKS.search(line)]
    check("no mark hides one", marks == [], marks)
    bare = [line for line in mypy(root, files, "--disallow-untyped-defs") if "-untyped-def]" in line]
    check(f"{untyped} functions do not say yet what they take and give, no more and no fewer", len(bare) == untyped,
          [f"{len(bare)} now: put this number in tests-types.py if it is lower", *bare[:5]])
    with tempfile.TemporaryDirectory(prefix="planted.") as folder:
        for what, (text, code) in PLANTED.items():
            path = pathlib.Path(folder) / "planted.py"
            path.write_text(text)
            got = mypy(root, [str(path)])
            check(f"seen: {what}", any(f"[{code}]" in line for line in got), got)
    print(f"\n{len(wrong)} failed: {wrong}" if wrong else "\nall checks pass")
    return 1 if wrong else 0
