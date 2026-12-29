"""The Rinnai Control-R wire kind, `wire: https-rinnai` — Cognito's SRP sign-in, Rinnai's AppSync GraphQL
for the read and its shadow door for a write (api/rinnai.py, after aiorinnai). HELD: the session is the
id token as the bearer, with its expiry; the reach signs in again an hour on. A 401 or 403 from either
door is the kind's lost session."""
import sys
import typing

import wire_http

if typing.TYPE_CHECKING:
    import wire


KIND = "https-rinnai"
SHAPE = "http"

TIMEOUTS = {'sign-in': 30, 'read': 30, 'write': 30}
# A read is getDevice; a write is getDevice for the thing name, then the shadow PATCH.
EXCHANGES = {'read': 1, 'write': 2}
# InitiateAuth and RespondToAuthChallenge.
SIGN_IN_EXCHANGES = 2
SESSION_LOST = "a 401 or 403 from the GraphQL or shadow door: the held id token was refused"
VOLATILES = ()


def new(recorder: 'wire.Recorder | None' = None) -> typing.Any:
    return wire_http.HttpWire(sys.modules[__name__], recorder)
