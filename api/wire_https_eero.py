"""The eero cloud wire kind, `wire: https-eero` — api-user.e2ro.com with the account's session token in
the cookie `s`. A read is one request; a restart a read of the unit and
the POST; a pause one read of the unit, the PUT and at most three read-backs. Nothing is held: the token does not rotate."""
import sys
import typing

import wire_http

if typing.TYPE_CHECKING:
    import wire


KIND = "https-eero"
SHAPE = "http"

TIMEOUTS = {'read': 20, 'write': 20}
EXCHANGES = {'read': 1, 'write': 5}
SIGN_IN_EXCHANGES = 0
SESSION_LOST = None
VOLATILES = ()


def new(recorder: 'wire.Recorder | None' = None) -> typing.Any:
    return wire_http.HttpWire(sys.modules[__name__], recorder)
