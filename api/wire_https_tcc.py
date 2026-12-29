"""The Total Connect Comfort wire kind, `wire: https-tcc` — the thermostats' portal.

HELD: the session is the portal's cookie jar, on this wire. The portal answers 200 for most things
and says what happened by where it lands, so this kind reads the landing, and the re-login arm is
the wire's own:

    a response whose final path is the sign-in page   the re-login signal: sign in once and send
                                                       the read once more — met again, the session
                                                       is lost; a write is never sent again
    a `TooManyAttempts` landing                       locked out
    a non-JSON answer on any other path               unanswered, no login (the portal's error
                                                       pages included)

THE SIGN-IN FLOOR. At least SIGN_IN_FLOOR_SECONDS between two login POSTs on the account, whatever
the first answered: its stamp is this module's per account, the owner's file, so a dropped session
does not reset it. The owner is the account's one holder, so no cross-process lock shares the
floor. A read that would sign in inside the floor
is unanswered `sign-in-floor` — never a login and never the session lost. `LockedOut` stops the arm
whatever the floor.

THE KEPT LANDING. Apart from the recording's keys, the wire keeps the final path and time of the
last non-JSON answer to a request it sent other than the login POST — a read or a write — and no
later answer overwrites it but another such landing. The owner serves it on its health body.

The sign-in form's fixed `timeOffset` is a body value, off the key.
"""
import hashlib
import json
import os
import sys
import tempfile
import time
import typing
import urllib.parse

import wire
import wire_http

KIND = "https-tcc"
SHAPE = "http"
BASE = "https://mytotalconnectcomfort.com"   # NOT www: that name's certificate is served by a
# host it is not valid for

# TIMEOUTS PER VERB CLASS, the numbers in force: every request the client sent waited 45 s.
TIMEOUTS = {"sign-in": 45, "read": 45, "write": 45}
# A read that meets the sign-in page signs in once and is SENT ONCE MORE: the login term carries
# that read.
RELOGIN_RESEND = True
# A read is one `raw`; a write is one POST; a sign-in is one login POST.
EXCHANGES = {"read": 1, "write": 1}
SIGN_IN_EXCHANGES = 1
# THE SIGN-IN FLOOR: thirty minutes, given and not measured, since measuring
# the portal's lockout re-creates it.
SIGN_IN_FLOOR_SECONDS = 1800
# THE RE-LOGIN SIGNAL: the sign-in page's path — the page whose form the login posts — matched on
# the path alone, a trailing slash and the query ignored.
SIGN_IN_PATH = "/portal"
ERROR_PATH = "/portal/Error/"
SESSION_LOST = "the sign-in page met again on the re-send after a re-login"
# The `_` counter on a read is volatile.
VOLATILES = ("_",)
HEADERS = {"X-Requested-With": "XMLHttpRequest", "Accept": "*/*",
           "User-Agent": "rakhwala"}
AUTH_COOKIE = ".ASPXAUTH_TRUEHOME"

# THE KEPT LANDING, per account, in this process: {"path", "at"} or absent.
LANDINGS: dict = {}


class SignInFloor(wire.Unanswered):
    """A read that would sign in inside the floor: unanswered, named, never a login."""

    cost = "sign-in-floor"

    def __init__(self, message: str, until: float) -> None:
        super().__init__(message)
        self.until = until


def _account(user: str | None) -> str:
    return hashlib.sha256((user or "").encode()).hexdigest()[:12]


def stamp_path(user: str | None) -> str:
    """The floor's stamp, per account — the owner's file. It lies beside the heartbeats, where a restart leaves it:
    a service's /tmp may be its own and new at each start, and the floor would be gone with it."""
    folder = (os.environ.get("RAKHWALA_VERDICT_DIR") or "").strip() or tempfile.gettempdir()
    return os.path.join(folder, f"rakhwala-tcc-login.{_account(user)}.stamp")


def last_login(user: str | None) -> float | None:
    try:
        with open(stamp_path(user)) as fh:
            return float(fh.read().strip() or 0)
    except (OSError, ValueError):   # no sign-in is on record
        return None


def floor_until(user: str | None) -> float | None:
    """The end of the floor on this account, or None when a sign-in may go now."""
    last = last_login(user)
    if last is None:
        return None
    end = last + SIGN_IN_FLOOR_SECONDS
    return end if time.time() < end else None


def is_sign_in_page(url: str) -> bool:
    return urllib.parse.urlparse(url or "").path.rstrip("/") == SIGN_IN_PATH


def asks_sign_in(a: 'wire.Answer') -> bool:
    """The portal's re-login signal: a landing on the sign-in page, or a 401 — its answer to an
    XHR it will not serve unsigned."""
    return a.status == 401 or is_sign_in_page(a.url)


def is_json(a: 'wire.Answer') -> bool:
    ctype = (a.headers.get("content-type") or "").split(";")[0].strip()
    return ctype == "application/json"


class TccWire(wire_http.HttpWire):
    """The portal's session: its cookie jar, its re-login arm, and the kept landing."""

    def __init__(self, recorder: 'wire.Recorder | None' = None) -> None:
        super().__init__(sys.modules[__name__], recorder)
        self.headers = dict(HEADERS)
        self.user: str | None = None
        self.password: str | None = None

    def credentials(self, user: str, password: str) -> None:
        self.user = user
        self.password = password   # an argument, not a value — pragma: allowlist secret
        self.secrets.add(user, "{user}")
        self.secrets.add(password, "{password}")

    # ── one exchange, with the arm ─────────────────────────────────────────────────────────────
    def exchange(self, cls: str, method: str, url: str, json_body: dict[str, typing.Any] | None = None,
                 data: bytes | None = None, ctype: str = "application/json") -> typing.Any:
        """One request at `cls`'s timeout. A read that lands on the sign-in page signs in once
        (outside the floor) and is sent once more; a write is never sent again. Returns the
        parsed JSON, or None for an empty JSON answer.

        THE PORTAL ASKS AN UNSIGNED XHR TO SIGN IN WITH A 401, not a redirect: measured,
        `CheckDataSession` answers 401 text/html with
        `Location: /portal/Home/Index?ReturnUrl=…`. So a 401 is the sign-in page here; otherwise a
        read that meets it is named "answered no data" and never signs in.
        Every exchange says `Content-Type: application/json`."""
        a = self._send(cls, method, url, json_body, data, ctype)
        if is_json(a):
            return json.loads(a.body) if a.body else None
        self._keep(a)
        if "TooManyAttempts" in a.path:
            raise wire.LockedOut(f"{self.safe(url)} landed on {a.path}: the account is locked "
                                 f"out by the portal — not a credential problem, and not "
                                 f"retryable")
        if not asks_sign_in(a):
            raise wire.Unanswered(f"{self.safe(url)} answered no data: it landed on {a.path}")
        if cls != "read":
            raise wire.SessionLost(f"{self.safe(url)} landed on the sign-in page — a write is "
                                   f"never sent again; the session is lost")
        self.login()
        a = self._send(cls, method, url, json_body, data, ctype)
        if is_json(a):
            return json.loads(a.body) if a.body else None
        self._keep(a)
        if "TooManyAttempts" in a.path:
            raise wire.LockedOut(f"{self.safe(url)} landed on {a.path} after a sign-in: locked out")
        if asks_sign_in(a):
            raise wire.SessionLost(f"{self.safe(url)} landed on the sign-in page again after a "
                                   f"sign-in — the session is lost")
        raise wire.Unanswered(f"{self.safe(url)} answered no data: it landed on {a.path}")

    def _send(self, cls: str, method: str, url: str, json_body: dict[str, typing.Any] | None, data: typing.Any,
              ctype: str) -> 'wire.Answer':
        headers = {"Content-Type": ctype} if ctype else None
        return self.send(cls, method, url, json=json_body, data=data, headers=headers)

    def _keep(self, a: 'wire.Answer') -> None:
        """THE KEPT LANDING: the last non-JSON landing of a request other than the login POST."""
        got = {"path": a.path, "status": a.status,
               "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
        LANDINGS[_account(self.user)] = got

    # ── the sign-in, under the floor ───────────────────────────────────────────────────────────
    def login(self) -> None:
        """One login POST, the credentials in the body, under the floor. Its clock starts at
        every POST, whatever it answered."""
        until = floor_until(self.user)
        if until is not None:
            raise SignInFloor(
                f"tcc: a sign-in inside the floor — the last login POST on this account "
                f"was under {SIGN_IN_FLOOR_SECONDS // 60} minutes ago; none is sent until "
                f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(until))}", until)
        with open(stamp_path(self.user), "w") as fh:
            fh.write(str(time.time()))
        body = urllib.parse.urlencode({"timeOffset": "240", "UserName": self.user,
                                       "Password": self.password,
                                       "RememberMe": "false"}).encode()
        a = self.send("sign-in", "POST", BASE + "/portal", data=body,
                      headers={"Content-Type": "application/x-www-form-urlencoded"})
        if "TooManyAttempts" in a.path:
            raise wire.LockedOut(
                "tcc:login  the account is LOCKED OUT by the portal (landed on "
                "/portal/Error/TooManyAttempts) — the credential is not the problem and rotating "
                "it will not help. Wait for the lockout to clear and stop calling this door "
                "meanwhile.")
        if not any(c.name == AUTH_COOKIE for c in self.jar):
            raise wire.Unanswered("tcc:login  no auth cookie — the portal took the credentials "
                                  "and did not sign us in (it answers 200 either way)")


def landing(user: str) -> dict[str, typing.Any] | None:
    """The kept landing for `user`'s account, named: the constant, an error page, or unknown."""
    got = LANDINGS.get(_account(user))
    if not got:
        return None
    path = got["path"]
    kind = ("sign-in page" if path.rstrip("/") == SIGN_IN_PATH or got.get("status") == 401 else
            "error page" if path.startswith(ERROR_PATH) else "UNKNOWN PATH")
    return dict(got, kind=kind)


def last_landing() -> dict[str, typing.Any] | None:
    """The latest kept landing on any account this process holds, named; None when none."""
    if not LANDINGS:
        return None
    got = max(LANDINGS.values(), key=lambda v: v["at"])
    path = got["path"]
    kind = ("sign-in page" if path.rstrip("/") == SIGN_IN_PATH or got.get("status") == 401 else
            "error page" if path.startswith(ERROR_PATH) else "UNKNOWN PATH")
    return dict(got, kind=kind)


def new(recorder: 'wire.Recorder | None' = None) -> 'TccWire':
    return TccWire(recorder)
