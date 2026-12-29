#!/usr/bin/env python3
"""mypy finds nothing in the program, and no mark hides a fault from it (tests-fixtures/typed.py).

    python3 tests-types.py
"""
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "tests-fixtures"))

import typed

sys.exit(typed.main(ROOT, untyped=1613))
