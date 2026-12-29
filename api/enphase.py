"""The Enphase IQ Gateway — its route, its mint, its members.

WHERE IT IS, AND WHO IT IS, ARE THE REGISTER'S. The gateway is a register row with a route of
its own — driver `http-enphase`, reach such as `lan:<home>:enphase`, an address,
`auth_env` the account label — so its address is that route's, never a need of its own.
Its serial is the register's `things` row for the gateway: the mint
posts that serial and no other, and `/info.xml` is graded against it — a box answering with a
different serial is refused by name, never minted for.

ONE WIRE KIND, TWO HOSTS ON ONE REACH. The gateway itself over HTTPS with the bearer (it
refuses port 80, seen at software D8.3.5433), and Entrez, the mint's cloud host:
a login for a session cookie, then its token page for a token bound to the gateway's serial. The
token is what the session holds; a gateway 401 is a re-mint, never a dark gateway.

ON ITS KIND'S WIRE. One client on the reach, `wire_http_enphase`,
handed in: this module imports no network client. The forced re-mint on a 401 is the wire's arm,
under the bound every token kind keeps — one mint per refused token, a refused mint or a refused
Entrez login the reach's red for an hour. The cache carries the token, the mint time, the bypass
mark and the wait's start in one write, as every other kind's does; the token's clock is
that recorded mint time, never the cache's mtime. The serial is graded before every mint.

THE MEMBERS ARE THE CTs. `/ivp/meters` names each meter's measurement type, and
`/ivp/meters/readings` carries each channel's power, voltage, power factor and counters. A CT is
keyed `enphase:<eid>:<channel>` — the meter's own electronic id and its fixed channel number,
counted before an unused channel is skipped, so a disconnected CT never renumbers its neighbours.
"""
import base64
import datetime
import json
import os
import pathlib
import re
import time
import typing

import refusals
import seam
import web_address
import wire

import fault_log

if typing.TYPE_CHECKING:
    import wire_http_enphase

went_on_logger = fault_log.went_on_logger


# THE MINT IS ENTREZ'S OWN PAGES: its login sets a session cookie, and its token page answers the
# owner's token for a serial. Enlighten's JSON route (login.json, then entrez's /tokens) answered
# 502 on its token step while this route answered a token the gateway accepted.
LOGIN_URL = "https://entrez.enphaseenergy.com/login"
TOKEN_URL = "https://entrez.enphaseenergy.com/entrez_tokens"   # a URL, not a value — pragma: allowlist secret
TOKEN_AGE_SECONDS = 86400 * 7   # a duration — pragma: allowlist secret

# THE GATEWAY ROW'S `tz` IS READ AGAIN FIFTEEN MINUTES AFTER ITS LAST /home.json ATTEMPT, answered
# or not, and on every cycle while none is held or the held one is past its age.
TZ_REREAD_SECONDS = 900

CT_FIELDS = ("W", "V", "pf", "whDlvd", "whRcvd")


class NotConfigured(Exception):
    """A value this read needs is not handed to the process, named."""


class WrongGateway(wire.WireFailure):
    """The box answering /info.xml carries another serial: the reach's red by name, no mint."""

    cost = "wrong-gateway"


class LoginRefused(Exception):
    """Entrez refused the login, or its token page answered no token for this gateway."""


def base(address: str, path: str = "") -> str:
    """HTTPS unless the route's address names a scheme of its own."""
    if not address:
        raise NotConfigured("the Enphase gateway's route carries no address")
    scheme, named, rest = address.partition("://")
    return web_address.url(scheme, rest, path) if named else web_address.url("https", address, path)


def info_serial(w: 'wire_http_enphase.EnphaseWire', address: str, cls: str = "read") -> str | None:
    """The serial the box at `address` answers with on /info.xml — no auth."""
    a = w.send(cls, "GET", base(address, "/info.xml"))
    if a.status >= 400:
        raise wire.Unanswered(f"the Enphase gateway at {address} answered {a.status} on "
                              f"/info.xml")
    m = re.search(r"<sn>\s*([0-9A-Za-z]+)\s*</sn>", a.text())
    return m.group(1) if m else None


def grade(w: 'wire_http_enphase.EnphaseWire', address: str, serial: str) -> str:
    """Refuse a gateway whose /info.xml serial is not the register's, by name."""
    seen = info_serial(w, address, "sign-in")
    if seen != serial:
        raise WrongGateway(f"the box at {address} answers serial {seen!r} and the register's "
                           f"gateway is {serial!r} — the mint posts the register's serial alone")
    return seen


def _state(cache: str) -> typing.Any:
    """The cache as one JSON document — token, mint time, bypass mark, wait's start — or {} where
    there is none or it is not one (a cache holding the bare token is minted past once)."""
    try:
        got = json.loads(pathlib.Path(cache).read_text())
    except (OSError, ValueError):   # no cache yet, or none that can be read: a new token is made
        return {}
    return got if isinstance(got, dict) else {}


def _write(path: str | pathlib.Path, text: str) -> None:
    """Atomic and 0600 at creation, the same shape as the api/ token caches."""
    path = pathlib.Path(path)
    tmp = path.with_suffix(path.suffix + ".new")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(text)
    os.replace(tmp, path)


def mint(w: 'wire_http_enphase.EnphaseWire', address: str, user: str, password: str, serial: str, cache: str | None,
         cause: str | None = None) -> str:
    """A gateway token bound to the register's `serial`, under the bound. Returns the token
    and sets the wire's bearer and clock. A first sign-in serves the cache while its recorded mint
    time is younger than a week; after a lost session it mints past the cache, once per refused
    token."""
    if not serial:
        raise NotConfigured("the register's things row for the Enphase gateway carries no "
                            "serial, and the mint posts no serial the register does not hold")
    if not cache:
        raise NotConfigured("ENPHASE_TOKEN_CACHE is not set — where the reach's token is cached")
    now = time.time()
    st = _state(cache)
    wire.token_gate(st, "Enphase")
    plan = wire.token_plan(st, cause, now)
    if plan == "red":
        _write(cache, json.dumps(dict(st, wait_from=now)))
        raise wire.TokenRefused("Enphase: the token a forced mint returned was refused before any "
                                "read answered with it — red, and nothing is sent on the reach "
                                "for an hour", now + wire.TOKEN_WAIT_SECONDS)
    minted = st.get("mint_time")
    if (plan == "serve" and st.get("token") and minted
            and now - float(minted) < TOKEN_AGE_SECONDS):
        tok = st["token"]
        w.secrets.add(tok, "{token}")
        w.bearer, w.minted_at = tok, float(minted)
        if st.get("bypass"):
            w.on_answered = lambda: _clear_bypass(cache, tok)
        return tok
    if not (user and password):
        raise NotConfigured("ENPHASE_USER / ENPHASE_PASSWORD are not set — the Enlighten "
                            "account that mints the gateway's token")
    grade(w, address, serial)
    w.secrets.add(user, "{user}")
    w.secrets.add(password, "{password}")
    try:
        _login(w, user, password)
        tok = _token(w, serial)
    except LoginRefused as e:
        _write(cache, json.dumps(dict(st, wait_from=now)))
        raise wire.TokenRefused(f"Enphase: {e} — red, and nothing is sent on the reach for an "
                                f"hour", now + wire.TOKEN_WAIT_SECONDS) from e
    w.secrets.add(tok, "{token}")
    # ONE WRITE: the token, its mint time, the bypass mark and the wait's start together, so a
    # restart neither spends a refresh nor shortens the hour.
    _write(cache, json.dumps({"token": tok, "mint_time": now, "bypass": plan == "refresh",
                              "wait_from": None}))
    w.bearer, w.minted_at = tok, now
    if plan == "refresh":
        # THE MARK CLEARS AT THE FIRST READ ANSWERED WITH THE TOKEN.
        w.on_answered = lambda: _clear_bypass(cache, tok)
    return tok


def _clear_bypass(cache: str, tok: str) -> None:
    st = _state(cache)
    if st.get("bypass") and st.get("token") == tok:
        _write(cache, json.dumps(dict(st, bypass=False)))


def _login(w: 'wire_http_enphase.EnphaseWire', user: str, password: str) -> None:
    """THE ENTREZ LOGIN: the session is the `SESSION` cookie it sets on the wire's jar. A refused
    login answers 200 with its login page again, naming the refusal."""
    a = w.send("sign-in", "POST", LOGIN_URL, form={"username": user, "password": password})
    if a.status >= 500:
        raise wire.Unanswered(f"Entrez's login answered {a.status}")
    if a.status >= 400 or "Wrong username or password" in a.text():
        raise LoginRefused(f"Entrez login refused ({a.status})")


def _token(w: 'wire_http_enphase.EnphaseWire', serial: str) -> typing.Any:
    """THE TOKEN PAGE: the token is the one JWT in its `<textarea>`, graded by its claims — the
    audience is the gateway's serial, or it is no token for this gateway. A request with no session
    is sent back to the login page, which carries no textarea."""
    a = w.send("sign-in", "POST", TOKEN_URL, form={"serialNum": serial})
    if a.status >= 500:
        raise wire.Unanswered(f"the token page answered {a.status}")
    m = re.search(r"<textarea[^>]*>\s*([A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+)\s*</textarea>",
                  a.text())
    if a.status >= 400 or not m:
        raise LoginRefused(f"the token page answered no token ({a.status})")
    tok = m.group(1)
    if _audience(tok) != str(serial):
        raise LoginRefused("the token page answered a token for another gateway")
    return tok


def _audience(tok: str) -> str | None:
    try:
        part = tok.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))).get("aud")
    except (ValueError, IndexError, AttributeError):   # no audience can be read: the caller mints anew
        return None


def members(w: 'wire_http_enphase.EnphaseWire', address: str) -> list[dict[str, typing.Any]]:
    """Every live CT the gateway reports: key, eid, channel, measurement type and its reading —
    the members read's two requests, on the reach's one client."""
    cfg = {m["eid"]: m for m in w.get("members", base(address, "/ivp/meters")).json(
        "/ivp/meters")}
    out = []
    for m in w.get("members", base(address, "/ivp/meters/readings")).json("/ivp/meters/readings"):
        c = cfg.get(m.get("eid"))
        if not c:
            continue
        for i, ch in enumerate(m.get("channels") or [], 1):
            if ch.get("voltage") == 0 and ch.get("actEnergyDlvd") == 0:
                continue
            out.append({"key": f"enphase:{m['eid']}:{i}", "eid": m["eid"], "channel": i,
                        "type": c.get("measurementType"),
                        "W": ch.get("activePower"), "V": ch.get("voltage"),
                        "pf": ch.get("pwrFactor"), "whDlvd": ch.get("actEnergyDlvd"),
                        "whRcvd": ch.get("actEnergyRcvd")})
    return out


def reading_of(members_value: dict[str, list[dict[str, typing.Any]]], key: str) -> dict[str, float] | None:
    """A CT's reading, from the members answer: every CT — held, fresh, or by driver — is
    served from it, and the cycle sends no per-CT request. None when the gateway reports no such
    live CT."""
    hit = next((m for m in (members_value or {}).get("cts") or [] if m.get("key") == key), None)
    return None if hit is None else {k: hit[k] for k in CT_FIELDS}


def gateway(w: 'wire_http_enphase.EnphaseWire', address: str) -> dict[str, str]:
    """The gateway row's own read: `tz` from /home.json, one request at the `gateway` class's
    thirty seconds."""
    return {"tz": offset(w.get("gateway", base(address, "/home.json")).json("/home.json"))}


def offset(home: dict[str, str], now_utc: datetime.datetime | None = None) -> str:
    """The site's UTC offset as text (`-0400`), from /home.json: its zone by name, else its own
    wall clock rounded to a quarter hour. Refuses with no zone and no clock, an unreadable
    clock, or an offset past fourteen hours — the host's clock is never the answer."""
    tz, date_s, time_s = home.get("timezone"), home.get("current_date"), home.get("current_time")
    if tz:
        try:
            import zoneinfo
            return datetime.datetime.now(zoneinfo.ZoneInfo(tz)).strftime("%z")
        except Exception:   # a legacy alias; the clock answers
            went_on_logger.exception("enphase: offset")
    if not (date_s and time_s):
        raise wire.Unanswered("the gateway reported neither a resolvable timezone nor its own clock")
    try:
        local = datetime.datetime.strptime(f"{date_s} {time_s}", "%m/%d/%Y %H:%M")
    except ValueError as e:
        raise wire.Unanswered(f"the gateway's clock came back as {date_s!r} {time_s!r}") from e
    utc = (now_utc or datetime.datetime.now(datetime.UTC)).replace(tzinfo=None)
    minutes = round((local - utc).total_seconds() / 60 / 15) * 15
    if abs(minutes) > 14 * 60:
        raise wire.Unanswered(f"the gateway's clock is {minutes} minutes from UTC, which is no "
                              f"offset")
    sign = "-" if minutes < 0 else "+"
    return f"{sign}{abs(minutes) // 60:02d}{abs(minutes) % 60:02d}"


def arm(verb: str, address: str, values: dict[str, typing.Any], **_: object) -> tuple[int, dict[str, typing.Any]]:
    """The Enphase IQ Gateway, on its kind's wire: the members read (the CTs),
    the gateway row's own read (`tz` from /home.json), its identity, and a CT's read — which IS one
    members read, served from its answer."""
    held = values.get("session")
    try:
        w = held if held is not None else sign_in(values)
        if verb == "members":
            return 200, {"cts": members(w, address)}
        if verb == "gateway":
            return 200, gateway(w, address)
        if verb == "identity":
            seen = info_serial(w, address)
            return 200, {"serial": seen, "model": None, "firmware": None,
                         "source": f"GET {address}/info.xml"}
        if verb == "read":
            got = reading_of({"cts": members(w, address)},
                                     f"enphase:{values['gateway_id']}")
            if got is None:
                return 0, {"why": f"the gateway reports no live CT {values['gateway_id']}"}
            return 200, got
        raise refusals.Refused("driver-cannot",
                               f"the http-enphase driver has no wire call for {verb!r}: it reads")
    except NotConfigured as e:
        raise refusals.NotConfigured(str(e)) from e
    except wire.WireFailure as e:
        raise seam._refuse(e) from e


def sign_in(values: dict[str, typing.Any]) -> 'wire_http_enphase.EnphaseWire':
    """The reach's one Enphase client: the mint under the bound, and the wire's re-login arm — a
    gateway 401 re-mints with the cache bypassed, once per refused token."""
    w = seam.wire_for("http-enphase")
    asked = (values["address"], values["user"], values["password"], values["serial"],
            values.get("cache"))
    mint(w, *asked, cause=values.get("cause"))
    w.relogin = lambda: mint(w, *asked, cause="session-lost")
    return w
