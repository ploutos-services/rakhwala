"""Every refusal name the door raises, declared once.

ONE TUPLE, AND EVERY REFUSAL NAME IS DRAWN FROM IT. The door refuses with the register's own
reasons and the ones this design adds; a wire's verdict carries its own cost as the name
(`session-lost`, `locked-out`, `token-refused`, `token-wait`, `sign-in-floor`). The logic's retry
table (logic/memory.py) classes each name — `never`, `on-change` or `clock` — over this
tuple, and the suite grades the two against each other both ways and fails on a refusal raised
with a name outside it (in the private suite).

THE LOGIC MAY IMPORT IT. It is imported by api/ledger.py, the logic's one `api/` import, so 7.9's
scan admits it as one of "the modules it imports"; it imports nothing itself.
"""

NAMES = (
    # the register's own (refusals.Refused)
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


class NotConfigured(Exception):
    """A prerequisite is missing, named. Never a bare failure."""


class Unreachable(Exception):
    cost: str | None = None              # the wire's verdict, and how long a refused token holds
    until: float | None = None

    """A source that should answer did not. Named, and never silently emptied."""


class NotOurs(Unreachable):
    """A reach this server does not own, so no members reading is held for it."""


class Refused(Exception):
    """An action the register will not attempt, with the reason it names.

    Every refusal here is derived from the register, never from a guess: not
    controllable, inventory-only, no such verb, a param out of range. The caller gets
    the reason, so 'it did not work' is never the answer.
    """

    def __init__(self, reason: str, detail: str) -> None:
        self.reason = reason
        self.detail = detail
        self.cost: str | None = None          # a wire's verdict, where one was the reason
        self.until: float | None = None
        super().__init__(f"{reason}: {detail}")
