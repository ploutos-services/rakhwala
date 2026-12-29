"""eero mesh units through the eero cloud.

ONE ACCOUNT CAN HOLD SEVERAL NETWORKS, even with the same name. A unit's route address is its own
path, `/2.2/eeros/<id>`, and the unit's answer names its network, so nothing here knows a network
id.

THE SESSION is the account's `user_token`, sent as the cookie `s=<token>`. It does not rotate. It is
minted by `POST /2.2/login` with the account's phone number and made a session by
`POST /2.2/login/verify` with the code texted to that number; nothing here signs in. A refused session
is a refusal by name, and a person signs in again (design section 4).

THE WIRE, AS MEASURED:

    read     GET  /2.2/eeros/<id>                              -> the unit: status, clients, last_reboot …
    restart  POST /2.2/eeros/<id>/reboot  body ""              -> 201; yellow, then green with a new
                                                                  last_reboot at about 200 s
    pause    PUT  /2.3/networks/<id>/devices/<mac> {"paused"}  -> 200; `paused` reads back within 5 s

THE LED AND THE GUEST NETWORK, from eero-api 8.5.3 (live-verified there), both FORM-encoded:

    set_led        PUT  the unit's `led_action` link (/2.2/eeros/<id>/led)  led_on=true|false
                        -> the unit's own read carries `led_on`; a JSON body to the unit's URL changes nothing
    guest network  PUT  /2.2/networks/<id>/guestnetwork  enabled=true|false
                        -> GET of the same path reads `enabled`; the write drops guest clients while
                           it takes effect, so a network already in the asked state is not written

THE PAUSE GOES TO 2.3. On 2.2 the cloud answers 200 and drops the change (eero-api 8.5.3's account of
it). The pause's own read-back is the proof: the type declares no verify for a param it cannot read
as one field, so the driver reads the client back and refuses when it does not hold.
"""

import time
import typing

import refusals
import seam
import web_address
import wire

import fault_log

went_on_logger = fault_log.went_on_logger

BASE = "https://api-user.e2ro.com"
SESSION_COOKIE = "s"
MAC_CHARS = set("0123456789abcdef:")
READBACK_SECONDS = (2, 3, 5)


class WireError(Exception):
    """The cloud did not answer, refused, or answered something that is not its JSON envelope."""


class SessionLost(WireError):
    """The cloud refused the session token: a person signs in again (design section 4)."""


def _headers(token: str) -> dict[str, str]:
    return {"Cookie": f"{SESSION_COOKIE}={token}"}


def _call(w: typing.Any, cls: str, method: str, path: str, token: str, json: dict[str, bool] | None = None,
          data: bytes | None = None, form: dict[str, str] | None = None) -> typing.Any:
    """One exchange: the envelope's `data`, or WireError naming the cloud's own error code."""
    try:
        headers = _headers(token)
        if data is not None:
            # The reboot's body is the JSON string "", sent as JSON (measured: 201).
            headers["Content-Type"] = "application/json"
        a = w.send(cls, method, BASE + path, headers=headers, json=json, data=data, form=form)
    except wire.Unanswered as e:
        raise WireError(f"the eero cloud did not answer {method} {path} ({e})") from e
    try:
        got = a.json(path)
    except wire.Unanswered:
        went_on_logger.exception("eero: an answer that is no JSON")
        got = None
    meta = (got or {}).get("meta") if isinstance(got, dict) else None
    error = (meta or {}).get("error")
    if a.status == 401:
        raise SessionLost(
            f"the eero cloud refused the session ({error or 'HTTP 401'}): sign in again with the "
            f"account's phone number and the texted code, and store the new token")
    if a.status not in (200, 201, 202, 204):
        raise WireError(f"the eero cloud answered {a.status} to {method} {path}"
                        + (f": {error}" if error else ""))
    if not isinstance(got, dict):
        raise WireError(f"the eero cloud answered {method} {path} with no JSON envelope")
    return got.get("data")


def _unit(w: typing.Any, cls: str, address: str, token: str) -> dict[str, typing.Any]:
    unit = _call(w, cls, "GET", web_address.given_path(address), token)
    if not isinstance(unit, dict) or not unit.get("url"):
        raise WireError(f"the eero cloud answered {address} with no unit")
    return unit


def read(w: typing.Any, address: str, token: str) -> dict[str, typing.Any]:
    """One unit's state, in the fields the register's `mesh-node` type declares."""
    u = _unit(w, "read", address, token)
    status = u.get("status")
    return {
        # DERIVED from the cloud's own word, which is carried raw beside it.
        "online": status == "green",
        "status": status,
        "clients": u.get("connected_clients_count"),
        "last_reboot": u.get("last_reboot"),
        "firmware": u.get("os_version"),
        "update_available": u.get("update_available"),
        "model": u.get("model"),
        "display_name": u.get("location"),
        "led": u.get("led_on") if isinstance(u.get("led_on"), bool) else None,
    }


def restart(w: typing.Any, address: str, token: str) -> dict[str, str]:
    """Restart one unit. The cloud's 201 carries no state; the door reads `online` back."""
    # THE WRITE GATE, AT THE WIRE: the owner writes only a reach it owns,
    # and any other process writes nothing. Reads are untouched.
    import ownership
    ownership.assert_may_write(f"eero: restart {address}")
    # A GATEWAY UNIT IS NEVER RESTARTED (design section 3): it would take its house offline. A
    # unit that is a bridge behind another router is not one.
    if _unit(w, "write", address, token).get("gateway"):
        raise WireError(f"{address} is its network's gateway: a restart would take the house offline")
    _call(w, "write", "POST", web_address.given_path(address) + "/reboot", token, data=b'""')
    return {"sent": "reboot"}


def _client_mac(client: str | None) -> str:
    mac = (client or "").strip().lower().replace("-", ":")
    if len(mac) != 17 or set(mac) - MAC_CHARS:
        raise WireError(f"{client!r} is not a MAC address (aa:bb:cc:dd:ee:ff)")
    return mac


def _network(u: dict[str, typing.Any], address: str) -> str:
    path = ((u.get("network") or {}).get("url") or "")
    if not path.startswith("/2.2/networks/"):
        raise WireError(f"the eero cloud names no network for {address}")
    return path.split("/")[-1]


def set_paused(w: typing.Any, address: str, token: str, client: str | None, paused: bool) -> dict[str, typing.Any]:
    """Pause or resume one client's internet on the unit's network, then read it back."""
    import ownership
    mac = _client_mac(client)
    ownership.assert_may_write(f"eero: paused={paused} for {mac} via {address}")
    network = _network(_unit(w, "write", address, token), address)
    _call(w, "write", "PUT", web_address.path("/2.3/networks/{network}/devices/{mac}", network=network, mac=mac), token,
          json={"paused": bool(paused)})
    got = None
    for wait in READBACK_SECONDS:
        time.sleep(wait)
        clients = _call(w, "write", "GET", web_address.path("/2.2/networks/{network}/devices", network=network), token) or []
        row = next((c for c in clients if (c.get("mac") or "").lower() == mac), None)
        if row is None:
            raise WireError(f"network {network} lists no client {mac}")
        got = bool(row.get("paused"))
        if got == bool(paused):
            return {"sent": "pause" if paused else "resume", "client": mac, "paused": got}
    raise WireError(f"the cloud accepted paused={bool(paused)} for {mac} and reads back {got}")


def _led_path(u: dict[str, typing.Any], address: str) -> str:
    """The unit's published `led_action` link, else its own path's `/led`."""
    link = ((u.get("resources") or {}).get("led_action") or "")
    return web_address.given_path(link if link.startswith("/2.") else address + "/led")


def set_led(w: typing.Any, address: str, token: str, on: bool) -> dict[str, typing.Any]:
    """Turn the unit's status light on or off. The door reads `led` back."""
    import ownership
    ownership.assert_may_write(f"eero: led_on={bool(on)} on {address}")
    u = _unit(w, "write", address, token)
    _call(w, "write", "PUT", _led_path(u, address), token,
          form={"led_on": "true" if on else "false"})
    return {"sent": "led", "led": bool(on)}


def set_guest_network(w: typing.Any, address: str, token: str, on: bool) -> dict[str, typing.Any]:
    """Enable or disable the guest network of the unit's own network, then read it back.

    The write drops guest clients while it takes effect, so the guest network is read first and a
    network already in the asked state is not written. The type declares no verify: the unit's
    state carries no guest field, so the driver reads it back and refuses when it does not hold."""
    import ownership
    ownership.assert_may_write(f"eero: guest network enabled={bool(on)} via {address}")
    network = _network(_unit(w, "write", address, token), address)
    path = web_address.path("/2.2/networks/{network}/guestnetwork", network=network)
    before = (_call(w, "write", "GET", path, token) or {}).get("enabled")
    if before is bool(on):
        return {"sent": None, "network": network, "guest_network": before}
    _call(w, "write", "PUT", path, token, form={"enabled": "true" if on else "false"})
    got = (_call(w, "write", "GET", path, token) or {}).get("enabled")
    if got is not bool(on):
        raise WireError(f"the cloud accepted guest network enabled={bool(on)} on network "
                        f"{network} and reads back {got}")
    return {"sent": "guest_network", "network": network, "guest_network": got}


def arm(verb: str, address: str, values: dict[str, typing.Any], **_: object) -> tuple[int, dict[str, typing.Any]]:
    """eero mesh units through the eero cloud. The session
    token travels in a cookie; the wire substitutes it in every refusal and recording. A restart's
    201 carries no state, so the door reads back; a pause reads its own client back."""
    token = values["token"]   # a name, no value — pragma: allowlist secret
    w = seam._held_or_new("https-eero", values)
    w.secrets.add(token, "{eero_token}")
    with seam.named({SessionLost: "session-lost", WireError: "unreachable"}):
        if verb == "read":
            return 200, read(w, address, token)
        if verb == "restart":
            return 200, restart(w, address, token)
        if verb in ("pause", "resume"):
            return 200, set_paused(w, address, token, values.get("client"), verb == "pause")
        if verb == "set_led":
            return 200, set_led(w, address, token, bool(values["on"]))
        if verb == "set_guest_network":
            return 200, set_guest_network(w, address, token, bool(values["on"]))
        raise refusals.Refused("driver-cannot", f"the eero driver has no wire call for {verb!r}")
