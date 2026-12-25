"""Every refusal name the door raises, declared once.

ONE TUPLE, AND EVERY REFUSAL NAME IS DRAWN FROM IT. The door refuses with the register's own
reasons and the ones this design adds; a wire's verdict carries its own cost as the name
(`session-lost`, `locked-out`, `token-refused`, `token-wait`, `sign-in-floor`). The logic's retry
table (logic/memory.py) classes each name — `never`, `on-change` or `clock` — over this
tuple, and the suite grades the two against each other both ways and fails on a refusal raised
with a name outside it (tests-refusals.py).

THE LOGIC MAY IMPORT IT. It is imported by api/ledger.py, the logic's one `api/` import, so 7.9's
scan admits it as one of "the modules it imports"; it imports nothing itself.
"""

NAMES = (
    # the register's own (register.Refused)
    "ambiguous",
    "bad-parameter",
    "confirmation-required",
    "credential-lost",
    "device-declined",
    "driver-cannot",
    "family-lost",
    "inventory-only",
    "missing-param",
    "no-address",
    "no-device-named",
    "no-such-device",
    "no-such-driver",
    "no-such-param",
    "no-such-route",
    "no-such-type",
    "no-such-verb",
    "not-carried",
    "not-controllable",
    "not-implemented-route",
    "out-of-range",
    "read-only-type",
    "unknown-precondition",
    "unreachable",
    "warming",
    # this design's
    "not-owner",
    "wrong-world",
    "not-admitted",
    "stale-precondition",
    "precondition-unmet",
    "busy",
    "deadline",
    # a wire's verdict, carried as the name
    "session-lost",
    "locked-out",
    "token-refused",
    "token-wait",
    "sign-in-floor",
    # the tuya wire's failed connect: nothing was sent
    "connect-failed",
)
