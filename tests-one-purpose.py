#!/usr/bin/env python3
"""No file over 500 lines, no function over 80, no block written twice, no name that nothing uses (tests-fixtures/purpose.py).
What is still wrong stands in tests-one-purpose.json, which may only get shorter.

    python3 tests-one-purpose.py
"""
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "tests-fixtures"))

import purpose

# Used, and not by a line of this program.
ELSEWHERE = {
    "ThreadingServer": "a home's own door may take several requests at a time",
    "required_here": "a home's own check asks whether an input is needed on this server",
    "drill": "a person tries the path of the alerts with it",
    "pin": "a test says which entry it stands in for",
}
sys.exit(purpose.main(ROOT, purpose.read(ROOT / "tests-one-purpose.json"), ELSEWHERE))
