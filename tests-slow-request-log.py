#!/usr/bin/env python3
"""A request that never finishes must still leave a line.

uvicorn writes a request's log line when the RESPONSE is written, so a door that hangs logs
nothing at all: the gap in the log and an idle process look identical.

So the middleware announces a request that is STILL RUNNING at the threshold, and again
when it finishes. This grades both halves plus the negative — a fast request must stay
quiet, or every line in the journal becomes noise and the slow one hides in it.

It builds its own tiny app with the same middleware rather than importing api.main, which
would need the whole application's environment. The middleware is the unit under test.

    python3 tests-slow-request-log.py
"""

import asyncio
import logging
import sys
import time

sys.path.insert(0, "api")

import fastapi  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import main as app_main  # noqa: E402

FAILURES = []


def check(label, got, want):
    if got == want:
        print(f"  ok    {label}")
    else:
        print(f"  FAIL  {label}\n          got  {got!r}\n          want {want!r}")
        FAILURES.append(label)


class Collect(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines = []

    def emit(self, record):
        self.lines.append(record.getMessage())


# The real middleware function, bound to a throwaway app. THRESHOLD LOWERED so the test
# takes a second rather than six; the code under test is the same function.
app_main.SLOW_REQUEST_SECONDS = 0.3
app = fastapi.FastAPI()
app.middleware("http")(app_main._time_requests)


@app.get("/fast")
def fast():
    return {"ok": True}


@app.get("/slow")
def slow():
    time.sleep(0.9)
    return {"ok": True}


@app.get("/hangs")
async def hangs():
    # Never returns within the client's patience — the shape of the outage.
    await asyncio.sleep(4)


handler = Collect()
log = logging.getLogger("rakhwala")
log.addHandler(handler)
log.setLevel(logging.INFO)

client = TestClient(app)

print("a fast request says NOTHING")
handler.lines.clear()
client.get("/fast")
check("no line for a fast door", handler.lines, [])

print("a slow request is announced while running AND when it finishes")
handler.lines.clear()
client.get("/slow")
running = [x for x in handler.lines if "still running" in x and "/slow" in x]
finished = [x for x in handler.lines if "finished in" in x and "/slow" in x]
check("the 'still running' line names the door", len(running), 1)
check("the 'finished' line names the door", len(finished), 1)
check("and it carries the elapsed time", "0." in finished[0] or "1." in finished[0], True)

print("a request STILL IN FLIGHT is already named — the line does not wait for the response")
# This is the whole point: during the outage the journal must say something WHILE the door
# is hung, not afterwards. So the request is left running and the journal read mid-flight.
handler.lines.clear()
import threading  # noqa: E402
flight = threading.Thread(target=lambda: client.get("/hangs"), daemon=True)
flight.start()
time.sleep(0.8)                                    # past the threshold, far short of the handler
mid_running = [x for x in handler.lines if "still running" in x and "/hangs" in x]
mid_done = [x for x in handler.lines if "finished in" in x and "/hangs" in x]
check("the hang is named while it is still hanging", len(mid_running), 1)
check("and nothing claims it finished yet", mid_done, [])

if FAILURES:
    print(f"\n{len(FAILURES)} FAILED: " + ", ".join(FAILURES))
    sys.exit(1)
print("\nall checks passed")
