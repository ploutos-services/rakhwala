"""The SmartThings wire kind, `wire: https-smartthings` — api.smartthings.com under an OAuth
bearer whose refresh token rotates. HELD: the session is the bearer;
the refresh's `Basic` header is built here from the raw client pair the driver hands, never by
the driver. A 401 or 403 is the kind's lost session."""
import sys
import typing

import wire_http

if typing.TYPE_CHECKING:
    import wire


KIND = "https-smartthings"
SHAPE = "http"

TIMEOUTS = {'sign-in': 30, 'read': 30}
EXCHANGES = {'read': 1}
SIGN_IN_EXCHANGES = 1
SESSION_LOST = "the cloud's 401 or 403: the bearer was refused"
VOLATILES = ()


def new(recorder: 'wire.Recorder | None' = None) -> 'wire_http.HttpWire':
    return wire_http.HttpWire(sys.modules[__name__], recorder)
