#!/usr/bin/env python3
"""Runs every tests-*.py, each a program of its own, some at a time, and says which failed.

    python3 run-tests.py              all of them
    python3 run-tests.py act hue      those whose name has one of these words
"""
import concurrent.futures
import os
import pathlib
import subprocess
import sys
import typing

ROOT = pathlib.Path(__file__).resolve().parent


def run(path: typing.Any) -> tuple[str, int, str] | tuple[typing.Any, str, str]:
    env = {k: v for k, v in os.environ.items() if k not in ("ALERTS_API_URL", "ALERT_IDENTITY_DIR")}
    try:
        p = subprocess.run([sys.executable, path.name], cwd=ROOT, env=env, capture_output=True, text=True, timeout=180, check=False)
        return path.name, p.returncode, p.stdout + p.stderr
    except subprocess.TimeoutExpired:
        return path.name, "no end after 180 s", ""


files = [p for p in sorted(ROOT.glob("tests-*.py")) if not sys.argv[1:] or any(w in p.name for w in sys.argv[1:])]
with concurrent.futures.ThreadPoolExecutor(min(8, os.cpu_count() or 2)) as pool:
    red = [r for r in pool.map(run, files) if r[1] != 0]
for name, rc, said in red:
    print(f"\n== {name}: {rc}\n" + "\n".join([l for l in said.splitlines() if "FAIL" in l][:20] or said.splitlines()[-8:]))
print(f"{len(files) - len(red)} of {len(files)} pass")
sys.exit(1 if red or not files else 0)
