"""The Enphase IQ Gateway wire kind, `wire: http-enphase` — a solar gateway over HTTPS and the
two Enlighten cloud hosts of its mint.

ONE KIND, THREE HOSTS ON ONE REACH. The gateway itself under the bearer, and the two cloud hosts
of the mint: a login for a session id, then an exchange for a token bound to the gateway's
serial. The gateway's certificate is issued by Enphase's own authority to its serial, so no trust
store holds it: it is known by the one the home keeps (own_certificate.py), and the serial is graded too. The cloud hosts' certificates are verified. A gateway 401 is the kind's re-login arm — a re-mint, never a dark gateway.
"""
import collections.abc
import sys
import time
import typing

import wire
import wire_http

KIND = "http-enphase"
SHAPE = "http"
OWN_CERTIFICATE = True
# The mint sends the account's password to these: they are known by the usual authorities.
VENDOR_HOSTS = ("entrez.enphaseenergy.com", "enlighten.enphaseenergy.com")

# TIMEOUTS PER VERB CLASS, the numbers in force: the mint's two cloud calls at 30 s, the
# members read at the gateway's 20 s, and the `gateway` read — one /home.json — at thirty seconds
# above the 3–14 s the door measures.
TIMEOUTS = {"sign-in": 30, "read": 20, "members": 20, "gateway": 30}
# A CT's read is the members read's two requests; the members read two (/ivp/meters and its
# readings); the gateway read one /home.json; the mint three — the serial graded on /info.xml,
# Entrez's login, then its token page.
EXCHANGES = {"read": 2, "members": 2, "gateway": 1}
SIGN_IN_EXCHANGES = 3
# A 401 re-mints and SENDS THE READ ONCE MORE: the login term carries that read.
RELOGIN_RESEND = True
SESSION_LOST = "the gateway's 401 met again after the re-mint the wire's arm sent"
VOLATILES = ()


class EnphaseWire(wire_http.HttpWire):
    """The reach's one client: its bearer, and the re-login arm — a gateway 401 is a re-mint with
    the cache bypassed, then the read once more. `relogin` is installed by the owner's
    sign-in arm, which carries the mint's credentials."""

    def __init__(self, recorder: 'wire.Recorder | None' = None) -> None:
        super().__init__(sys.modules[__name__], recorder)
        self.relogin: collections.abc.Callable[..., typing.Any] | None = None
        self.minted_at: float | None = None            # the token's clock: its recorded mint time

    def expired(self) -> bool:
        return self.minted_at is not None and time.time() - self.minted_at >= TOKEN_AGE_SECONDS

    def get(self, cls: str, url: str) -> 'wire.Answer':
        a = self.send(cls, "GET", url)
        if a.status == 401 and self.relogin is not None:
            self.relogin()
            a = self.send(cls, "GET", url)
            if a.status == 401:
                raise wire.SessionLost(f"{self.safe(url)} refused the token minted for it (401) "
                                       f"— the session is lost")
        elif a.status == 401:
            raise wire.SessionLost(f"{self.safe(url)} refused the token (401)")
        if a.status >= 400:
            raise wire.Unanswered(f"{self.safe(url)} answered {a.status}")
        return a


# A token is minted again once it is a week old, by its recorded mint time.
TOKEN_AGE_SECONDS = 86400 * 7   # a duration — pragma: allowlist secret


def new(recorder: 'wire.Recorder | None' = None) -> 'EnphaseWire':
    return EnphaseWire(recorder)
