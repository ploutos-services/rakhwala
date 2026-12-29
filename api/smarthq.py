"""The GE SmartHQ / brillion wire: the Monogram oven.

THE WRITES: cook mode and set point (`set_cook`), off (`oven_off`) and the cavity light
(`set_light`) are each one ERD write,
`POST /v1/appliance/<id>/erd/<code>` with gehomesdk's `appliance#erdListEntry` body. Whether a
command is sent, and by whom, is the caller's decision. A cook is refused here, by name, while
the appliance reads remote control disabled (ERD 0x510A).

TWO TRAPS IN THIS APPLIANCE, both DECLARED in
the device type rather than remembered by whoever reads next:

  * `COOKTOP_STATUS` (ERD 0x5520) can carry a stamp years old on a unit and never
    update. An all-zero value there is NOT evidence the burners are off — the gas burners
    are not reported by the appliance at all. It is surfaced as `unknown`, never as `off`.
  * **Every ERD carries its own timestamp and they diverge by years.** Freshness is per
    value and must never be inferred from the appliance being ONLINE. Each field that can
    go stale is returned with its own `_as_of`.

NO LOCAL ANYTHING. All 200 top TCP ports on the appliance are conn-refused and it answers
no SSDP; the cloud is the only path. That is the hardware's doing rather than a decision.

The account's username and password may be kept as separate secret-store items.
Credentials arrive as env values here; this module never reads the secret store, because an
API process that can read the secret store is a larger door than the one it was built to be.
"""

import json
import typing
import urllib.parse

import refusals
import seam
import web_address
import wire

import fault_log

if typing.TYPE_CHECKING:
    import wire_http


logger = fault_log.logger

LOGIN = "https://accounts.brillion.geappliances.com"
API = "https://api.brillion.geappliances.com"
# GE's own mobile client id, secret and redirect are the KIND'S CONSTANTS (`wire_https_smarthq.py`),
# public in every open-source SmartHQ client and the same for every account.

OVEN_STATE = {
    0: "off", 1: "bake preheat", 2: "conv bake preheat", 3: "conv multi bake preheat",
    4: "conv roast preheat", 5: "bake", 6: "bake two-temp", 7: "conv bake",
    8: "conv bake two-temp", 9: "conv multi bake", 10: "conv multi bake two-temp",
    11: "conv roast", 12: "conv roast 2", 13: "broil low", 14: "broil high",
    15: "conv broil low", 16: "conv broil high", 17: "conv broil crisp",
    18: "warm", 19: "proof", 20: "sabbath", 21: "clean stage 1", 22: "clean stage 2",
    23: "clean cool down", 24: "custom clean stage 2", 25: "steam clean stage 2",
    26: "steam cool down", 27: "delay start",
}

# The one ERD whose value must never be believed. See the module docstring.
COOKTOP_ERD = "0X5520"

# THE COOK-MODE ENCODING (gehomesdk erd/values/oven/erd_oven_cook_mode.py, ErdOvenCookMode, and
# erd/converters/oven/oven_cook_mode_converter.py): ERD 0x5100 is the mode in one byte, then six
# big-endian 16-bit words: set point F, cook time minutes, probe temperature, delay minutes,
# two-temp set point, two-temp time. The register's mode names -> the NOOPTION codes.
COOK_MODE = {"bake": 1, "convection bake": 18, "broil high": 12, "broil low": 11,
             "warm": 15, "proof": 13}

# The modes whose set point the caller gives. The others take no set point: gehomesdk's
# OvenCookSetting sends 0 for a mode built without one, and so does this driver.
COOK_WITH_SET_POINT = ("bake", "convection bake")

COOK_MODE_ERD = "0x5100"

LIGHT_ERD = "0x5111"

REMOTE_ENABLED_ERD = "0X510A"

# ERD 0x5008: the oven's own set-point range, upper word then lower word (gehomesdk
# OvenRangesConverter). One unit publishes 022600AA, 550..170 F.
RANGE_ERD = "0X5008"


class WireError(Exception):
    """The cloud did not answer, or refused."""


class CannotExpress(Exception):
    """An appliance the account does not hold."""


class OutOfRange(Exception):
    """A cook mode or temperature the oven cannot hold: the caller's fault, refused before the
    wire and never clamped."""


class RemoteDisabled(Exception):
    """The oven reads remote control disabled (ERD 0x510A): a cook would be refused at the
    appliance, so it is refused here by name."""


def cook_value(mode: str | None, temperature_f: int | None = None) -> str:
    """The ERD 0x5100 hex string for a cook mode, or WITHOUT A MODE the oven off (all zeros:
    ErdOvenCookMode.NOMODE and no set point)."""
    if mode is None:
        return "00" + "0000" * 6
    if mode not in COOK_MODE:
        raise OutOfRange(f"cook mode {mode!r} is not one this driver sends; it sends "
                         + ", ".join(COOK_MODE))
    if mode in COOK_WITH_SET_POINT:
        if temperature_f is None:
            raise OutOfRange(f"{mode} needs temperature_f")
        temp = int(temperature_f)
    else:
        if temperature_f is not None:
            raise OutOfRange(f"{mode} takes no temperature_f; the oven sets its own")
        temp = 0
    return f"{COOK_MODE[mode]:02x}{temp:04x}" + "0000" * 5


def _skip_mfa(w: typing.Any, etree: typing.Any, loc: str) -> str:
    # THE MFA-ENROLMENT INTERSTITIAL. The page reads as if GE forces MFA enrolment;
    # it does not: the SKIP button posts mfaType='' and this takes it.
    page = w.send("sign-in", "GET", web_address.follow(LOGIN, loc))
    t = etree.HTML(page.text())
    data = {i.attrib["name"]: (i.attrib.get("value") or "")
            for i in t.xpath("//form[@id='addMfaForm']//input")}
    data["mfaType"] = ""
    r = w.send("sign-in", "POST", LOGIN + "/account/active/redirect", form=data,
               redirects=False)
    return r.headers.get("location", "")


def _code(w: typing.Any, loc: str) -> str:
    """The authorization code in the address the sign-in went on to."""
    code = urllib.parse.parse_qs(urllib.parse.urlparse(loc).query).get("code", [None])[0]
    if not code:
        raise WireError(
            f"no authorization code; the sign-in stopped at: "
            f"{w.safe(loc) or '(no redirect)'}. That location is the diagnosis — an "
            f"/add/mfamethod there means the skip did not take, and an empty one means "
            f"g_authenticate did not redirect.")
    w.secrets.add(code, "{code}")
    return code


def _exchange(w: typing.Any, code: str) -> None:
    """The code for the bearer, which the wire then holds."""
    # /oauth2/token, NOT /oauth2/getoken — the latter 400s with "Missing parameters: mdt".
    k = w.kind
    tok = w.send("sign-in", "POST", LOGIN + "/oauth2/token",
                 basic=(k.CLIENT_ID, k.CLIENT_SECRET),
                 form={"code": code, "client_id": k.CLIENT_ID,
                       "client_secret": k.CLIENT_SECRET, "redirect_uri": k.REDIRECT_URI,
                       "grant_type": "authorization_code"}).json("GE's token exchange")
    if "access_token" not in (tok or {}):
        raise WireError(f"the token exchange was refused: {w.secrets(json.dumps(tok))[:200]}")
    w.secrets.add(tok["access_token"], "{access_token}")
    # The same answer carries the refresh token (and may carry an id token). Nothing here
    # sends them, but the recording holds the answer's body, so both are substituted.
    for field in ("refresh_token", "id_token"):
        if tok.get(field):
            w.secrets.add(tok[field], "{" + field + "}")
    w.bearer = tok["access_token"]


def session(w: 'wire_http.HttpWire', user: str, password: str) -> typing.Any:
    """auth -> skip the MFA enrolment -> authorization code -> bearer.

    Three points, each of which breaks the sign-in silently if missed, producing the
    same "no authorization code" a wrong password would:

      * redirects must be OFF and the code read from the **Location header**. Following them
        lands on a page whose URL no longer carries the code.
      * the MFA interstitial's SKIP is a **POST to /account/active/redirect with mfaType=''**,
        built from the hidden inputs of `addMfaForm`. There is no <a> containing the word
        "skip" on that page to follow.
      * the token exchange sends client_id and client_secret **in the body as well as** in
        basic auth.
    """
    # THE SIGN-IN ITSELF ACTUATES. This flow
    # POSTs three times to the vendor: g_authenticate, then /account/active/redirect with
    # mfaType='' to SKIP MFA ENROLMENT, then the token exchange. The middle one changes the
    # account's own state at GE, and an account mutation actuates.
    #
    # It is gated HERE, at the session, rather than at a read: everything downstream needs a
    # bearer, so a process that does not own `cloud:smarthq` cannot reach the oven at all, which
    # is the intended consequence and not a side effect (ownership.py).
    import ownership
    ownership.assert_may_write("smarthq: sign in to the vendor account (POSTs an MFA-enrolment "
                               "skip, which changes the account)")
    try:
        from lxml import etree
    except ImportError as e:
        raise WireError(
            f"{e.name} is not installed on this ground. The oven driver needs lxml — GE's "
            f"sign-in is an HTML form flow, not a JSON endpoint.") from e
    k = w.kind
    w.secrets.add(user, "{user}")
    w.secrets.add(password, "{password}")
    try:
        r = w.send("sign-in", "GET", LOGIN + "/oauth2/auth", query={
            "client_id": k.CLIENT_ID, "response_type": "code",
            "access_type": "offline", "redirect_uri": k.REDIRECT_URI})
        if r.status >= 400:
            raise WireError(f"GE's sign-in page answered {r.status}")
        form = etree.HTML(r.text())
        post = {i.attrib["name"]: i.attrib["value"]
                for i in form.xpath("//form[@id='frmsignin']//input") if i.get("value") is not None}
        post["username"] = user
        post["password"] = password

        r = w.send("sign-in", "POST", LOGIN + "/oauth2/g_authenticate", form=post,
                   redirects=False)
        if r.status == 200 and "Invalid Credentials" in r.text():
            raise WireError(
                "SmartHQ rejected the credentials handed in.")
        loc = r.headers.get("location", "")

        if "add/mfamethod" in loc:
            loc = _skip_mfa(w, etree, loc)
        _exchange(w, _code(w, loc))
        return w
    except (WireError, wire.WireFailure):
        raise
    except Exception as e:
        logger.exception("smarthq: session")
        raise WireError(f"GE's sign-in did not complete: {type(e).__name__}: {e}") from e


def _text(raw: str | None) -> str | None:
    """A length-prefixed hex string, as GE encodes model and serial."""
    if not raw:
        return None
    return bytes.fromhex(raw)[1:1 + int(raw[:2], 16)].decode(errors="replace")


def _get(w: 'wire_http.HttpWire', url: str, what: str) -> dict[str, typing.Any]:
    try:
        a = w.send("read", "GET", url)
    except wire.Unanswered as e:
        raise WireError(f"{what} did not answer: {e}") from e
    if a.status in (401, 403):
        raise wire.SessionLost(f"GE refused the bearer on {what} ({a.status})")
    if a.status >= 400:
        raise WireError(f"{what} answered {a.status}")
    return a.json(what) or {}


def _appliance(w: 'wire_http.HttpWire', appliance_id: str) -> typing.Any:
    """(the appliance's listing item, the account's userId) — one GET of the listing."""
    listing = _get(w, API + "/v1/appliance", "the appliance list")
    items = listing.get("items", [])
    found = next((a for a in items if a.get("applianceId", "").upper()
                  == str(appliance_id).upper()), None)
    if found is None:
        have = ", ".join(a.get("applianceId", "?") for a in items) or "none"
        raise CannotExpress(
            f"this account has no appliance {appliance_id!r}. It has: {have}. The id is the "
            f"appliance's MAC without separators and does not change.")
    return found, listing.get("userId")


def _erds(w: 'wire_http.HttpWire', found: dict[str, typing.Any]) -> dict[str, dict[str, str]]:
    """{ERD code upper-cased: {erd, value, time}} — one GET of the appliance's ERDs."""
    got = _get(w, API + web_address.path("/v1/appliance/{id}/erd", id=found["applianceId"]), "the ERD read")
    try:
        return {i["erd"].upper(): i for i in got["items"]}
    except (KeyError, TypeError, AttributeError) as e:
        raise WireError("the ERD read answered without its items") from e


def read(w: 'wire_http.HttpWire', appliance_id: str) -> dict[str, typing.Any]:
    """One appliance's state, in the fields the register's type declares, on the reach's held
    session (the wire, signed in by `session`): one listing and one ERD read.

    Every value that can age carries its own `_as_of`. Nothing is inferred from `online`.
    """
    found, _ = _appliance(w, appliance_id)
    erds = _erds(w, found)

    def v(code: str) -> str | None:
        return (erds.get(code) or {}).get("value")

    def when(code: str) -> str | None:
        return (erds.get(code) or {}).get("time") or None

    def minutes(code: str) -> int | None:
        """A duration, or None when the appliance means NOT APPLICABLE.

        0xFFFF is GE's sentinel for "no value", and an oven that is off returns it
        for `elapsed`. Read as an integer it is 65,535 minutes —
        forty-five days of cooking — a MAXIMUM standing in for absent. Named here rather than
        left for a reader to disbelieve.
        """
        raw = v(code)
        if not raw:
            return None
        n = int(raw, 16)
        return None if n == 0xFFFF else n

    state_raw = v("0X5101")
    mode_raw, cavity = v("0X5100") or "", v("0X510D")
    return {
        "on": (state_raw is not None and int(state_raw, 16) != 0),
        "state": (OVEN_STATE.get(int(state_raw, 16), f"unknown ({state_raw})")
                  if state_raw else None),
        "state_as_of": when("0X5101"),
        "set_point_f": int(mode_raw[2:6], 16) if len(mode_raw) >= 6 else None,
        "cavity_temp_f": int(cavity, 16) if cavity else None,
        "cavity_as_of": when("0X510D"),
        "elapsed_min": minutes("0X5108"),
        "cook_time_remaining_min": minutes("0X5104"),
        "oven_light": v("0X5111") == "01",
        "remote_enabled": v("0X510A") == "01",
        "sabbath": v("0X0009") == "01",
        # NEVER a boolean, and never `off`. The value is handed back raw beside its age so a
        # reader can see for itself how old it is; the type declares what it means.
        "cooktop": "unknown",
        "cooktop_raw": v(COOKTOP_ERD),
        "cooktop_as_of": when(COOKTOP_ERD),
        "online": found.get("online"),
        "model": _text(v("0X0001")),
    }


# ------------------------------------------------------------------------------ the writes


def _erd_write(w: 'wire_http.HttpWire', found: dict[str, str], user_id: typing.Any, erd: str, value: str) -> tuple[int,
               dict[str, typing.Any]]:
    """One ERD write: gehomesdk's `async_set_erd_value` (clients/websocket_client.py) as the REST
    call its websocket frame tunnels — `POST /v1/appliance/<id>/erd/<code>` with the
    `appliance#erdListEntry` body. The answer carries no state; the door reads back."""
    mac = found["applianceId"]
    body = {"kind": "appliance#erdListEntry", "userId": user_id, "applianceId": mac,
            "erd": erd, "value": value, "ackTimeout": 10, "delay": 0}
    try:
        a = w.send("write", "POST", API + web_address.path("/v1/appliance/{id}/erd/{erd}", id=mac, erd=erd), json=body)
    except wire.Unanswered as e:
        raise WireError(f"the ERD {erd} write did not answer: {e}") from e
    if a.status in (401, 403):
        raise wire.SessionLost(f"GE refused the bearer on the ERD {erd} write ({a.status})")
    if a.status >= 400:
        raise WireError(f"the ERD {erd} write answered {a.status}: {w.secrets(a.text())[:200]}")
    try:
        answer = a.json(f"the ERD {erd} write")
    except wire.Unanswered:
        answer = {"body": w.secrets(a.text())[:200]}    # the status is the verdict
    return a.status, {"erd": erd, "value": value, "answer": answer}


def set_cook(w: 'wire_http.HttpWire', appliance_id: str, mode: str, temperature_f: int | None = None) -> tuple[int, dict[str, typing.Any]]:
    """Start a cook: ERD 0x5100 in gehomesdk's cook-mode encoding. Refused by name, before the
    write, while the oven reads remote control disabled (ERD 0x510A) or for a set point outside
    the oven's own range (ERD 0x5008)."""
    import ownership
    ownership.assert_may_write(f"smarthq: set_cook {mode} on {appliance_id}")
    value = cook_value(mode, temperature_f)
    found, user_id = _appliance(w, appliance_id)
    erds = _erds(w, found)
    enabled = (erds.get(REMOTE_ENABLED_ERD) or {}).get("value")
    if enabled != "01":
        raise RemoteDisabled(
            f"the oven reads remote control disabled (ERD 0x510A = {enabled!r}); the appliance "
            f"refuses a cook until Remote Enable is pressed on its panel")
    span = (erds.get(RANGE_ERD) or {}).get("value") or ""
    if mode in COOK_WITH_SET_POINT and temperature_f is not None and len(span) == 8:
        upper, lower = int(span[:4], 16), int(span[4:], 16)
        if not lower <= int(temperature_f) <= upper:
            raise OutOfRange(f"temperature_f {temperature_f} is outside the oven's own range "
                             f"{lower}..{upper} F (ERD 0x5008)")
    return _erd_write(w, found, user_id, COOK_MODE_ERD, value)


def oven_off(w: 'wire_http.HttpWire', appliance_id: str) -> tuple[int, dict[str, typing.Any]]:
    """Turn the oven off: ERD 0x5100 set to NOMODE, every word zero."""
    import ownership
    ownership.assert_may_write(f"smarthq: oven_off on {appliance_id}")
    found, user_id = _appliance(w, appliance_id)
    return _erd_write(w, found, user_id, COOK_MODE_ERD, cook_value(None))


def set_light(w: 'wire_http.HttpWire', appliance_id: str, on: bool) -> tuple[int, dict[str, typing.Any]]:
    """The cavity light: ERD 0x5111, 01 (gehomesdk ErdOvenLightLevel.HIGH) or 00 (OFF)."""
    import ownership
    ownership.assert_may_write(f"smarthq: set_light {bool(on)} on {appliance_id}")
    found, user_id = _appliance(w, appliance_id)
    return _erd_write(w, found, user_id, LIGHT_ERD, "01" if on else "00")


def arm(verb: str, address: str | None, values: dict[str, typing.Any], **_: object) -> tuple[int, dict[str, typing.Any]]:
    """GE SmartHQ — the Monogram oven; see api/smarthq.py. Each write is one ERD POST whose
    answer carries no state; the door reads back.

    HELD: the session is the wire signed in through GE's form flow; a process that
    holds no reach signs in per call, behind the gate the sign-in carries.
    """
    user, password = values["smarthq"]   # a name, no value — pragma: allowlist secret
    gid = values["gateway_id"]
    if verb not in ("read", "set_cook", "oven_off", "set_light"):
        raise refusals.Refused("driver-cannot",
                               f"the smarthq driver has no wire call for {verb!r}")
    with seam.named({RemoteDisabled: "precondition-unmet",
                     OutOfRange: "out-of-range",
                     CannotExpress: "no-such-device",
                     WireError: "unreachable"}):
        w = values.get("session") or session(seam.wire_for("https-smarthq"), user, password)
        if verb == "read":
            return 200, read(w, gid)
        if verb == "set_cook":
            return set_cook(w, gid, values["mode"], values.get("temperature_f"))
        if verb == "oven_off":
            return oven_off(w, gid)
        return set_light(w, gid, bool(values["on"]))


def sign_in(values: dict[str, typing.Any]) -> typing.Any:
    return session(seam.wire_for("https-smarthq"), *values["smarthq"])
