#!/usr/bin/env python3
"""The doors hold's probe.

The api calls one door, khajana's, so its outbound-door probe is khajana's own health: one request
an attempt, no key presented.

  * the probe reads the health, one request an attempt, with no key and no certificate
  * a store that is not well, does not answer, or has no address is a row saying so — never an
    exception
  * no request leaves the owner's process for a door this program does not serve or speak to: every
    `/v1/<name>` path in a string of api/ is one of the names listed here
"""
import ast
import os
import pathlib
import re
import sys

REPO = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(REPO / "api"))
import actuator  # noqa: E402

failures = []


def check(name, ok, detail=""):
    print(f"{'ok  ' if ok else 'FAIL'}  {name}" + (f"  — {detail}" if detail and not ok else ""))
    if not ok:
        failures.append(name)


sys.path.insert(0, str(REPO / "tests-fixtures"))
import khajana_stub  # noqa: E402

os.environ.pop("KHAJANA_URL", None)
row = actuator._probe_store()
check("no KHAJANA_URL is a row saying so, never an exception",
      row["ok"] is False and "KHAJANA_URL" in row["detail"], str(row))

store = khajana_stub.Khajana().env()
got = actuator._probe_rows(8, None)
check("the probe reads khajana's health, one request an attempt",
      got[0]["ok"] is True and [r["path"] for r in store.requests] == ["/v1/health"], str(got))
check("with no key", store.requests[0]["role"] is None, str(store.requests))
store.away = True
row = actuator._probe_store()
check("a store that is not well is a row carrying its reasons",
      row["ok"] is False and "the database is not reached" in row["detail"], str(row))
store.stop()
row = actuator._probe_store()
check("a store that does not answer is a row with the reason on it",
      row["ok"] is False and row["door"] == "khajana" and "URLError" in row["detail"], str(row))

# ── NO MODULE OF THE OWNER'S PROCESS SENDS TO A DOOR THAT IS NOT LISTED ───────────────────────
# Every string constant in api/ that is not a docstring is a candidate request path. Comments are
# not strings.
KNOWN = {"act", "attention", "devices", "estate", "grid", "recording", "register", "state",  # its own
         "clashed", "get", "health", "kinds", "save",                                        # khajana's
         "appliance", "users"}                                                               # vendors'
hits = []
for f in sorted((REPO / "api").glob("*.py")):
    tree = ast.parse(f.read_text())
    docs = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            body = getattr(node, "body", [])
            if body and isinstance(body[0], ast.Expr) and isinstance(
                    getattr(body[0], "value", None), ast.Constant):
                docs.add(id(body[0].value))
    for node in ast.walk(tree):
        if (isinstance(node, ast.Constant) and isinstance(node.value, str)
                and id(node) not in docs
                and set(re.findall(r"/v1/([^/?\s\"'`{]*)", node.value)) - KNOWN):
            hits.append(f"{f.name}:{node.lineno}")
check("no request leaves the owner's process for another application's door — every /v1/ path in "
      "api/ is a listed one", hits == [], ", ".join(hits))

print()
if failures:
    print(f"FAILED: {len(failures)} — " + ", ".join(failures))
    sys.exit(1)
print("all checks passed")
