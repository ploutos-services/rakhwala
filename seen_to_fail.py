#!/usr/bin/env python3
"""Each test file is seen to fail: a break of the program is made in a copy, and a check must go red.

    python3 seen_to_fail.py play <folder> [word ...]     every break of its seen-to-fail.json
    python3 seen_to_fail.py find <folder> <test> ...     proposes a break for a test, as json

RED IS A FAILED CHECK, NEVER A CRASH: the run ends with a failure and prints a line with FAIL and the
entry's words, which the unbroken run does not print. Nothing is written in <folder>.
"""
import ast
import collections
import collections.abc
import concurrent.futures
import contextlib
import json
import os
import pathlib
import queue
import shutil
import subprocess
import sys
import tempfile
import time
import typing

LIST = "seen-to-fail.json"
SECONDS = 180
# What must be seen of a rule of who may enter, and of the write of money.
ARMS = ("lets in", "refuses")

# Put before the test's own start by the interpreter itself, in its child processes too.
TRACE = '''import atexit, os, sys, threading
_root, _out, _seen = os.environ["SEEN_ROOT"], os.environ["SEEN_OUT"], {}
def _prof(frame, event, arg):
    if event == "call":
        c = frame.f_code
        if c.co_filename.startswith(_root) and c.co_name[0] != "<":
            k = (c.co_filename, c.co_firstlineno)
            _seen[k] = _seen.get(k, 0) + 1
def _end():
    sys.setprofile(None)
    with open(_out, "a") as f:
        f.writelines(f"{n}\\t{line}\\t{name}\\n" for (name, line), n in _seen.items())
atexit.register(_end)
threading.setprofile(_prof)
sys.setprofile(_prof)
'''


class Wrong(Exception):
    """An entry that cannot be played, in one sentence."""


def tests_of(root: typing.Any) -> list[str]:
    return sorted(p.name for p in root.glob("tests-*.py"))


def copy_of(root: typing.Any, into: typing.Any) -> typing.Any:
    """The tree as it stands, its .git with it, and no compiled file."""
    tree = into / root.name
    shutil.copytree(root, tree, symlinks=True, ignore=shutil.ignore_patterns("__pycache__", ".ruff_cache"))
    # A test may read a repository that lies beside this one.
    for beside in root.parent.iterdir():
        if beside.name != root.name and beside.is_dir() and not (into / beside.name).exists():
            (into / beside.name).symlink_to(beside)
    return tree


def run(tree: typing.Any, test: str, seconds: float = SECONDS, **more: str) -> typing.Any:
    env = {k: v for k, v in os.environ.items() if k not in ("ALERTS_API_URL", "ALERT_IDENTITY_DIR")}
    env.update(PYTHONDONTWRITEBYTECODE="1", **more)
    try:
        p = subprocess.run([sys.executable, test], cwd=tree, env=env, capture_output=True, text=True,
                           errors="replace", timeout=seconds, check=False)
        return p.returncode, (p.stdout + "\n" + p.stderr).splitlines()
    except subprocess.TimeoutExpired:   # no exit code says that it did not end
        return None, []


def failed_lines(said: list[str]) -> list[str]:
    return [line.strip() for line in said if line.strip().startswith("FAIL")]


@contextlib.contextmanager
def changed(path: typing.Any, text: str) -> collections.abc.Iterator[None]:
    was = path.read_bytes()
    path.write_text(text)
    try:
        yield
    finally:
        path.write_bytes(was)


def broken_text(tree: typing.Any, entry: dict[str, typing.Any]) -> tuple[typing.Any, str]:
    path = tree / entry["file"]
    if path.name.startswith("tests-") or "tests-fixtures" in path.parts:
        raise Wrong(f"{entry['file']} is a test or its fixture, and the break is of the program")
    if not path.is_file():
        raise Wrong(f"there is no {entry['file']}")
    text = path.read_text()
    if text.count(entry["from"]) != 1:
        raise Wrong(f"`from` stands {text.count(entry['from'])} times in {entry['file']}, not once")
    return path, text.replace(entry["from"], entry["to"])


def why_not_red(tree: typing.Any, entry: dict[str, typing.Any], unbroken: typing.Any) -> str:
    """"" where the break turns the entry's check red, else why not."""
    rc, said = unbroken
    if rc != 0:
        return f"it is red before the break ({'no end' if rc is None else rc}): {(failed_lines(said) or said[-1:])[:1]}"
    if not entry.get("red", "").strip():
        return "the entry names no check"
    if any(entry["red"] in line for line in failed_lines(said)):
        return "the unbroken run prints the same line"
    path, text = broken_text(tree, entry)
    with changed(path, text):
        rc, said = run(tree, entry["test"])
    if rc == 0:
        return "it stays green"
    if rc is None:
        return "it does not end"
    red = failed_lines(said)
    if any(entry["red"] in line for line in red):
        return ""
    return f"another check fails: {red[0][:160]}" if red else f"it crashes, and no check fails: {(said or [''])[-1][:160]}"


def play(root: typing.Any, words: tuple[typing.Any, ...] | list[str] = ()) -> tuple[list[tuple[str, str]], int]:
    """[(entry's name, why it is wrong)]"""
    entries = json.loads((root / LIST).read_text())
    tests = tests_of(root)
    wrong = [(t, "no break is listed for it") for t in tests if t not in {e["test"] for e in entries}]
    wrong += [(e["test"], "there is no such test file") for e in entries if e["test"] not in tests]
    wrong += rules_without_arms(root, entries)
    by_test = collections.defaultdict(list)
    for e in entries:
        if e["test"] in tests and (not words or any(w in e["test"] for w in words)):
            by_test[e["test"]].append(e)

    def one(tree: typing.Any, test: str) -> list[tuple[str, str]]:
        unbroken, out = run(tree, test), []
        for e in by_test[test]:
            try:
                why = why_not_red(tree, e, unbroken)
            except Wrong as x:
                why = str(x)
            if why:
                out.append((f"{test}, {e['file']}: {e['from'].strip()[:60]!r}", why))
        return out

    for out in in_copies(root, one, sorted(by_test)):
        wrong += out
    return wrong, sum(map(len, by_test.values()))


def in_copies(root: typing.Any, act: collections.abc.Callable[..., typing.Any], items: list[str]) -> collections.abc.Iterator[typing.Any]:
    """`act(tree, item)` for each item, each worker in a copy of its own."""
    many = min(8, os.cpu_count() or 2, max(1, len(items)))
    with tempfile.TemporaryDirectory(prefix="seen-to-fail.") as t:
        trees: queue.SimpleQueue = queue.SimpleQueue()
        for n in range(many):
            (pathlib.Path(t) / str(n)).mkdir()
            trees.put(copy_of(root, pathlib.Path(t) / str(n)))

        def with_tree(item: str) -> typing.Any:
            tree = trees.get()
            try:
                return act(tree, item)
            finally:
                trees.put(tree)
        with concurrent.futures.ThreadPoolExecutor(many) as pool:
            yield from pool.map(with_tree, items)


def rules_without_arms(root: typing.Any, entries: list[dict[str, typing.Any]]) -> list[tuple[str, str]]:
    """The rules that the list says must show both arms, and those of the code, with an arm missing."""
    shown = {tuple(e["rule"]) for e in entries if e.get("rule")}
    need = set()
    who = root / "api" / "who_may.py"
    if who.is_file():
        for n in ast.parse(who.read_text()).body:
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and any(
                    getattr(d, "id", getattr(getattr(d, "func", None), "id", "")) == "policy" for d in n.decorator_list):
                need |= {(n.name, arm) for arm in ARMS if (n.name, arm) != ("anyone", "refuses")}
    need |= {(rule, arm) for rule, _arm in shown for arm in ARMS if (rule, arm) != ("anyone", "refuses")}
    return [(f"rule {rule}", f"no break shows that it {arm}") for rule, arm in sorted(need - shown)]


# ── proposing a break ────────────────────────────────────────────────────────────────────

def called(tree: typing.Any, test: str, scratch: typing.Any) -> list[tuple[int, str, int]]:
    """[(times called, file, first line)] of the program's functions, the least called first."""
    hook = scratch / "hook"
    hook.mkdir(exist_ok=True)
    (hook / "sitecustomize.py").write_text(TRACE)
    out = scratch / "calls"
    out.write_text("")
    run(tree, test, SEEN_ROOT=str(tree), SEEN_OUT=str(out), PYTHONPATH=str(hook))
    times: collections.Counter = collections.Counter()
    for row in out.read_text().splitlines():
        n, line, name = row.split("\t")
        times[name, int(line)] += int(n)
    skip = ("tests-", "conftest")
    return sorted((n, name, line) for (name, line), n in times.items()
                  if not pathlib.Path(name).name.startswith(skip) and "tests-fixtures" not in name)


def ways(source: str, line: int) -> typing.Any:
    """[(from line, to line, the new lines)] — the small breaks of the function that starts at `line`."""
    lines = source.splitlines(keepends=True)
    for f in ast.walk(ast.parse(source)):
        if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)) and line in (f.lineno, *(d.lineno for d in f.decorator_list)):
            break
    else:
        return

    def put(node: typing.Any, text: str) -> tuple[int, int, str] | None:
        if node.lineno != node.end_lineno:
            return None
        row = lines[node.lineno - 1].encode()
        return node.lineno, node.end_lineno, (row[:node.col_offset] + text.encode() + row[node.end_col_offset:]).decode()

    for n in ast.walk(f):
        got = None
        said = ast.get_source_segment(source, n) if hasattr(n, "lineno") else None
        if isinstance(n, (ast.Compare, ast.BoolOp)):
            got = put(n, f"(not ({said}))")
        elif isinstance(n, ast.Return) and n.value is not None:
            value = ast.get_source_segment(source, n.value)
            got = put(n.value, f"(not ({value}))" if isinstance(n.value, (ast.Compare, ast.BoolOp, ast.UnaryOp)) else "None")
        elif isinstance(n, ast.Constant) and isinstance(n.value, bool):
            got = put(n, str(not n.value))
        elif isinstance(n, ast.Constant) and isinstance(n.value, (int, float)):
            got = put(n, f"{n.value + 1}")
        elif isinstance(n, ast.If) and n.test.lineno == n.test.end_lineno:
            got = put(n.test, f"not ({ast.get_source_segment(source, n.test)})")
        if got:
            yield got
    first = f.body[1] if len(f.body) > 1 and isinstance(f.body[0], ast.Expr) else f.body[0]
    if first.lineno > f.lineno:
        yield first.lineno, f.body[-1].end_lineno, " " * first.col_offset + "return None\n"


def find(tree: typing.Any, test: str, most: int = 250) -> dict[str, str] | str:
    """An entry whose break turns a check of `test` red, or a sentence."""
    began = time.monotonic()
    rc, said = run(tree, test)
    enough = 5 + 3 * (time.monotonic() - began)      # a break may make a test wait for ever
    if rc != 0:
        return f"{test}: it is red before a break"
    before = set(failed_lines(said))
    tried, fallback = 0, None
    with tempfile.TemporaryDirectory(prefix="seen-to-fail.") as t:
        functions = called(tree, test, pathlib.Path(t))
    # The settings are read by everything: a break there tells nothing of what a test is about.
    functions = [f for f in functions if pathlib.Path(f[1]).name not in ("homes.py", "settings_folder.py", "with_core.py")]
    for _n, name, line in functions:
        path = pathlib.Path(name)
        source = path.read_text()
        rows = source.splitlines(keepends=True)
        for a, b, new in list(ways(source, line))[:6]:
            tried += 1
            if tried > most:
                return fallback or f"{test}: no break found in {most} tries"
            text = "".join(rows[:a - 1]) + new + "".join(rows[b:])
            with changed(path, text):
                rc, said = run(tree, test, enough)
            red = [r for r in failed_lines(said) if r not in before]
            if rc in (0, None) or not red:
                continue
            entry = entry_of(tree, test, path, source, (a, b, new), red)
            if entry and (not entry["red"] or any(entry["red"] in line for line in before)):
                continue
            if entry and not any("Traceback" in s for s in said):
                return entry
            fallback = fallback or entry
    return fallback or f"{test}: no break found, {tried} tried"


def entry_of(tree: typing.Any, test: str, path: typing.Any, source: str, change: tuple[int, int, str],
             red: list[str]) -> dict[str, str] | None:
    """The change as text that stands once: lines above are taken in until it does."""
    a, b, new = change
    rows = source.splitlines(keepends=True)
    for up in range(12):
        above = "".join(rows[max(0, a - 1 - up):a - 1])
        was = above + "".join(rows[a - 1:b])
        if source.count(was) == 1:
            words = red[0].split("FAIL", 1)[1].strip(" :\t")
            for end in ("  — ", " — got", "   got ", "  got ", ": got "):
                words = words.split(end)[0]
            return {"test": test, "file": str(path.relative_to(tree)), "from": was, "to": above + new, "red": words[:120].strip()}
    return None


def main(argv: list[str]) -> None:
    if len(argv) < 2 or argv[0] not in ("play", "find"):
        sys.exit(__doc__)
    root = pathlib.Path(argv[1]).resolve()
    if argv[0] == "find":
        for got in in_copies(root, find, argv[2:]):
            print(json.dumps(got, ensure_ascii=False), flush=True)
        return
    wrong, many = play(root, argv[2:])
    for name, why in wrong:
        print(f"FAIL  {name}: {why}")
    print(f"{many} breaks played in {root.name}, {len(wrong)} wrong")
    sys.exit(1 if wrong or not many else 0)


if __name__ == "__main__":
    main(sys.argv[1:])
