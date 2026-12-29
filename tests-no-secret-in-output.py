#!/usr/bin/env python3
"""NOTHING THIS PROCESS WRITES MAY CARRY A CREDENTIAL — INCLUDING WHAT A LIBRARY WROTE.

The guard is at the output rather than at the call sites. The vendor's websocket client logs
`Unexpected WebSocket error` with the exception attached, and aiohttp's ConnectionTimeoutError names
the host it could not reach. For alarm.com that host is a wss:// URL whose query string carries the
session AUTH TOKEN, so a credential reaches this application's journal by way of a library, on a
path no review of rakhwala's own format strings would find — and a list of call sites to fix would
be stale by the next library. The guard is on the two file objects everything ends up in.

WHAT IS GRADED HERE
    the real shape          a journal line, redacted, with the KEY still visible
    print()                 rakhwala's own `session failed ({e})` shape
    a library's logging     the lastResort handler writes to stderr, so it passes the guard
    the negative control    ordinary output is untouched, character for character
    it cannot throw         odd input returns something rather than taking output with it

    python3 tests-no-secret-in-output.py
"""

import io
import logging
import sys

sys.path.insert(0, ".")

import rakhwala
import redact

FAILURES = []


def check(label, ok, detail=""):
    print(f"{'ok  ' if ok else 'FAIL'}  {label}" + (f"  — {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(label)


# A JOURNAL LINE — ITS SHAPE, WITH A MADE-UP VALUE: a long URL-escaped blob in an `auth=` query
# parameter, with a harmless parameter after it to prove the guard stops at the separator.
FAKE = ("Zm9yZ2VkLXRva2VuLWZvci1hLXRlc3Q%2BNOT-A-REAL-CREDENTIAL%2BZm9yZ2VkLXRva2Vu"
        "LWZvci1hLXRlc3QtMDAwMDAwMDAwMDAwMDAwMDAwMA")
REAL = ("aiohttp.client_exceptions.ConnectionTimeoutError: Connection timeout to host "
        f"wss://webskt.alarm.com:8443/?auth={FAKE}&ver=A")
SECRET = FAKE

out = rakhwala.redact_secrets(REAL)
check("the token is gone from the journal's own line", SECRET not in out, out[-80:])
check("and the KEY survives, so a reader still knows an auth parameter was there",
      "auth=<redacted>" in out, out[-80:])
check("everything that was not the secret is still readable",
      "Connection timeout to host" in out and "wss://webskt.alarm.com:8443" in out
      and "ver=A" in out, out)

# EVERY KEY IN THE LIST, so adding one to SECRET_QUERY_KEYS cannot be a dead entry. The
# sample value is long: the floor is deliberate (see _SECRET_MIN) and a short sample would
# grade the length rule rather than the key list.
LONG = "abcdefgh12345678ijklmnop"
for key in redact.SECRET_QUERY_KEYS:
    line = f"GET /x?{key}={LONG} HTTP/1.1"
    got = rakhwala.redact_secrets(line)
    check(f"{key}= is redacted", LONG not in got and f"{key}=<redacted>" in got, got)

# AND THE ONE THAT IS DELIBERATELY ABSENT. `key=` is the register's own identifier — a
# device address, not a credential — and redacting it would empty the most useful field in this
# application's output. This arm fails if somebody adds it.
check("bare key= is NOT in the list, because it names a device here",
      "key" not in redact.SECRET_QUERY_KEYS
      and rakhwala.redact_secrets("key=mac:aa:bb:cc:dd:ee") == "key=mac:aa:bb:cc:dd:ee",
      rakhwala.redact_secrets("key=mac:aa:bb:cc:dd:ee"))

# THE NEGATIVE CONTROL, and it is the arm that matters most: a guard that eats ordinary
# output is worse than the leak, because then nobody can read anything.
PLAIN = ("listening on 2 device(s): Panel, Back Door\n"
         "        websocket running\n"
         "register-store: 5 set(s) read in 33.9s — slow table(s): haDevice 7.0s\n"
         "GET /v1/register 200 in 0.088s   key=mac:aa:bb   ver=A   count=122")
check("ordinary output passes through character for character",
      rakhwala.redact_secrets(PLAIN) == PLAIN, rakhwala.redact_secrets(PLAIN))

# A SHORT VALUE IS NOT A CREDENTIAL. `key=mac:aa` above and `code=200` are the shapes this
# application prints all day; redacting them would train a reader to ignore the word.
check("a short value is left alone, so the estate's own code= keeps working",
      rakhwala.redact_secrets("code=200 rc=0 count=122") == "code=200 rc=0 count=122",
      rakhwala.redact_secrets("code=200 rc=0 count=122"))

# ── the guard is actually installed on the streams ───────────────────────────────────────────
real_out, real_err = sys.stdout, sys.stderr
buf_out, buf_err = io.StringIO(), io.StringIO()
sys.stdout, sys.stderr = buf_out, buf_err
try:
    rakhwala.guard_output()
    print(f"        session failed (ConnectionTimeoutError: {REAL})")
    # A LIBRARY'S OWN LOGGING: no handler is configured in this process either, so logging's
    # lastResort handler writes to stderr — the same stream the guard wraps.
    logging.getLogger("pyalarmdotcomajax.websockets.client").error(
        "Unexpected WebSocket error: %s", REAL)
    printed, logged = buf_out.getvalue(), buf_err.getvalue()
finally:
    sys.stdout, sys.stderr = real_out, real_err

check("print() through the guard carries no token",
      SECRET not in printed and "auth=<redacted>" in printed, printed[-90:])
check("and a library's logging carries none either",
      SECRET not in logged and "auth=<redacted>" in logged, logged[-90:])
check("the library's own words are still there to read",
      "Unexpected WebSocket error" in logged, logged[:80])

# IT MUST NOT BE ABLE TO THROW. A guard on every write that raises on one odd input takes
# the whole output with it, which is a worse outage than the leak it prevents.
for odd in (None, "", "auth=", "auth", "=" * 5000, "auth=" + chr(0) * 20):
    rakhwala.redact_secrets(odd)      # an error here ends this file red
check("redact_secrets survives empty, None and malformed input", True)
HUE = "a1B2-" * 8
check("a key in a path is redacted, and the rest of the path is not",
      rakhwala.redact_secrets(f"http://192.0.2.1/api/{HUE}/lights gave 500") == "http://192.0.2.1/api/<redacted>/lights gave 500")
WORDS = "/api/1/vitals /api/v2/alerts /core/api/data/x /web/api/troubleConditions/y"
check("a word in a path is not", rakhwala.redact_secrets(WORDS) == WORDS)

# ── AND NOT TOO MUCH OF IT ───────────────────────────────────────────────────────────────────
#
# The alarm.com library logs the whole aiohttp stack every time its push server drops the socket,
# which it does every few minutes by design. A log nobody can read is the same defect as no log: an
# outage is invisible inside that noise.
import time as _t

buf = io.StringIO()
real_err = sys.stderr
sys.stderr = buf
try:
    logging.getLogger().handlers[:] = []
    rakhwala.quiet_repeats(seconds=1)
    log = logging.getLogger("pyalarmdotcomajax.websockets.client")
    for _ in range(50):
        log.error("Unexpected WebSocket error: %s", "connection timeout")
    burst = len([l for l in buf.getvalue().splitlines() if l.strip()])
    _t.sleep(1.1)
    log.error("Unexpected WebSocket error: %s", "connection timeout")
    after = buf.getvalue()
finally:
    sys.stderr = real_err

check("fifty identical vendor errors print ONCE, not fifty times", burst == 1, f"{burst} line(s)")
check("and the next one past the window says how many were suppressed",
      "suppressed since" in after, after[-120:])

# THE NEGATIVE CONTROL: a DIFFERENT message must never be swallowed by a noisy neighbour.
# It is read from the SAME buffer: a StreamHandler binds to the stream it was built with, so
# swapping sys.stderr afterwards would prove nothing about the filter.
logging.getLogger("pyalarmdotcomajax.websockets.client").error("a different failure entirely")
check("a different message is printed immediately, not collapsed into the last one",
      "a different failure entirely" in buf.getvalue(), buf.getvalue()[-160:])

print()
if FAILURES:
    print(f"FAILED: {len(FAILURES)} — " + ", ".join(FAILURES))
    sys.exit(1)
print(f"all {len(redact.SECRET_QUERY_KEYS) + 13} checks passed — no credential leaves this "
      f"process, nothing is repeated into the journal, and ordinary output is untouched")
