"""The mynexia.com wire kind, `wire: https-nexia` — the phone app's mobile API. HELD: the sign-in's `mobile_id` and `api_key` are headers the driver sets on the
session, which is this wire. A listing is the session request and one per house; the house count
is the reach's last held listing's, served on the health body. The sign-in floor is
none; a 401 or 403 is the kind's lost session."""
import sys
import typing

import wire_http

if typing.TYPE_CHECKING:
    import wire


KIND = "https-nexia"
SHAPE = "http"

TIMEOUTS = {'sign-in': 30, 'read': 30, 'write': 30}
EXCHANGES = {'read': 2, 'write': 1}
SIGN_IN_EXCHANGES = 1
SESSION_LOST = "the cloud's 401 or 403: the held session's api key was refused"
VOLATILES = ()
# A READ AND A WRITE ARE THE ACCOUNT LISTING: the session request and one per house,
# the house count the reach's last listing's; a write's POST beside its listing. Before the
# reach's first listing its ceiling is absent.
LISTS = True


def new(recorder: 'wire.Recorder | None' = None) -> 'wire_http.HttpWire':
    return wire_http.HttpWire(sys.modules[__name__], recorder)
