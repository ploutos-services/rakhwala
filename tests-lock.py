#!/usr/bin/env python3
"""What is installed is what we asked for, each package by its version and its digests (requirements.txt, made by pip-compile).

    python3 tests-lock.py
"""
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "tests-fixtures"))

from lock_check import faults

FAILED = []


def check(what, ok, got=""):
    print(("ok    " if ok else "FAIL  ") + what + ("" if ok else f"   got {got}"))
    if not ok:
        FAILED.append(what)


D = "    --hash=sha256:" + "0" * 64
GOOD = f"a-b==1.0 \\\n{D}\n    # via -r x.in\nc==2 \\\n{D} \\\n{D}\n"
check("a list that holds what is asked is fine", faults("A_b==1.0  # why\n# c\n-c other.txt\n", GOOD) == [], faults("A_b==1.0\n", GOOD))
check("another version is a fault", faults("a-b==1.1\n", GOOD) != [])
check("a package that is not in it is", faults("d==1\n", GOOD) != [])
check("a package with no digest is", faults("", "c==2\n") == ["c has no digest"])
check("a line that is no package is", faults("", GOOD + "git+https://x\n") != [])
check("a package asked for with no version is", faults("a-b\n", GOOD) != [])
check("another version than the list below is", faults("", GOOD, f"c==3 \\\n{D}\n") != [])

api = (ROOT / "api/requirements.txt").read_text()
got = faults((ROOT / "api/requirements.in").read_text(), api)
check("api/requirements.txt holds what api/requirements.in asks for", got == [], got)
got = faults((ROOT / "requirements-tests.in").read_text(), (ROOT / "requirements-tests.txt").read_text(), api)
check("requirements-tests.txt holds what its .in asks for, on top of the api's", got == [], got)
image = re.findall(r"^FROM (\S+)", (ROOT / "Dockerfile").read_text(), re.MULTILINE)
check("the container's image is named by its digest", bool(image) and all(re.search(r"@sha256:[0-9a-f]{64}$", i) for i in image), image)

print(f"\n{len(FAILED)} failed" if FAILED else "\nall checks pass")
sys.exit(1 if FAILED else 0)
