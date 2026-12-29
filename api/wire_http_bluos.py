"""The BluOS wire kind, `wire: http-bluos` — the players' XML API on port 11000, no credential.
One request per exchange; nothing is held. Every read and write has 30 s."""
import sys
import typing

import wire_http

if typing.TYPE_CHECKING:
    import wire


KIND = "http-bluos"
SHAPE = "http"

TIMEOUTS = {'read': 30, 'write': 30}
EXCHANGES = {'read': 1, 'write': 1}
SIGN_IN_EXCHANGES = 0
SESSION_LOST = None
VOLATILES = ()


def new(recorder: 'wire.Recorder | None' = None) -> 'wire_http.HttpWire':
    return wire_http.HttpWire(sys.modules[__name__], recorder)
