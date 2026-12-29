"""Counts what is too long, written twice or used by nothing in a tree's own Python files.
The two tests-one-purpose.py use it: the core's, and that of a private part that holds the core as `core`."""
import ast
import collections
import io
import json
import re
import subprocess
import tokenize

MOST_LINES, MOST_IN_A_FUNCTION, RUN = 500, 80, 8


def python_files(root):
    names = subprocess.run(["git", "-C", str(root), "ls-files", "--cached", "--others", "--exclude-standard", "*.py"],
                           capture_output=True, text=True, check=True).stdout.split()
    return sorted({n for n in names if not n.startswith("core/") and (root / n).is_file()})


def is_test(name):
    return name.startswith(("tests-", "tests-fixtures/", "tests/"))


def too_long(root, names):
    """{file, or file:function: its lines}"""
    out = {}
    for name in names:
        text = (root / name).read_text()
        if (n := len(text.splitlines())) > MOST_LINES:
            out[name] = n
        for f in ast.walk(ast.parse(text)):
            if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)) and (n := f.end_lineno - f.lineno + 1) > MOST_IN_A_FUNCTION:
                out[f"{name}:{f.name}"] = max(n, out.get(f"{name}:{f.name}", 0))
    return out


def said(text):
    """The lines that say something, as (number, words): no comment, docstring, import or lone bracket."""
    quiet = set()
    tree = ast.parse(text)
    for n in ast.walk(tree):
        if isinstance(n, (ast.Import, ast.ImportFrom)) or (isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant)):
            quiet.update(range(n.lineno, n.end_lineno + 1))
    lines = collections.defaultdict(list)
    for t in tokenize.generate_tokens(io.StringIO(text).readline):
        if t.type not in (tokenize.COMMENT, tokenize.NL, tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT, tokenize.ENDMARKER):
            lines[t.start[0]].append(t.string)
    return [(n, " ".join(words)) for n, words in sorted(lines.items()) if n not in quiet and re.search(r"\w", " ".join(words))]


def twice(root, names):
    """[[places]] of each run of RUN lines that stands more than once; a longer run is told once."""
    where = collections.defaultdict(list)
    for name in names:
        lines = said((root / name).read_text())
        for i in range(len(lines) - RUN + 1):
            where["\n".join(w for _, w in lines[i:i + RUN])].append((name, i, lines[i][0]))
    runs = {tuple((n, i) for n, i, _ in places): places for places in where.values() if len(places) > 1}
    return sorted([f"{n}:{line}" for n, _, line in places] for key, places in runs.items()
                  if tuple((n, i - 1) for n, i in key) not in runs)


def words(root):
    """Every word that a tree's program says."""
    return {w for name in python_files(root) if not is_test(name) for _, line in said((root / name).read_text()) for w in re.findall(r"[A-Za-z_]\w*", line)}


def unused(root, names, elsewhere=()):
    """[file:name] of what is defined at the top of a program's file and said nowhere else in the program."""
    program = [n for n in names if not is_test(n)]
    count = collections.Counter(list(elsewhere))
    top = []
    for name in program:
        text = (root / name).read_text()
        for _, line in said(text):
            count.update(re.findall(r"[A-Za-z_]\w*", line))
        for n in ast.parse(text).body:
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                if n.decorator_list:
                    continue            # what decorates it uses it: a door
                top.append((name, n.name))
            elif isinstance(n, (ast.Assign, ast.AnnAssign)):
                top += [(name, t.id) for t in (n.targets if isinstance(n, ast.Assign) else [n.target]) if isinstance(t, ast.Name)]
    return sorted({f"{f}:{n}" for f, n in top if count[n] < 2 and not n.startswith("__")})


def graded(root, held, elsewhere=()):
    """[(what, ok, detail)]. `held` is {"long": {name: lines}, "twice": how many, "unused": how many}: what is still wrong."""
    names = python_files(root)
    long, runs, idle = too_long(root, names), twice(root, names), unused(root, names, elsewhere)
    want = held["long"]
    return [
        ("there are files to read", len(names) > 10, names),
        (f"nothing is too long but the {len(want)} that are listed", long == want,
         [f"{k}: {want.get(k, 'not listed')} listed, {long.get(k, 'short')} now" for k in sorted(set(long) | set(want)) if long.get(k) != want.get(k)]),
        (f"{held['twice']} blocks of {RUN} lines stand twice, no more and no fewer", len(runs) == held["twice"], [f"{len(runs)} now", *map(str, runs)]),
        (f"{held['unused']} names are used by nothing, no more and no fewer", len(idle) == held["unused"], [f"{len(idle)} now", *idle]),
    ]


def planted(folder):
    """What is seen in a small tree that has each fault once."""
    subprocess.run(["git", "init", "-q", str(folder)], check=True)
    block = "".join(f"    a{i} = {i} + x\n" for i in range(RUN))
    (folder / "one.py").write_text(f"def f(x):\n{block}    return a0\n\n\ndef idle():\n    return f(1)\n")
    (folder / "two.py").write_text(f"import one\n\n\ndef g(x):\n{block}    return one.f(a1)\n\n\nprint(g(1))\n")
    (folder / "long.py").write_text("def h():\n" + "    print(1)\n" * MOST_LINES + "\n\nh()\n")
    names = python_files(folder)
    return sorted(too_long(folder, names)), len(twice(folder, ["one.py", "two.py"])), unused(folder, names)


def main(root, held, elsewhere=()):
    import pathlib
    import tempfile
    wrong = []
    with tempfile.TemporaryDirectory(prefix="purpose.") as t:
        got = planted(pathlib.Path(t))
    want = (["long.py", "long.py:h"], 1, ["one.py:idle"])
    for what, ok, detail in [*graded(root, held, elsewhere), ("each fault is seen where it is planted", got == want, [got, want])]:
        print(f"{'ok  ' if ok else 'FAIL'}  {what}")
        if not ok:
            wrong.append(what)
            for line in detail[:80]:
                print(f"          {line}")
    print(f"\n{len(wrong)} failed: {wrong}" if wrong else "\nall checks pass")
    return 1 if wrong else 0


def read(path):
    return json.loads(path.read_text()) if path.is_file() else {"long": {}, "twice": 0, "unused": 0}
