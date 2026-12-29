"""The LG ThinQ Connect wire kind, `wire: https-thinq` — api-aic.lgthinq.com under the account's personal
access token as the bearer (api/thinq.py, after LG's pythinqconnect). A read is one request; a write
the machine's profile and the control. Nothing is held: the token does not rotate. Every request
carries a fresh `x-message-id`, so the recording key leaves it out."""
import sys
import typing

import wire_http

if typing.TYPE_CHECKING:
    import wire


KIND = "https-thinq"
SHAPE = "http"

TIMEOUTS = {'read': 15, 'write': 15}
EXCHANGES = {'read': 1, 'write': 2}
SIGN_IN_EXCHANGES = 0
SESSION_LOST = None
VOLATILES = ()
KEY_EXCLUDED_HEADERS = ("x-message-id",)


def new(recorder: 'wire.Recorder | None' = None) -> typing.Any:
    return wire_http.HttpWire(sys.modules[__name__], recorder)
