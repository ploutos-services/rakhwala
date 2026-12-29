#!/usr/bin/env python3
"""No change adds a fault that ruff counts, or a mark that hides one (tests-fixtures/faults.py).

    python3 tests-faults.py            compare with faults.json
    python3 tests-faults.py --write    save the counts, after they fell
"""
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "tests-fixtures"))

import faults

sys.exit(faults.main(ROOT, sys.argv[1:]))
