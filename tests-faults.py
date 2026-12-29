#!/usr/bin/env python3
"""The code has no fault that ruff counts, and no mark that hides one (tests-fixtures/faults.py).

    python3 tests-faults.py
"""
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "tests-fixtures"))

import faults

sys.exit(faults.main(ROOT))
