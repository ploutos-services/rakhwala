"""Every refusal name the door raises, declared once.

ONE LIST, AND EVERY REFUSAL NAME IS DRAWN FROM IT, WITH ITS MARK. The door refuses with the register's own
reasons and the ones this design adds; a wire's verdict carries its own cost as the name
(`session-lost`, `locked-out`, `token-refused`, `token-wait`, `sign-in-floor`). The logic's retry
table (logic/memory.py) classes each name — `never`, `on-change` or `clock` — over this
list, and the suite grades the two against each other both ways and fails on a refusal raised
with a name outside it (in the private suite).

THE LOGIC MAY IMPORT IT. It is imported by api/ledger.py, the logic's one `api/` import, so 7.9's
scan admits it as one of "the modules it imports"; it imports nothing itself.
"""

# THE MARK OF EACH NAME: whether it may follow a command that was sent. The command ledger keeps a row for
# one that was, and none for one that this program refused. A refusal that a driver makes itself, after the
# door has called it and before it sends, has a name that is NEVER.
SENT, NEVER = "sent", "never"

NAMES = {
    # the register's own (refusals.Refused)
    "ambiguous": NEVER,
    "bad-parameter": NEVER,
    "confirmation-required": NEVER,
    "credential-lost": NEVER,
    "device-declined": SENT,
    "driver-cannot": NEVER,
    "family-lost": NEVER,
    "inventory-only": NEVER,
    "missing-param": NEVER,
    "no-address": NEVER,
    "no-device-named": NEVER,
    "no-such-device": NEVER,
    "no-such-driver": NEVER,
    "no-such-param": NEVER,
    "no-such-route": NEVER,
    "no-such-type": NEVER,
    "no-such-verb": NEVER,
    "not-carried": NEVER,
    "not-controllable": NEVER,
    "not-implemented-route": NEVER,
    "out-of-range": NEVER,
    "read-only-type": NEVER,
    "unknown-precondition": NEVER,
    "unreachable": SENT,
    "warming": NEVER,
    # this design's
    "not-owner": NEVER,
    "wrong-world": NEVER,
    "not-admitted": NEVER,
    "stale-precondition": NEVER,
    "precondition-unmet": NEVER,
    "busy": NEVER,
    "deadline": NEVER,
    # a wire's verdict, carried as the name
    "session-lost": SENT,
    "locked-out": SENT,
    "token-refused": SENT,
    "token-wait": NEVER,
    "sign-in-floor": NEVER,
    # the tuya wire's failed connect: nothing was sent
    "connect-failed": NEVER,
}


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
