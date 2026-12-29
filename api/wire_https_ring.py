"""The Ring wire kind, `wire: https-ring` — api.ring.com under an OAuth bearer whose refresh token
rotates. THE PREPARER IS `requests`: Cloudflare answers the standard
library's client 403 (error 1010) on fingerprint alone, so this kind names the other preparer.
HELD: the session is the bearer. Ring's 401 is the lost session; its 403 is a client block —
unanswered, and the session is kept."""
import sys
import typing

import wire_http

if typing.TYPE_CHECKING:
    import wire


KIND = "https-ring"
SHAPE = "http"

TIMEOUTS = {'sign-in': 30, 'read': 30, 'write': 30}
# A WRITE IS TWO EXCHANGES AT TWO CLASSES: the listing that finds the device and its kind
# at the read class's timeout, and the PUT, POST or PATCH at the write class's.
EXCHANGES = {'read': 1, 'write': {'read': 1, 'write': 1}}
SIGN_IN_EXCHANGES = 1
SESSION_LOST = "the cloud's 401 alone: its 403 is a client block, unanswered"
VOLATILES = ()
PREPARER = "requests"
# The vendor's own mobile client id and user agent, public in every open-source client: constants
# of the kind, not credentials.
CLIENT_ID = "ring_official_android"
USER_AGENT = "android:com.ringapp"
CONSTANTS = ("CLIENT_ID", "USER_AGENT")


def new(recorder: 'wire.Recorder | None' = None) -> 'wire_http.HttpWire':
    return wire_http.HttpWire(sys.modules[__name__], recorder)
