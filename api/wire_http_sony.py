"""The Sony BRAVIA wire kind, `wire: http-sony` — Sony IP control on port 80, the set's pre-shared key in
`X-Auth-PSK`. A read is five requests at most (power, identity,
network, and on an awake set its audio and its content); a write two at most (the set's remote codes, its apps
or its devices and then the command, or a setting and its read-back) or one (power off). Nothing is held."""
import sys
import typing

import wire_http

if typing.TYPE_CHECKING:
    import wire


KIND = "http-sony"
SHAPE = "http"

TIMEOUTS = {'read': 15, 'write': 15}
EXCHANGES = {'read': 5, 'write': 2}
SIGN_IN_EXCHANGES = 0
SESSION_LOST = None
VOLATILES = ()


def new(recorder: 'wire.Recorder | None' = None) -> typing.Any:
    return wire_http.HttpWire(sys.modules[__name__], recorder)
