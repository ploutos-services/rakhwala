"""The GE SmartHQ wire kind, `wire: https-smarthq` — brillion's HTML sign-in flow and its JSON API
. THE PREPARER IS `requests`, which the proven flow rode; the sign-in
reads `Location` with redirects off. HELD: the session is the bearer and the cookie jar. A read is
one listing and one ERD read per appliance; a 401 or 403 is the kind's lost session."""
import sys
import typing

import wire_http

import homes

if typing.TYPE_CHECKING:
    import wire


KIND = "https-smarthq"
SHAPE = "http"

TIMEOUTS = {'sign-in': 45, 'read': 45, 'write': 45}
# A WRITE IS UP TO THREE EXCHANGES AT TWO CLASSES: the listing (the account's userId), the ERD read
# a cook takes for remote-enable and the set-point range, then the ERD POST.
EXCHANGES = {'read': 2, 'write': {'read': 2, 'write': 1}}
SIGN_IN_EXCHANGES = 5
SESSION_LOST = "the cloud's 401 or 403: the bearer was refused"
VOLATILES = ()
PREPARER = "requests"
SESSION_COOKIES = (("abgea_region", "us-east-1", "accounts.brillion.geappliances.com", "/"),)
# GE's own mobile client: the vendor's, so a home's settings supply it. A constant of the kind.
CLIENT_ID = homes.app("smarthq", "client_id")
CLIENT_SECRET = homes.app("smarthq", "client_secret")
REDIRECT_URI = homes.app("smarthq", "redirect_uri")
CONSTANTS = ("CLIENT_ID", "CLIENT_SECRET", "REDIRECT_URI")


def new(recorder: 'wire.Recorder | None' = None) -> 'wire_http.HttpWire':
    return wire_http.HttpWire(sys.modules[__name__], recorder)
