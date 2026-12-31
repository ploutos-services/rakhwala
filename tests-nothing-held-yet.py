#!/usr/bin/env python3
"""In the first second after a start the store's rows are not held yet. Every read answers then: with what it
has, or with 503 and the reason. None crashes.

    python3 tests-nothing-held-yet.py
"""
import asyncio
import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent
sys.path[:0] = [str(ROOT), str(ROOT / "api")]
os.environ["RAKHWALA_READS"] = "watch"
import door_app
import main
import register_store

WRONG = []
NAMES_THE_STORE = ("/v1/register", "/v1/register/devices", "/v1/register/partial",
                   "/v1/register/device_types", "/v1/register/drivers", "/v1/register/knowledge")


def check(what, ok, detail=""):
    print(f"{'ok  ' if ok else 'FAIL'}  {what}" + (f"  — {detail}" if detail and not ok else ""))
    if not ok:
        WRONG.append(what)


async def asked(path):
    """(status, body) of one GET, or (what it raised, "")."""
    said = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        said.append(message)
    where = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET", "scheme": "http",
             "path": path, "raw_path": path.encode(), "query_string": b"", "headers": [(b"host", b"rakhwala.example")],
             "client": ("127.0.0.1", 1), "server": ("127.0.0.1", 2)}
    raised, = await asyncio.gather(main.app(where, receive, send), return_exceptions=True)
    if raised is not None:
        return type(raised).__name__, ""
    return said[0]["status"], b"".join(m.get("body", b"") for m in said[1:]).decode()


check("nothing is held", register_store._held.rows is None)
every_read = [r.path for r in main.app.routes
              if "GET" in (getattr(r, "methods", None) or ()) and "{" not in r.path
              and {door_app.ANYONE, door_app.READER} & set(getattr(r, "dependencies", None) or ())]
check("the reads are found", "/v1/register/devices" in every_read and len(every_read) > 10, every_read)
for path in every_read:
    status, body = asyncio.run(asked(path))
    check(f"{path} answers", status in (200, 503), status)
    if path in NAMES_THE_STORE:
        check(f"{path} says which store is not there yet", status == 503 and "the register store" in body, (status, body[:200]))

print(f"\n{len(WRONG)} failed: {WRONG}" if WRONG else "\nall checks pass")
sys.exit(1 if WRONG else 0)
