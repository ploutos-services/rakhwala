"""The Wall Connector's wire kind, `wire: http-tesla` — open JSON on port 80, no credential
. A state read is two requests (vitals and lifetime); the identity read one
(version). Nothing is held."""
import sys
import typing

import wire_http

if typing.TYPE_CHECKING:
    import wire


KIND = "http-tesla"
SHAPE = "http"

TIMEOUTS = {'read': 30}
EXCHANGES = {'read': 2}
SIGN_IN_EXCHANGES = 0
SESSION_LOST = None
VOLATILES = ()


def new(recorder: 'wire.Recorder | None' = None) -> 'wire_http.HttpWire':
    return wire_http.HttpWire(sys.modules[__name__], recorder)
