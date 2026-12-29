"""The Miele third-party cloud wire kind, `wire: https-miele` — api.mcs3.miele.com under an OAuth
bearer whose refresh token rotates. HELD: the session is the
bearer. A write is two exchanges — the `/actions` read at the read class's timeout and the PUT at
the write class's — and the wire returns a write's status and body, 5xx and 4xx included, raising
nothing on it; 401 and 403 are the kind's lost session."""
import sys
import typing

import wire_http

if typing.TYPE_CHECKING:
    import wire


KIND = "https-miele"
SHAPE = "http"

TIMEOUTS = {'sign-in': 30, 'read': 30, 'write': 30}
# A WRITE IS TWO EXCHANGES AT TWO CLASSES: its `/actions` read at the read class's timeout
# and its PUT at the write class's.
EXCHANGES = {"read": 1, "write": {"read": 1, "write": 1}}
SIGN_IN_EXCHANGES = 1
SESSION_LOST = "the cloud's 401 or 403: the bearer was refused"
VOLATILES = ()


def new(recorder: 'wire.Recorder | None' = None) -> 'wire_http.HttpWire':
    return wire_http.HttpWire(sys.modules[__name__], recorder)
