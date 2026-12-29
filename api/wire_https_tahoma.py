"""The TaHoma wire kind, `wire: https-tahoma` — the gateway's local API on port 8443 under a
hand-made bearer. The gateway's certificate is its own, so it is known by the one the
home keeps (own_certificate.py); the token is the reach's credential, substituted wherever it
appears. The session is the bearer, held; a 401 or 403 is the kind's lost session."""
import sys
import typing

import wire_http

if typing.TYPE_CHECKING:
    import wire


KIND = "https-tahoma"
SHAPE = "http"

TIMEOUTS = {'read': 30, 'write': 30, 'members': 15}
EXCHANGES = {'read': 0, 'write': 1, 'members': 1}
SIGN_IN_EXCHANGES = 0
SESSION_LOST = "the gateway's 401 or 403: the hand-made token was refused"
VOLATILES = ()
OWN_CERTIFICATE = True


def new(recorder: 'wire.Recorder | None' = None) -> typing.Any:
    return wire_http.HttpWire(sys.modules[__name__], recorder)
