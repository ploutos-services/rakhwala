#!/usr/bin/env python3
"""seen_to_fail.py tells a test that sees a break from one that does not, on a small tree of its own.

    python3 tests-seen-to-fail.py
"""
import json
import pathlib
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import seen_to_fail

WRONG = []


def check(what, got, want=True):
    ok = got == want
    print(f"{'ok  ' if ok else 'FAIL'}  {what}" + ("" if ok else f"  — got {got!r}, want {want!r}"))
    if not ok:
        WRONG.append(what)


# The word that says a check failed, put together here: this file's own run prints what the small
# tests say, and must not look red itself.
RED = "FA" + "IL"
HEAD = "import sys\nimport program\n"
TESTS = {
    "sees": HEAD + f"ok = program.two() == 2\nprint('ok' if ok else '{RED}  two is two')\nsys.exit(not ok)\n",
    "blind": HEAD + "program.two()\nprint('ok    nothing is asked')\n",
    "crashes": HEAD + "print('ok    ' + 'ab'[program.two() - 1])\n",
    "other": HEAD + f"ok = program.two() == 2\nprint('ok' if ok else '{RED}  something else')\nsys.exit(not ok)\n",
    "red": f"import sys\nprint('{RED}  two is two')\nsys.exit(1)\n",
    "green-word": HEAD + f"ok = program.two() == 2\nprint('{RED}  two is two')\nsys.exit(not ok)\n",
}


def tree(tests, entries, **files):
    root = pathlib.Path(tempfile.mkdtemp(prefix="seen.")) / "small"
    (root / "api").mkdir(parents=True)
    (root / "program.py").write_text('"""A program."""\n\n\ndef two():\n    return 2\n')
    for name in tests:
        (root / f"tests-{name}.py").write_text(TESTS[name])
    for name, text in files.items():
        (root / "api" / f"{name}.py").write_text(text)
    (root / seen_to_fail.LIST).write_text(json.dumps(entries))
    return root


def entry(test, **more):
    # As long as what it replaces: a compiled file kept from the unbroken run would hide it.
    return {"test": f"tests-{test}.py", "file": "program.py", "from": "return 2", "to": "return 3",
            "red": "two is two", **more}


def said(tests, entries, **files):
    wrong, _many = seen_to_fail.play(tree(tests, entries, **files))
    return [why for _name, why in wrong]


check("a check that sees the break is seen", said(["sees"], [entry("sees")]), [])
for test, words in {"blind": "it stays green", "crashes": "it crashes, and no check fails",
                    "other": "another check fails", "red": "it is red before the break",
                    "green-word": "the unbroken run prints the same line"}.items():
    got = said([test], [entry(test)])
    check(f"{test}: {words}", len(got) == 1 and words in got[0], True)
check("a test with no entry is named", said(["sees", "blind"], [entry("sees")]), ["no break is listed for it"])
check("an entry with no test is named", said(["sees"], [entry("sees"), entry("gone")]), ["there is no such test file"])
for words, more in {"`from` stands 0 times": {"from": "return 9"}, "is a test or its fixture": {"file": "tests-sees.py"},
                    "there is no": {"file": "gone.py"}, "names no check": {"red": " "}}.items():
    got = said(["sees"], [entry("sees", **more)])
    check(f"an entry is refused: {words}", len(got) == 1 and words in got[0], True)

WHO = "def policy(x):\n    return lambda f: f\n\n\n@policy(1)\nasync def anyone():\n    pass\n\n\n@policy(1)\nasync def some():\n    pass\n"
check("a rule of who may enter shows both arms, and the open one the first",
      said(["sees"], [entry("sees", rule=["anyone", "lets in"]), entry("sees", rule=["some", "lets in"]),
                      entry("sees", rule=["listed", "refuses"])], who_may=WHO),
      ["no break shows that it lets in", "no break shows that it refuses"])

root = tree(["sees"], [entry("sees")])
before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
seen_to_fail.play(root)
check("nothing is written in the tree", {p: p.read_bytes() for p in root.rglob("*") if p.is_file()} == before)
got = next(iter(seen_to_fail.in_copies(root, seen_to_fail.find, ["tests-sees.py"])))
check("a break is proposed, and plays", (got["test"], got["red"],
      said(["sees"], [got])), ("tests-sees.py", "two is two", []))
got = next(iter(seen_to_fail.in_copies(tree(["blind"], []), seen_to_fail.find, ["tests-blind.py"])))
check("none is proposed for a test that sees nothing", isinstance(got, str))

print()
if WRONG:
    print(f"{RED}ED: {len(WRONG)} — " + ", ".join(WRONG))
    sys.exit(1)
print("all checks pass")
