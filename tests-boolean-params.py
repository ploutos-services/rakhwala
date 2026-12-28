#!/usr/bin/env python3
"""A TRUE-OR-FALSE PARAMETER IS TRUE OR FALSE, for every verb of every type that declares one.

  * true and false pass unchanged;
  * the texts "true" and "false", which a web form sends, become true and false;
  * any other text, 0, 1 and null are refused `bad-parameter`, before any driver;
  * a declared default still stands when the parameter is not sent.

    python3 tests-boolean-params.py
"""

import json
import pathlib
import sys

REPO = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(REPO / "api"))

import register  # noqa: E402

FAILURES = []


def check(label, ok, detail=""):
    print(f"{'ok  ' if ok else 'FAIL'}  {label}" + (f"  — {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(label)


def actions(node):
    """Every action in the shipped types, wherever the file nests it."""
    if isinstance(node, dict):
        if "verb" in node and isinstance(node.get("params"), list):
            yield node
        for value in node.values():
            yield from actions(value)
    elif isinstance(node, list):
        for value in node:
            yield from actions(value)


def refusal(action, given):
    try:
        register.check_params(action, given)
    except register.Refused as e:
        return e.reason
    return None


TYPES = json.loads((REPO / "api/data/register/device-types.json").read_text())
graded = 0
for action in actions(TYPES):
    for spec in action["params"]:
        if spec["datatype"] != "boolean":
            continue
        graded += 1
        # The one parameter alone, so that no other parameter's rule answers for it.
        alone = {**action, "params": [spec]}
        name = spec["name"]
        for good in (True, False):
            check(f"{action['verb']}.{name} takes {good}",
                  register.check_params(alone, {name: good}) == {name: good})
        for text, meant in (("true", True), ("false", False)):
            got = register.check_params(alone, {name: text})[name]
            check(f"{action['verb']}.{name} reads the text {text!r} as {meant}", got is meant, repr(got))
        for bad in ("False", "on", "", 0, 1, None, []):
            got = refusal(alone, {name: bad})
            check(f"{action['verb']}.{name} refuses {bad!r}", got == "bad-parameter", repr(got))
        if "default" in spec:
            check(f"{action['verb']}.{name} keeps its default",
                  register.check_params(alone, {}) == {name: spec["default"]})

check("the shipped types declare true-or-false parameters", graded > 0)

print(f"\n{len(FAILURES)} failure(s), {graded} parameter(s) graded")
sys.exit(1 if FAILURES else 0)
