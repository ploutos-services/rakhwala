"""This application's log lines reach a handler, or the wiring says it did not.

uvicorn configures logging for its own loggers and leaves the root logger without a handler, so a
logger this application creates resolves to nothing and `logging` drops the record. **The logging
module's failure mode is silence**, so nothing anywhere says so — and a unit test asserting
`log.info` was CALLED passes all the same.

So this grades the property itself: a record written by this application's loggers arrives at a
handler. Nothing here touches the network.

    python3 tests-app-logging.py
"""

import logging
import pathlib
import sys

sys.path.insert(0, "api")

import main

FAILURES = []


def check(label, ok, detail=""):
    print(f"  {'ok  ' if ok else 'FAIL'}  {label}" + (f"  — {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(label)


class Capture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.records = []

    def emit(self, record):
        self.records.append(record)


uvicorn_parent = logging.getLogger("uvicorn")
uvicorn_logger = logging.getLogger("uvicorn.error")
saved = [(lg, list(lg.handlers), lg.propagate) for lg in (uvicorn_parent, uvicorn_logger, main.log)]

try:
    # ── nothing anywhere up the chain ────────────────────────────────────────────────
    # This is the state the wiring must report rather than return quietly from, leaving
    # the application mute.
    uvicorn_parent.handlers, uvicorn_logger.handlers = [], []
    check("with no handler anywhere up the chain the wiring REFUSES rather than pretending",
          main.attach_app_logging() is False)

    # ── THE ARRANGEMENT UVICORN ACTUALLY USES ─────────────────────────────────────────
    # uvicorn's own LOGGING_CONFIG gives:
    #
    #     uvicorn         handlers=1  propagate=False   <- the handler lives HERE
    #     uvicorn.error   handlers=0  propagate=True
    #
    # so a wiring that asks `uvicorn.error` alone for a handler finds none.
    cap = Capture()
    uvicorn_parent.handlers, uvicorn_parent.propagate = [cap], False
    uvicorn_logger.handlers, uvicorn_logger.propagate = [], True
    check("the handler is found on the PARENT, which is where uvicorn really puts it",
          main.attach_app_logging() is True,
          "uvicorn.error owns nothing and propagates")

    cap.records.clear()
    main.log.info("a line from the application itself")
    check("a record from the app's own logger REACHES a handler", len(cap.records) == 1,
          f"{len(cap.records)} record(s)")

    # ── the child logger, which is what the actuator's rail line uses ────────────────
    # main.py logs through 'rakhwala.actuator'. Attaching only 'rakhwala' is correct ONLY
    # if children still arrive.
    cap.records.clear()
    logging.getLogger("rakhwala.actuator").info("actuator/info %s by %s", "ADMITTED", "certificate")
    check("a CHILD logger's record arrives too (rakhwala.actuator)", len(cap.records) == 1,
          f"{len(cap.records)} record(s)")
    if cap.records:
        msg = cap.records[0].getMessage()
        check("and it carries the rail name", "certificate" in msg, msg)
        # A NAME, NEVER A VALUE. The rail is the whole payload; a credential or a certificate's
        # subject in a log line would be a leak.
        check("and nothing else — no credential rides along",
              "CN=" not in msg and len(msg) < 80, msg)

    cap.records.clear()
    main.log.debug("below the level")
    check("DEBUG is not carried — INFO is the floor the wiring sets", len(cap.records) == 0)

    # ── AND AGAINST UVICORN'S OWN CONFIG ─────────────────────────────────────────────
    # Every check above rests on a typed fixture. This one applies uvicorn's real
    # LOGGING_CONFIG — the same dict the server applies at startup — and then asks whether this
    # application can be heard, so a future uvicorn that moves its handler fails here.
    import logging.config

    from uvicorn.config import LOGGING_CONFIG
    logging.config.dictConfig(LOGGING_CONFIG)
    check("under uvicorn's OWN logging config the wiring attaches",
          main.attach_app_logging() is True,
          "the library's config, not a fixture")
    real = Capture()
    main.log.handlers = list(main.log.handlers) + [real]
    # THE RAIL NAME HERE IS SYNTHETIC AND SAYS SO: a line naming a real rail would be
    # indistinguishable, in a CI log, from the door actually admitting a caller. The assertion is
    # about the WIRING carrying a record, so the text is free, and it is a string no door
    # produces.
    logging.getLogger("rakhwala.actuator").info(
        "actuator/info %s by %s", "ADMITTED", "test-fixture-not-a-real-rail")
    check("and a rail line written under it arrives", len(real.records) == 1,
          f"{len(real.records)} record(s)")

    # ── the actuator route logs the rail at all, graded from the source ──────────────
    src = pathlib.Path("api/main.py").read_text()
    check("the actuator route's policy logs its rail",
          "actuator/info %s by %s" in pathlib.Path("api/who_may.py").read_text())
    check("and the wiring is called at startup, not at import",
          "attach_app_logging()" in src.split("@app.on_event(\"startup\")")[1][:900])
finally:
    for lg, handlers, propagate in saved:
        lg.handlers, lg.propagate = handlers, propagate

if FAILURES:
    print(f"\n{len(FAILURES)} FAILED: " + ", ".join(FAILURES))
    sys.exit(1)
print("\nall checks passed")
