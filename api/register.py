"""The device register.

    device        one row per physical item, in every home
    device_type   one row per kind; the ACTIONS live here
    driver        one row per protocol; verb -> wire call
    knowledge     one row per measured fact, with its probe and date


WHAT THIS FILE IS AND IS NOT

It is the register's reader and its resolver. It is NOT a second copy of the home's
data: every fact it serves is read from whoever owns it, and the composition is done
here at read time rather than written into a file that would then age.

    names, sites, notes                   the sweep's MAC rows in the store (ha_sweep_mac); a
                                          person's name or note is a PATCH on that row
    models, serials                       the identity job's table (ha_sweep_identity)
    the classification (what type a thing is)   the store's ha_item_type rules, register_type
    every shade fact                       the PowerView gateway, asked live
    type / controllable / routes / NAME    the store's ha_device and ha_device_route — the register's
                                           OWN judgements, edited in the store

The overlay's `name` OVERRIDES the sweep's for every family. The sweep names a device by
what the network calls it, which for a cloud device is often a placeholder; the overlay is
where somebody decides what the thing IS, and that is what a person addresses on /v1/state.
Classification still runs on the OBSERVED name — see the composition loop for why.

A device the overlay says nothing about is still registered: typed by the classifier,
controllable false, routes empty — inventory-only. Absent from the overlay means
"nothing proven about how to reach it", never "not there". Silence about a device is
the one outcome this must not have.

"""

import functools
import json
import logging
import pathlib
import threading
import typing

import lutron
import register_store

import fault_log
import homes

logger = fault_log.logger

_log = logging.getLogger("rakhwala")

HERE = pathlib.Path(__file__).parent
DATA = HERE / "data" / "register"

class NotConfigured(Exception):
    """A prerequisite is missing, named. Never a bare failure."""


class Unreachable(Exception):
    cost: str | None = None              # the wire's verdict, and how long a refused token holds
    until: float | None = None

    """A source that should answer did not. Named, and never silently emptied."""


def _load(name):
    return json.loads((DATA / name).read_text())


def schema():
    return _load("schema.json")


# THE SIX INFORMATION KINDS ARE SERVED FROM THE STORE. A row is edited in the development
# store and carried to every other by a declared correction, and the snapshot is the suite's
# stamped copy. A store that does not answer is a refusal by name, never a file read instead.
def _info(reader):
    import estate_store
    try:
        return reader()
    except estate_store.StoreUnavailable as e:
        raise Unreachable(str(e)) from e


def things():
    import estate_store
    return _info(estate_store.things)


def networks():
    import estate_store
    return _info(estate_store.networks)


def credentials():
    import estate_store
    return _info(estate_store.credentials)


def endpoints():
    import estate_store
    return _info(estate_store.endpoints)


def artefacts():
    import estate_store
    return _info(estate_store.artefacts)


def services():
    import estate_store
    return _info(estate_store.services)


# THE CURATED REGISTER COMES FROM THE STORE AND FROM NOWHERE ELSE. There is no fallback and
# there must not be one: a compose that silently finds nothing is worse than the refusal
# register_store raises by name.

def device_types():
    return register_store.device_types()


def drivers():
    return register_store.drivers()


def knowledge():
    return register_store.knowledge()


def _overlay():
    return register_store.overlay()


def _classifier():
    """The classifier's rules, from the store's ha_item_type rows:
    `{"types": [...], "excluded": {"match": [...]}}`. item-types.json is gone; a store that
    does not answer is a composition that cannot classify, refused by name."""
    import estate_store
    try:
        return {"types": estate_store.item_types(),
                "excluded": {"match": list((estate_store.item_types_excluded() or {})
                                           .get("match") or [])}}
    except estate_store.StoreUnavailable as e:
        raise Unreachable(f"the classifier's rules: {e}") from e


def _sweep_rows():
    """{MAC: row} — the sweep's MAC rows in this world's store, every one, including rows no
    sweep has seen. The MAC inventory is a store row; the names file is gone."""
    import estate_store
    try:
        rows = estate_store.sweep_macs()
    except estate_store.StoreUnavailable as e:
        raise Unreachable(f"the sweep's MAC rows: {e}") from e
    return {(r.get("mac") or "").upper(): r for r in rows if r.get("mac")}


def _identity_rows():
    """{MAC: row} — `ha_sweep_identity`, the identity job's table, joined to a MAC device by
    `mac`. A table that does not answer costs the model and the serial, never the
    register: identity is a fact about a device, not a condition of its existence."""
    import estate_store
    try:
        rows = estate_store.sweep_identity()
    except estate_store.StoreUnavailable:
        return {}
    return {(r.get("mac") or "").upper(): r for r in rows if r.get("mac")}


def _lease_rows():
    """{MAC: [lease rows]} in the lease table's order (site, then address), from the lease hold.

    A LEASE READ THAT FAILS COSTS ADDRESSES, NEVER THE REGISTER. It is not silent: the lease
    note on the health body reads the lease hold's own state (`leases_state`), so a hold with
    nothing held or whose last attempt failed is named while the status stays UP."""
    import estate_store
    try:
        return estate_store.lease_rows_by_mac()
    except estate_store.StoreUnavailable:
        return {}


def leases_state():
    """The lease note's input, read off the lease hold itself: what the
    hold holds and what its last attempt did, and how many addresses the held rows give. The
    module global that recorded the last composition's read is gone."""
    import estate_store
    st = estate_store._leases_held.state()
    out = {"held": st["held"], "error": st["last_error"], "addresses": 0}
    if st["held"]:
        try:
            out["addresses"] = len(estate_store.lease_addresses())
        except estate_store.StoreUnavailable as e:
            out["error"] = str(e)
    return out


def _claims(name, patterns):
    low = (name or "").lower()
    return any(pat.lower() in low for pat in patterns)


# The register_type of a device the classifier EXCLUDES — network gear, computers, the plumbing
# the houses run on. Served, never dropped; see the MAC loop in _compose.
INFRASTRUCTURE_TYPE = "infrastructure"
INFRASTRUCTURE_REASON = ("Not home automation: the classifier excludes it as network gear or a "
                         "computer, so nothing in rakhwala drives it. Registered so the population "
                         "reconciles against the wire.")


NO_ROUTE_REASON = ("No route: the sweep sees this device on the network and nothing in "
                   "rakhwala drives it. A route is a person's insert.")


def _classify(name):
    """One classification, two renderings. The page's item-types file is the single
    owner of 'what kind of thing is this'; the register reads its register_type."""
    rules = _classifier()
    for spec in rules["types"]:
        if _claims(name, spec["match"]):
            return spec["register_type"]
    if _claims(name, rules["excluded"]["match"]):
        return None  # deliberately not home automation
    return "unclassified"


# ------------------------------------------------------------ the overlay, by its list

# THE KEY SPACES THE COMPOSERS CLAIM. A person-inserted row whose key lies in none
# of them composes whole from its listed cells; one whose key a composer owns overlays that
# composer's row and is never a second row. A dark bridge changes nothing about which is which.
MAC_PREFIX = "mac:"
FAMILY_PREFIXES = ("powerview:", "hue:", "lutron:", "somfy:", "enphase:")

# The device cells a listed row overlays onto a composed one. The address cells are not
# among them: a device's network name is its preferred route's `address`, and its ip is the
# router's lease or its own observed ip.
_TOP_CELLS = ("name", "house", "room", "type", "vendor", "model", "firmware", "via",
              "controllable", "gateway", "notes")
_ID_CELLS = ("mac", "serial", "gateway_id", "dhcp_hostname", "vendor_id")


def _merge_routes(template, own):
    """The routes a composed row carries: the template's, each overlaid by the listed cells of
    the store's route with the same kind and driver, then every listed route the template does
    not carry, composed whole from its listed cells."""
    out = json.loads(json.dumps(template or []))
    for r in own.get("routes") or []:
        hit = next((t for t in out
                    if t.get("kind") == r.get("kind") and t.get("driver") == r.get("driver")),
                   None)
        if hit is None:
            out.append(dict(r))
        else:
            hit.update(r)
    return out


def _apply_listed(row, own, template=()):
    """`row` with every listed cell of `own` over it, and its routes merged."""
    for c in _TOP_CELLS:
        if c in own:
            row[c] = bool(own[c]) if c in ("controllable", "gateway") else own[c]
    ids = row.setdefault("ids", {})
    for c in _ID_CELLS:
        if c in own:
            ids[c] = own[c]
    row["routes"] = _merge_routes(template, own)
    return row


def _blank(key):
    return {"key": key, "name": None, "house": None, "room": None, "type": None,
            "vendor": None, "model": None, "firmware": None,
            "ids": {c: None for c in _ID_CELLS},
            "network": {"segment": None, "ip": None, "ip_kind": None, "name": None,
                        "reachable_from": []},
            "via": None, "controllable": False, "gateway": False, "routes": [], "notes": None}


def _listed_devices(overlay, swept):
    """THE WALK OF PERSON-INSERTED ROWS. Every listed row whose key no other
    composer claims, composed whole from its listed cells; a `mac:` row composes whole until a
    sweep row carries its MAC, and overlays the sweep's row from then on. An unlisted row is
    not in the overlay and composes as nothing. No composer reads any prefix of its own here:
    the alarm panel's garage doors are such rows, and another is an insert in the store."""
    out = []
    for key, own in sorted(overlay["devices"].items()):
        if not own:
            continue                     # unlisted: the publish wrote it, a person did not
        if key.startswith(MAC_PREFIX):
            if key[len(MAC_PREFIX):].upper() in swept:
                continue
        elif key.startswith(FAMILY_PREFIXES):
            continue
        row = _apply_listed(_blank(key), own)
        if key.startswith(MAC_PREFIX) and not row["ids"].get("mac"):
            row["ids"]["mac"] = key[len(MAC_PREFIX):]
        row["network"]["name"] = _preferred_address(row["routes"])
        out.append(row)
    return out


def _preferred_address(routes):
    """A device's network name: its preferred route's `address`."""
    for r in routes or []:
        if r.get("preferred") and r.get("address"):
            return r["address"]
    return None


# --------------------------------------------------------------------------- shades


def _somfy_devices(overlay, gateway):
    """One device row per RTS drape the TaHoma gateway reports, from its held members reading.

    The gateway ITSELF, its wifi interface and an empty ZigBee controller come back in the
    same reading and are dropped here — they are the plumbing that reaches the drapes.
    """
    defaults = overlay["defaults"].get(gateway["template"])
    if not defaults:
        return []
    per_device = overlay["devices"]
    found = _members(gateway["template"], overlay)["devices"]
    out = []
    for dev in found:
        url = dev.get("deviceURL") or ""
        if not url.startswith("rts://"):
            continue
        key = gateway["key_prefix"] + url.rsplit("/", 1)[-1]
        own = per_device.get(key, {})
        out.append({
            "key": key,
            "name": own.get("name") or dev.get("label"),
            "house": gateway["home"],
            "room": own.get("room"),
            "type": own.get("type", defaults["type"]),
            "vendor": "Somfy",
            "model": (dev.get("definition") or {}).get("widgetName"),
            "firmware": None,
            "ids": {"mac": None, "serial": None, "gateway_id": url,
                    "dhcp_hostname": None, "vendor_id": None},
            "network": {"segment": None, "ip": None, "ip_kind": None, "reachable_from": []},
            "via": defaults["via"],
            "controllable": own.get("controllable", defaults["controllable"]),
            # Every row carries the key so a consumer never has to ask whether it
            # is absent or false. A device in these families is not a gateway.
            "gateway": False,
            "routes": _merge_routes(defaults["routes"], own),
            "notes": own.get("notes") or (
                "Somfy RTS — ONE-WAY. Commands transmit; nothing reports back, so this device "
                "can never confirm what it did."),
        })
    return out


def _lutron_devices(overlay, gateway):
    """One device row per Lutron OUTPUT the processor's program declares, from its held members
    reading. Keypads are inputs and are not rows."""
    defaults = overlay["defaults"].get(gateway["template"])
    if not defaults:
        return []
    per_device = overlay["devices"]
    outputs = _members(gateway["template"], overlay)["outputs"]
    out = []
    for o in outputs:
        key = f"{gateway['key_prefix']}{o['id']}"
        own = per_device.get(key, {})
        out.append({
            "key": key,
            "name": own.get("name") or o["name"],
            "house": gateway["home"],
            "room": own.get("room") or o["area"],
            "type": own.get("type", defaults["type"]),
            "vendor": "Lutron",
            "model": o["output_type"],
            "firmware": None,
            "ids": {"mac": None, "serial": None, "gateway_id": o["id"],
                    "dhcp_hostname": None, "vendor_id": None},
            "network": {"segment": None, "ip": None, "ip_kind": None, "reachable_from": []},
            "via": defaults["via"],
            "controllable": own.get("controllable", defaults["controllable"]),
            # Every row carries the key so a consumer never has to ask whether it
            # is absent or false. A device in these families is not a gateway.
            "gateway": False,
            "routes": _merge_routes(defaults["routes"], own),
            # The vendor's own class, carried because it decides whether a level between
            # the ends means anything: a NON_DIM output lands at an end and reports it,
            # which reads as a failed write to anyone who does not know.
            "notes": own.get("notes") or (
                f"Lutron output {o['id']}, {o['output_type']}."
                + ("" if o["output_type"] not in lutron.NON_DIMMING else
                   " NOT DIMMABLE — it holds 0 or 100 and a value between them lands at an end.")),
        })
    return out


def _shade_devices(overlay, gateway):
    """One device row per shade the gateway knows, from its held members reading.

    positions/battery/signal are STATE, not register fields, so they are not written here.
    """
    defaults = overlay["defaults"][gateway["template"]]
    per_device = overlay["devices"]
    got = _members(gateway["template"], overlay)
    shades = got["shades"]
    rooms = {int(k) if str(k).isdigit() else k: v for k, v in (got.get("rooms") or {}).items()}
    out = []
    for s in shades:
        key = f"{gateway['key_prefix']}{s['id']}"
        own = per_device.get(key, {})
        routes = _merge_routes(defaults["routes"], own)
        out.append({
            "key": key,
            "name": s.get("ptName"),
            "house": gateway["home"],
            "room": rooms.get(s.get("roomId")),
            "type": own.get("type", defaults["type"]),
            "vendor": "Hunter Douglas",
            "model": f"PowerView Gen {s.get('firmware', {}).get('revision')}",
            "firmware": ".".join(str(s.get("firmware", {}).get(k))
                                 for k in ("revision", "subRevision", "build")),
            "ids": {
                "mac": None,
                "serial": s.get("serialNumber"),
                "gateway_id": s.get("id"),
                "dhcp_hostname": None,
                "vendor_id": s.get("bleName"),
            },
            "network": {
                # A shade has no IP: it speaks BLE to the gateway. Reporting one would
                # be an invention, and reporting the gateway's own would be worse — it
                # would read as an address you could call.
                "segment": None, "ip": None, "ip_kind": None,
                "reachable_from": [],
            },
            "via": defaults["via"],
            "controllable": own.get("controllable", defaults["controllable"]),
            # Every row carries the key so a consumer never has to ask whether it
            # is absent or false. A device in these families is not a gateway.
            "gateway": False,
            "routes": routes,
            "notes": own.get("notes"),
        })
    return out


# ---------------------------------------------------------------------- hue lights


# The two bridge keys, read as literals so `check-manifest.py` can see them. Selecting
# the variable by name from the route (os.environ.get(route["auth_env"])) would read the
# same value and be INVISIBLE to the drift check, which is static — a manifest that
# cannot see a variable is the exact staleness that check exists to stop. So the
# register data says WHICH key a route needs, and this map is the only place the estate's
# variable names are spelled out in code.
HUE_KEY_ENV = homes.readers("hue")

# The GREE keys, same rule as above and one variable for all units. These keys are
# PER DEVICE — the vault item holds one for each unit — so the variable carries a JSON object keyed
# by MAC. One declaration means a new unit is a vault edit and a register row, never
# a manifest change and a deploy; and the register still says WHICH variable, so the
# drift check can see it.
# The Tuya local key, one variable per device because a Tuya key IS per device. The gwId
# the protocol needs travels with it in the same value, as JSON, so a second unit is a
# vault edit and a register row rather than two more manifest keys.
TUYA_KEY_ENV = homes.readers("tuya")


def tuya_key(env_name):
    """(key, gw_id, version) for one Tuya device, or a refusal naming what is missing. An absent
    `version` is 3.3, the fireplace's."""
    reader = TUYA_KEY_ENV.get(env_name)
    if reader is None:
        raise NotConfigured(
            f"a route asks for a Tuya key in {env_name!r} and this application knows only "
            + ", ".join(sorted(TUYA_KEY_ENV)))
    raw = reader()
    if not raw:
        raise NotConfigured(
            f"{env_name} is not set. It carries {{\"key\": ..., \"gwId\": ...}} for one Tuya "
            f"device.")
    try:
        v = json.loads(raw)
        key, gw, version = v["key"].encode(), v["gwId"], str(v.get("version") or "3.3")
    except (ValueError, KeyError) as e:
        raise NotConfigured(
            f"{env_name} is set but is not {{\"key\": ..., \"gwId\": ...}} ({e}). The gwId is "
            f"not optional: this protocol carries it in every message.") from e
    if version not in ("3.3", "3.5"):
        raise NotConfigured(
            f"{env_name} names Tuya protocol {version!r}; this application speaks 3.3 and 3.5")
    return key, gw, version


SONY_PSK_ENV = homes.readers("sony")


def sony_psk(env_name):
    """One Sony set's IP-control pre-shared key, or a refusal naming what is missing."""
    reader = SONY_PSK_ENV.get(env_name)
    if reader is None:
        raise NotConfigured(
            f"a route asks for a Sony pre-shared key in {env_name!r} and this application knows "
            f"only " + ", ".join(sorted(SONY_PSK_ENV)))
    value = reader()
    if not value:
        raise NotConfigured(
            f"{env_name} is not set. It carries one Sony set's IP-control pre-shared key.")
    return value


EERO_TOKEN_ENV = homes.readers("eero")


def eero_token(env_name):
    """The eero account's session token, or a refusal naming what is missing."""
    reader = EERO_TOKEN_ENV.get(env_name)
    if reader is None:
        raise NotConfigured(
            f"a route asks for an eero session token in {env_name!r} and this application knows "
            f"only " + ", ".join(sorted(EERO_TOKEN_ENV)))
    value = reader()
    if not value:
        raise NotConfigured(
            f"{env_name} is not set. It carries the eero account's session token.")
    return value


SAMSUNG_TOKEN_ENV = homes.readers("samsung")


def samsung_token(env_name):
    """One Samsung set's remote-control pairing token, or a refusal naming what is missing."""
    reader = SAMSUNG_TOKEN_ENV.get(env_name)
    if reader is None:
        raise NotConfigured(
            f"a route asks for a Samsung pairing token in {env_name!r} and this application knows "
            f"only " + ", ".join(sorted(SAMSUNG_TOKEN_ENV)))
    value = reader()
    if not value:
        raise NotConfigured(
            f"{env_name} is not set. It carries the pairing token one Samsung set issued to "
            f"'rakhwala'.")
    return value


GREE_KEY_ENV = homes.readers("gree")

# Total Connect Comfort thermostats. The variables are named once here, so the manifest gate
# and this door cannot disagree about which ones it takes.
TCC_ENV = homes.readers("tcc")


def tcc_credentials(env_name):
    """The Total Connect Comfort login, or a refusal naming the missing half."""
    reader = TCC_ENV.get(env_name)
    if reader is None:
        raise NotConfigured(
            f"a route asks for Total Connect Comfort credentials in {env_name!r} and this "
            f"application knows only " + ", ".join(sorted(TCC_ENV)))
    user, password = reader()
    missing = [n for n, v in zip(homes.names("tcc", env_name), (user, password)) if not v]
    if missing:
        raise NotConfigured(
            ", ".join(missing) + " is not set. It carries the Total Connect Comfort login.")
    return user, password

# The Lutron integration login. TWO variables rather than one packed string, matching
# TCC_USER/TCC_PASSWORD in this same program: a username is not a secret and a password
# is, and packing them hides that from anyone reading a manifest.
# The TaHoma local token. Named apart from the other credential readers because its
# RECOVERY is different: no machine here can mint this one — the Overkiz North America
# cloud refuses, and the supported path is a person generating it by hand at
# developer.somfy.com. So the refusal below says who must act rather than implying that
# a retry might help.
# The Nexia account. TWO variables.
NEXIA_ENV = homes.readers("nexia")


def nexia_credentials(env_name):
    """The Nexia login a route names, or a refusal saying which half is missing."""
    reader = NEXIA_ENV.get(env_name)
    if reader is None:
        raise NotConfigured(
            f"a route asks for Nexia credentials in {env_name!r} and this application knows "
            f"only " + ", ".join(sorted(NEXIA_ENV)))
    user, password = reader()
    if not user or not password:
        missing = [n for n, v in ((f"{env_name}_USER", user),
                                  (f"{env_name}_PASSWORD", password)) if not v]
        raise NotConfigured(
            ", ".join(missing) + " is not set. It carries the Nexia / Trane Home login.")
    return user, password


# Rinnai Control-R, the water heater (api/rinnai.py): the Control-R app's login, read by Cognito's
# SRP sign-in. A refused password is never retried: a repeat is a lockout.
RINNAI_ENV = homes.readers("rinnai")


def rinnai_credentials(env_name):
    """The Control-R login a route names, or a refusal saying which half is missing."""
    reader = RINNAI_ENV.get(env_name)
    if reader is None:
        raise NotConfigured(
            f"a route asks for Rinnai credentials in {env_name!r} and this application knows "
            f"only " + ", ".join(sorted(RINNAI_ENV)))
    user, password = reader()
    if not user or not password:
        missing = [n for n, v in ((f"{env_name}_USER", user),
                                  (f"{env_name}_PASSWORD", password)) if not v]
        raise NotConfigured(
            ", ".join(missing) + " is not set. It carries the Control-R login.")
    _app_present("rinnai")
    return user, password


def _app_present(vendor):
    """Refuse, naming them, where the settings lack the keys of the vendor's own app."""
    lacks = homes.app_lacks(vendor)
    if lacks:
        raise NotConfigured("the vendor's own app keys are not set: " + ", ".join(lacks))


# LG ThinQ Connect, the washer and dryer (api/thinq.py): the account's personal access token.
THINQ_ENV = homes.readers("thinq")


def thinq_token(env_name):
    """The ThinQ personal access token a route names, or a refusal naming what is missing."""
    reader = THINQ_ENV.get(env_name)
    if reader is None:
        raise NotConfigured(
            f"a route asks for a ThinQ token in {env_name!r} and this application knows only "
            + ", ".join(sorted(THINQ_ENV)))
    value = reader()
    if not value:
        raise NotConfigured(
            f"{env_name} is not set. It carries the LG ThinQ Connect personal access token.")
    _app_present("thinq")
    return value


# alarm.com. THREE values, not two: the cookie is a per-MACHINE credential and
# lives in a file rather than the environment, so what is handed in is its PATH.
ADC_ENV = homes.readers("alarm.com")


def adc_credentials(env_name):
    """The alarm.com login and the cookie the owner minted, or a refusal naming the missing half.

    THE COOKIE IS THE OWNER'S: the owner of `cloud:alarm.com` mints it
    into ADC_COOKIE_FILE and enrols. A file that does not exist yet is an empty cookie — the
    owner mints on its first sign-in, and a per-call signer is refused naming the owner's mint."""
    reader = ADC_ENV.get(env_name)
    if reader is None:
        raise NotConfigured(
            f"a route asks for alarm.com credentials in {env_name!r} and this application "
            f"knows only " + ", ".join(sorted(ADC_ENV)))
    user, password, cookie_path = reader()
    missing = [n for n, v in zip(homes.names("alarm.com", env_name), (user, password, cookie_path))
               if not v]
    if missing:
        raise NotConfigured(
            ", ".join(missing) + " is not set. They carry the alarm.com login, and the path of the file "
            "that holds this machine's cookie.")
    p = pathlib.Path(cookie_path)
    return user, password, (p.read_text().strip() if p.is_file() else "")


def adc_cookie_path(env_name):
    """Where the owner keeps the cookie it minted."""
    reader = ADC_ENV.get(env_name)
    return reader()[2] if reader is not None else None


SOMFY_ENV = homes.readers("somfy")


def somfy_token(env_name):
    """The TaHoma local token a route names, or a refusal that says who must act."""
    reader = SOMFY_ENV.get(env_name)
    if reader is None:
        raise NotConfigured(
            f"a route asks for a Somfy token in {env_name!r} and this application knows only "
            + ", ".join(sorted(SOMFY_ENV)))
    value = reader()
    if not value:
        raise NotConfigured(
            f"{env_name} is not set. It carries the TaHoma LOCAL API token. No program can "
            f"mint it where the cloud refuses, as the North American one does: its owner generates it "
            f"at developer.somfy.com.")
    return value


# Miele. FOUR values and only three of them are credentials: the fourth is a PATH, because
# Miele rotates the refresh token on every refresh and the current value therefore cannot
# live in the environment. The env seeds the cache once; after that the cache owns it.
MIELE_ENV = homes.readers("miele")


def miele_credentials(env_name):
    """(client_id, client_secret, seed_refresh_token, cache_path), or a refusal by name.

    The seed refresh token is the ONLY one that may legitimately be missing once a ground
    has run: after the first refresh the cache holds a newer value and the env's copy is
    stale by design. So it is not required here — the driver refuses later, and with a
    better sentence, if the cache is empty too.
    """
    reader = MIELE_ENV.get(env_name)
    if reader is None:
        raise NotConfigured(
            f"a route asks for Miele credentials in {env_name!r} and this application knows "
            f"only " + ", ".join(sorted(MIELE_ENV)))
    client_id, client_secret, seed, cache = reader()
    missing = [n for n, v in zip(homes.names("miele", env_name), (client_id, client_secret, "seed", cache))
               if not v]
    if missing:
        raise NotConfigured(
            ", ".join(missing) + " is not set. They carry the Miele third-party API OAuth "
            "client, and the path of the file that holds the CURRENT refresh token. The path "
            "has no default on purpose: where a rotating credential is written is a "
            "deployment fact.")
    return client_id, client_secret, seed, cache


RING_ENV = homes.readers("ring")


def ring_credentials(env_name):
    """(seed refresh token, cache path), or a refusal by name.

    The SEED may legitimately be absent once a ground has refreshed: Ring rotates on every
    refresh and the cache owns the current value. The path may not.
    """
    reader = RING_ENV.get(env_name)
    if reader is None:
        raise NotConfigured(
            f"a route asks for Ring credentials in {env_name!r} and this application knows "
            f"only " + ", ".join(sorted(RING_ENV)))
    seed, cache = reader()
    if not cache:
        raise NotConfigured(
            homes.names("ring", env_name)[1] + " is not set. It is a PATH and not a secret, and it has no "
            "default because where a rotating credential is written is a deployment fact "
            ". Ring returns a new refresh token on every refresh; the cache owns the current "
            "value.")
    return seed, cache


SMARTTHINGS_ENV = homes.readers("smartthings")


def smartthings_token(env_name):
    """The SmartThings token a route names, or a refusal that says what kind of thing it is.

    SHORT-LIVED BY SAMSUNG'S DESIGN: a Personal Access Token lasts 24
    hours. The refusal says so, because the failure this produces — a driver that worked
    yesterday and 401s today — reads like a broken integration and is not one.
    """
    reader = SMARTTHINGS_ENV.get(env_name)
    if reader is None:
        raise NotConfigured(
            f"a route asks for SmartThings credentials in {env_name!r} and this application "
            f"knows only " + ", ".join(sorted(SMARTTHINGS_ENV)))
    # NAMED `parts`, NOT `token`: the push hook reads `token = reader()` as a key called
    # `token` carrying a value and refuses the push. It is right to fail closed on
    # that shape, and the fix is not a pragma exception — it is not writing a line shaped like
    # an assigned credential when nothing here assigns one.
    parts = reader()
    seed, cache, client_id, client_secret = parts
    missing = [n for n, v in zip(homes.names("smartthings", env_name),
                                 ("seed", cache, client_id, client_secret)) if not v]
    if missing:
        raise NotConfigured(
            ", ".join(missing) + " is not set. SmartThings is Samsung's CLOUD and it is how the "
            "phone app reaches a set whose local door issues no pairing token. The CACHE is a PATH and not a secret, and it "
            "has no default because where a rotating credential is written is a deployment fact "
            "— the refresh token rotates on every use and the cache owns the current "
            "value.")
    if not seed and not cache:
        raise NotConfigured(
            "no SmartThings refresh token to seed from. A Personal Access Token is NOT a substitute — "
            "since 2024-12-30 a PAT expires 24 hours after it is minted.")
    return seed, cache, client_id, client_secret


SMARTHQ_ENV = homes.readers("smarthq")


def smarthq_credentials(env_name):
    """The GE SmartHQ login a route names, or a refusal saying which half is missing."""
    reader = SMARTHQ_ENV.get(env_name)
    if reader is None:
        raise NotConfigured(
            f"a route asks for SmartHQ credentials in {env_name!r} and this application knows "
            f"only " + ", ".join(sorted(SMARTHQ_ENV)))
    user, password = reader()
    if not user or not password:
        missing = [n for n, v in zip(homes.names("smarthq", env_name), (user, password)) if not v]
        raise NotConfigured(
            ", ".join(missing) + " is not set. It carries the GE SmartHQ login. "
            "Unset means the oven refuses by name.")
    _app_present("smarthq")
    return user, password


LUTRON_ENV = homes.readers("lutron")


def lutron_credentials(env_name):
    """The integration login a route names, or a refusal that says which half is missing."""
    reader = LUTRON_ENV.get(env_name)
    if reader is None:
        raise NotConfigured(
            f"a route asks for Lutron credentials in {env_name!r} and this application knows "
            f"only " + ", ".join(sorted(LUTRON_ENV)))
    user, password = reader()
    if not user or not password:
        missing = [n for n, v in ((f"{env_name}_USER", user), (f"{env_name}_PASSWORD", password))
                   if not v]
        raise NotConfigured(
            ", ".join(missing) + " is not set. It carries the RadioRA 2 integration login.")
    return user, password


# THE UPS DAEMONS: where each home's upsd sits is a placed
# need, `host[:port]`, named as the NUT routes' `auth_env`; the driver reads the daemon from it.
# Their routes' `address` is null and is never resolved: the unit's lease is its network name, and
# the driver's answer grades the daemon.
DAEMON_ROUTED_DRIVERS = ("tcp-nut", "tcp-nut-runtime")
UPS_DAEMON_ENV = homes.readers("ups-daemon")


def ups_daemon(env_name):
    """The daemon's `host[:port]` a UPS route names, or a refusal naming the need."""
    reader = UPS_DAEMON_ENV.get(env_name)
    if reader is None:
        raise NotConfigured(
            f"a route asks for a UPS daemon in {env_name!r} and this application knows only "
            + ", ".join(sorted(UPS_DAEMON_ENV)))
    v = (reader() or "").strip()
    if not v:
        raise NotConfigured(f"{env_name} is not set — where the daemon of this UPS sits, "
                            f"`host[:port]`.")
    host, sep, port = v.partition(":")
    if "@" in v or not host or (sep and not port.isdigit()):
        raise NotConfigured(f"{env_name}={v!r} is not `host[:port]` — the upsd name is the route's "
                            f"gateway_id, never part of the need")
    return v


# THE UPS's COMMAND LOGIN, by the label the NUT route's `auth_env` carries: an upsd user with
# `instcmds` rights. A read needs none — upsd serves
# `LIST VAR` to anyone — so only a command asks for it, and an unset login refuses by name.
NUT_COMMAND_ENV = homes.readers("ups-command")


def nut_command_credentials(env_name):
    """The upsd command login a NUT route names, or a refusal that says which half is missing."""
    reader = NUT_COMMAND_ENV.get(env_name)
    if reader is None:
        raise NotConfigured(
            f"a route asks for a UPS command login under {env_name!r} and this application knows "
            f"only " + ", ".join(sorted(NUT_COMMAND_ENV)) + " — this UPS takes no command")
    user, password = reader()
    missing = [n for n, v in ((f"{env_name}_USER", user), (f"{env_name}_PASSWORD", password))
               if not v]
    if missing:
        raise NotConfigured(", ".join(missing) + " is not set — the upsd user with instcmds "
                            "rights on this UPS's daemon.")
    return user, password


# The WattBox's login, by the label a route's `auth_env` carries. Two variables, as the Lutron and
# TCC logins are: a username is not a secret and a password is.
WATTBOX_ENV = homes.readers("wattbox")


def wattbox_credentials(env_name):
    """The WattBox login a route names, or a refusal that says which half is missing."""
    reader = WATTBOX_ENV.get(env_name)
    if reader is None:
        raise NotConfigured(
            f"a route asks for a WattBox login in {env_name!r} and this application knows only "
            + ", ".join(sorted(WATTBOX_ENV)))
    user, password = reader()
    missing = [n for n, v in ((f"{env_name}_USER", user), (f"{env_name}_PASSWORD", password))
               if not v]
    if missing:
        raise NotConfigured(", ".join(missing) + " is not set. It carries the WattBox's login.")
    return user, password


def hue_key(env_name):
    """The bridge key named by a route, or a refusal that names what is missing.

    Never a default and never a fallback: an application must not know its environment,
    and a Hue key that silently resolves to the wrong bridge would turn on a light in the
    wrong house.
    """
    reader = HUE_KEY_ENV.get(env_name)
    if reader is None:
        raise NotConfigured(
            f"a route asks for the Hue key in {env_name!r} and this application knows only "
            + ", ".join(sorted(HUE_KEY_ENV))
        )
    value = reader()
    if not value:
        raise NotConfigured(
            f"{env_name} is not set. It carries a Philips Hue bridge API key."
        )
    return value


def gree_key(env_name, mac):
    """The key for ONE mini-split, or a refusal that names what is missing.

    Keys are per device and permanent — this firmware rejects both documented
    hand-rolled bind shapes, so they were obtained by binding and cannot be re-derived.
    A wrong key does not fail loudly on the wire: the unit answers a pack this key
    cannot open, which reads like a broken device. So a MAC that is not in the map
    refuses BY NAME here rather than being sent to the unit to find out.
    """
    reader = GREE_KEY_ENV.get(env_name)
    if reader is None:
        raise NotConfigured(
            f"a route asks for GREE keys in {env_name!r} and this application knows only "
            + ", ".join(sorted(GREE_KEY_ENV))
        )
    raw = reader()
    if not raw:
        raise NotConfigured(
            f"{env_name} is not set. It carries a JSON object of MAC -> GREE device key."
        )
    try:
        keys = json.loads(raw)
    except ValueError as e:
        raise NotConfigured(
            f"{env_name} is set but is not JSON ({e}). It carries an object of "
            f"MAC -> key, not a single key.") from e
    wanted = mac.replace(":", "").replace("-", "").lower()
    for k, v in keys.items():
        if k.replace(":", "").replace("-", "").lower() == wanted:
            return v.encode()
    raise NotConfigured(
        f"{env_name} carries no key for {mac} — it holds " + str(len(keys)) +
        " key(s), and a GREE key is per device rather than per house.")


def _hue_devices(overlay, gateway):
    """One device row per light this bridge knows, from its held members reading.
    on/brightness/reachable are STATE and are not written here."""
    defaults = overlay["defaults"].get(gateway["template"])
    if not defaults:
        return []
    got = _members(gateway["template"], overlay)
    lights, room_of = got["lights"], got["room_of"]
    out = []
    for lid, light in sorted(lights.items(), key=lambda kv: int(kv[0])):
        key = f"{gateway['key_prefix']}{lid}"
        own = overlay["devices"].get(key, {})
        out.append({
            "key": key,
            "name": light.get("name"),
            "house": gateway["home"],
            "room": own.get("room", room_of.get(lid)),
            "type": own.get("type", defaults["type"]),
            "vendor": "Signify (Philips Hue)",
            "model": light.get("modelid"),
            "firmware": light.get("swversion"),
            "ids": {
                # A Zigbee lamp has no MAC and no IP: it speaks to the bridge, and the
                # bridge speaks IP. uniqueid is the lamp's own Zigbee identity and is
                # the only id that survives the bridge renumbering its lights.
                "mac": None,
                "serial": None,
                "gateway_id": lid,
                "dhcp_hostname": None,
                "vendor_id": light.get("uniqueid"),
            },
            "network": {"segment": None, "ip": None, "ip_kind": None, "reachable_from": []},
            "via": defaults["via"],
            "controllable": own.get("controllable", defaults["controllable"]),
            # Every row carries the key so a consumer never has to ask whether it
            # is absent or false. A device in these families is not a gateway.
            "gateway": False,
            "routes": _merge_routes(defaults["routes"], own),
            "notes": own.get("notes"),
        })
    return out


# ---------------------------------------------------------------------- the register


NO_ROUTE_IDENTITY = (
    "no route: nothing in this estate speaks to this device, so its model and serial can "
    "only come from the unit itself, its packaging or its invoice.")


def identity_note(device, stored=None):
    """Why this device has no model or no serial -- on EVERY row that lacks one.

    Ask 4's Done is that a device either carries these two fields or carries a recorded
    "I could not find it, and here is what was tried". A blank tooltip reads as *the estate
    does not know*; a sentence with a reason in it has an owner and a fix. So the reason is
    served beside the gap rather than left for a renderer to invent, and it is composed from
    three sources in order: what `rakhwala.py identity` last wrote on the device's own row,
    then the DRIVER's own account of what an identity probe of it can and cannot say
    (the driver row, beside that driver's other wire facts), then the fact that nothing here
    speaks to it at all.

    Null when both fields are present -- a note about a gap that does not exist is noise.
    """
    have_model = bool(device.get("model"))
    have_serial = bool((device.get("ids") or {}).get("serial"))
    if have_model and have_serial:
        return None
    gap = " and ".join(f for f, ok in (("model", have_model), ("serial", have_serial)) if not ok)
    if stored:
        return stored
    routes = device.get("routes") or []
    if not routes:
        return f"missing {gap} — {NO_ROUTE_IDENTITY}"
    drivers_by_name = {d["driver"]: d for d in drivers()}
    for r in routes:
        row = drivers_by_name.get(r.get("driver")) or {}
        if row.get("identity_note"):
            return f"missing {gap} — {row['identity_note']}"
    return (f"missing {gap} — the {routes[0].get('driver')!r} driver has no account of what "
            f"an identity probe of it can tell you; that is a gap in the driver table.")


# The four families whose EXISTENCE is discovered by ASKING A GATEWAY -- named here because
# their composers are named here, and nowhere else. The CATEGORY each one fills is NOT typed:
# it is read from the overlay's own `$defaults` block at composition time, so a family that is
# re-categorised in data carries its new category into every reader with no edit to this file.
# ---------------------------------------------------------------------- solar CTs

ENPHASE_ENV = homes.readers("enphase")


def enphase_credentials(env_name):
    """(user, password, token cache path) for the Enlighten account a route's label names."""
    fn = ENPHASE_ENV.get(env_name)
    if fn is None:
        raise NotConfigured(f"no Enphase account is declared under the label {env_name!r}")
    return fn()


def enphase_serial(overlay):
    """The gateway's serial, from the register: the `things` row whose `becomes_device` names the
    device a route of driver `http-enphase` is on. The mint posts no other serial."""
    keys = [k for k, own in overlay["devices"].items()
            if any(r.get("driver") == "http-enphase" for r in own.get("routes") or [])]
    # The device's name as the register serves it: its listed name, else its sweep row's.
    swept = _sweep_rows() if any(k.startswith(MAC_PREFIX) for k in keys) else {}
    names = {overlay["devices"][k].get("name")
             or (swept.get(k[len(MAC_PREFIX):].upper()) or {}).get("name") or "" for k in keys}
    for t in things():
        if t.get("becomes_device") and t["becomes_device"] in names and t.get("serial"):
            return t["serial"]
    raise NotConfigured("no things row names the Enphase gateway's device, so the register "
                        "holds no serial for the mint to post")


def _enphase_devices(overlay, gateway):
    """One `solar-ct` device row per live CT the Enphase gateway reports, from its held
    members reading, keyed `enphase:<eid>:<channel>`."""
    defaults = overlay["defaults"].get(gateway["template"])
    if not defaults:
        return []
    cts = _members(gateway["template"], overlay)["cts"]
    out = []
    for ct in cts:
        key = ct["key"]
        own = overlay["devices"].get(key, {})
        out.append({
            "key": key,
            "name": own.get("name") or f"CT {ct['eid']}:{ct['channel']} ({ct['type']})",
            "house": gateway["home"],
            "room": None,
            "type": own.get("type", defaults["type"]),
            "vendor": "Enphase",
            "model": None,
            "firmware": None,
            "ids": {"mac": None, "serial": None, "gateway_id": f"{ct['eid']}:{ct['channel']}",
                    "dhcp_hostname": None, "vendor_id": str(ct["eid"])},
            "network": {"segment": None, "ip": None, "ip_kind": None, "reachable_from": []},
            "via": defaults["via"],
            "controllable": own.get("controllable", defaults["controllable"]),
            "gateway": False,
            "routes": _merge_routes(defaults["routes"], own),
            "notes": own.get("notes") or (
                f"Enphase {ct['type']} CT, meter {ct['eid']} channel {ct['channel']}. A meter: "
                f"it reads power and counters and drives nothing."),
        })
    return out


# ONE ENTRY PER GATEWAY: a member's key resolves from ITS OWN gateway's
# held members reading, so a dark bridge costs its own lamps and never another gateway's. Two
# gateways of one family are two entries; each loss is named with its reach.
COMPOSERS = {"shades": _shade_devices, "hue": _hue_devices, "lutron": _lutron_devices,
             "somfy": _somfy_devices, "enphase": _enphase_devices}


def _gateway_families(gateways=homes.GATEWAYS):
    """(family, its composer, its templates) for each gateway of `homes.json`, in the file's order."""
    unknown = sorted({g["family"] for g in gateways} - set(COMPOSERS))
    if unknown:
        raise homes.BadSettings(f"homes.json names a gateway family no composer here builds: {unknown}")
    return tuple((g["family"], functools.partial(COMPOSERS[g["family"]], gateway=g), (g["template"],))
                 for g in gateways)


GATEWAY_FAMILIES = _gateway_families()

# THE MEMBERS READ'S BOUND PER WIRE KIND, from each wire module's named constants: the
# exchanges its kind declares for the `members` class at that class's timeout, plus the
# sign-in term where the kind holds a session — the loops' term of the gate-window floor,
# since the composition waits on the loops' first members readings. Nothing types a copy of
# the numbers.
def members_bounds():
    """{wire kind: its members read's bound} for every kind that declares a `members` class: the
    exchanges at the class's timeout, plus the kind's sign-in term where it signs in."""
    import act
    out = {}
    for kind in act.WIRES:
        w = act.wire_kind(kind)
        if "members" not in w.TIMEOUTS:
            continue
        out[kind] = (w.EXCHANGES.get("members", 1) * w.TIMEOUTS["members"]
                     + w.SIGN_IN_EXCHANGES * w.TIMEOUTS.get("sign-in", 0))
    return out


# THE GATEWAY FAMILIES' TEMPLATES: each a routed gateway whose reach's loop holds a
# members reading. The read itself is the gateway's driver `members` verb, through `_call` onto
# its kind's wire — no members reader opens a wire of its own.
MEMBERS_FAMILIES = tuple(g["template"] for g in homes.GATEWAYS)


def members_routes(overlay=None):
    """{defaults key: its template route} for every gateway family the overlay declares."""
    overlay = overlay if overlay is not None else _overlay()
    out = {}
    for k in MEMBERS_FAMILIES:
        tmpl = overlay["defaults"].get(k) or {}
        route = (tmpl.get("routes") or [None])[0]
        if route:
            out[k] = route
    return out


def members_templates(overlay=None):
    """{reach: defaults key} — the routed gateway reaches whose loop holds a members reading,
    read off each family template's route."""
    return {r.get("reach"): k for k, r in members_routes(overlay).items() if r.get("reach")}


def read_members(defaults_key, overlay=None):
    """The members read itself — the gateway's `members` verb on its wire. Only a reach's loop,
    or a one-shot process reading for itself, calls it. A gateway that does not answer is that
    family's loss, named."""
    import act
    overlay = overlay if overlay is not None else _overlay()
    route = overlay["defaults"][defaults_key]["routes"][0]
    try:
        return act.members(route, overlay)
    except Refused as e:
        u = Unreachable(f"{route.get('driver')} at {route.get('address')}: {e.reason}: "
                        f"{e.detail}")
        # THE WIRE'S COST TRAVELS WITH THE LOSS: the owner reads it to drop a lost session,
        # to keep a token's hour and to end the cycle.
        u.cost, u.until = getattr(e, "cost", None), getattr(e, "until", None)
        raise u from e


# WHERE A FAMILY'S MEMBERS COME FROM. In the serving process the runtime sets `held`: the
# reach's loop's reading, refused by name when absent or aged past its max_age_seconds. In a
# one-shot process (the suite's) the reading is taken once for that process, as the process's
# own read.
MEMBERS_SOURCE: dict[str, typing.Any] = {"held": None}
_ONE_SHOT_MEMBERS: dict = {}
_ONE_SHOT_LOCK = threading.Lock()


def _members(defaults_key, overlay):
    route = overlay["defaults"][defaults_key]["routes"][0]
    held = MEMBERS_SOURCE["held"]
    if held is not None:
        return held(route.get("reach"))
    with _ONE_SHOT_LOCK:
        if defaults_key not in _ONE_SHOT_MEMBERS:
            _ONE_SHOT_MEMBERS[defaults_key] = read_members(defaults_key, overlay)
        return _ONE_SHOT_MEMBERS[defaults_key]


# THE COMPOSITION IS A FUNCTION, NOT A HOLD. It is computed on the read,
# from held inputs — the register hold, the estate hold, the lease hold, and each routed gateway's
# members reading — and opens no gateway. `_HOLDERS`, its ttl and its budgets are gone. What is
# remembered is the last answer for the same inputs, keyed on the inputs themselves, so a read
# whose inputs have not moved pays a lookup; it has no ttl, no thread and no budget.
_MEMO: dict = {}
_MEMO_LOCK = threading.Lock()
COMPOSE_COST: dict[str, typing.Any] = {"last_seconds": None, "computed": 0, "served_from_memo": 0}


def _inputs_key(include):
    import estate_store
    parts = [id(register_store._held.rows), id(estate_store._held.rows),
             id(estate_store._leases_held.rows), include]
    held = MEMBERS_SOURCE["held"]
    if held is not None and getattr(held, "stamp", None):
        parts.append(held.stamp())
    else:
        parts.append(tuple(sorted((k, id(v)) for k, v in _ONE_SHOT_MEMBERS.items())))
    return tuple(parts)


def _compose(include_shades=True, include_hue=True, include_lutron=True,
             include_somfy=True, include_enphase=True, fresh=False, tolerate_unreachable=False):
    """(rows, lost) — every thing found, in every home, and per lost family its name and reason.

    `tolerate_unreachable` decides only what a caller is handed: the complete set refuses on a
    required family's loss (devices()), the partial pair names it (devices_partial())."""
    import time
    include = (include_shades, include_hue, include_lutron, include_somfy, include_enphase)
    if FRONT_SOURCE["on"]:
        return _from_front(), []
    if fresh:
        return _compose_fresh(include, tolerate_unreachable)
    key = _inputs_key(include)
    with _MEMO_LOCK:
        got = _MEMO.get(key)
        if got is not None:
            COMPOSE_COST["served_from_memo"] += 1
    if got is None:
        t0 = time.perf_counter()
        got = _compose_now(*include)
        COMPOSE_COST["last_seconds"] = time.perf_counter() - t0
        COMPOSE_COST["computed"] += 1
        with _MEMO_LOCK:
            _MEMO.clear()
            _MEMO[key] = got
    rows, lost = got
    if not tolerate_unreachable and lost:
        # ONE GATEWAY HOLDS NOTHING BACK. The complete composition serves a lost family from
        # the store's last published rows, each marked `$held`, so it never shrinks in silence
        # and the register job's whole-set publish writes those rows back unchanged.
        rows = sorted(rows + _carried(lost),
                      key=lambda d: ((d["house"] or ""), (d["name"] or "").lower()))
    return rows, [{k: v for k, v in u.items() if k != "prefixes"} for u in lost]


def _compose_fresh(include, tolerate_unreachable):
    """The composition over the store's newest rows, for a save of the whole register. A hold
    older than a writer's rows composes without them, and the save then removes what was just
    written; a copy's rows would go over newer ones. So
    all three holds are read again from the writer, and the composition counts only if the holds
    were not refreshed from elsewhere under it. No gateway is asked."""
    import estate_store
    for _ in range(3):
        try:
            mine = (register_store.reread(), *estate_store.reread())
        except (register_store.StoreUnavailable, estate_store.StoreUnavailable) as e:
            raise Unreachable(f"the newest rows are not to be had: {e}") from e
        clear_compositions()
        shades, hue, lutron, somfy, enphase = include
        got = _compose(shades, hue, lutron, somfy, enphase, tolerate_unreachable=tolerate_unreachable)
        held = (register_store._held.rows, estate_store._held.rows, estate_store._leases_held.rows)
        if all(a is b for a, b in zip(mine, held)):
            return got
    raise Unreachable("the store's rows were read again under each of three compositions")


# A GATEWAY OF ANOTHER SERVER is a state of its own and never a loss: nothing is wrong, and
# nothing here can say how it is.
ANOTHER_SERVERS = "another server's"


class NotOurs(Unreachable):
    """A reach this server does not own, so no members reading is held for it."""


def another_servers():
    """[{reach, state, types}] — the gateway reaches another server owns; [] where this process
    owns nothing itself."""
    import owner
    rt = owner.runtime()
    if rt is None:
        return []
    overlay = _overlay()
    return [{"reach": reach, "state": ANOTHER_SERVERS,
             "types": [overlay["defaults"][k]["type"]]}
            for reach, k in sorted(members_templates(overlay).items()) if rt.get(reach) is None]


def elsewhere(device):
    """The reach of a device that another server owns, else None: every direct route it has is on
    a reach this server does not own. A device with no such route is nobody's to refuse."""
    import owner
    rt = owner.runtime()
    routes = [r for r in device.get("routes") or [] if r.get("kind") == "direct" and r.get("reach")]
    if rt is None or not routes or any(rt.get(r["reach"]) is not None for r in routes):
        return None
    return next((r["reach"] for r in routes if r.get("preferred")), routes[0]["reach"])


def refuse_elsewhere(device):
    """`not-owner` for a device another server owns, from its route and whatever any gateway
    says. It names no server: this one knows its own reaches alone."""
    reach = elsewhere(device)
    if reach is not None:
        raise Refused("not-owner", f"{device.get('name')} is on {reach}, {ANOTHER_SERVERS} reach: "
                                   f"nothing was read or sent here")


def _carried(lost):
    """Every store device row in a lost family's key spaces, rebuilt as the composition serves
    it — the exact inverse of `register_publish.flatten_device` — with its route rows and
    `$held: {family, reason}`. A family the store holds no rows of carries none. A family of
    another server's gateway is carried the same way, marked `$another_server: {family, reach}`."""
    import register_publish
    rows, pick = register_store._rows(), register_store._pick
    routes_by_key: dict = {}
    for r in rows.get("routes") or []:
        n = register_store._norm(r)
        # A route's cells travel as the composition holds them (`flatten_device` copies them
        # unchanged), so the stored cell is the composed one. `_pick`, never `.get`: `_norm`
        # spells a column without its underscores, and a column missed here is saved empty.
        routes_by_key.setdefault(pick(n, "device_key"), []).append(
            {c: pick(n, c) for c in register_publish.ROUTE_COLUMNS if c != "device_key"})
    out = []
    for u in lost:
        prefixes = tuple(u.get("prefixes") or ())
        if not prefixes:
            continue
        for d in rows.get("devices") or []:
            n = register_store._norm(d)
            key = n.get("key")
            if not key or not key.startswith(prefixes):
                continue
            out.append({
                "key": key,
                **{c: pick(n, c) for c in ("name", "house", "room", "type", "vendor", "model",
                                         "firmware", "via", "controllable", "gateway", "notes",
                                         "identity_note")},
                "ids": {c: pick(n, c) for c in ("mac", "serial", "gateway_id", "dhcp_hostname",
                                                "vendor_id")},
                "network": {"segment": pick(n, "network_segment"), "ip": pick(n, "ip"),
                            "ip_kind": pick(n, "ip_kind"),
                            # A composed row serves a list here, and the store's read omits
                            # an empty cell, so nothing read is the empty list.
                            "reachable_from": register_store._un(pick(n, "reachable_from")) or []},
                "routes": routes_by_key.get(key, []),
                **({"$another_server": {"family": u.get("family"), "reach": u["another"]}}
                   if u.get("another") else
                   {"$held": {"family": u.get("family"), "reason": u.get("detail")}}),
            })
    return out


# A NO-REACH INSTANCE COMPOSES NOTHING: its `devices()` is the front's
# composition, held, with this world's own overlay applied — the cells a person wrote here and
# nothing the publish inserted — on each read.
FRONT_SOURCE = {"on": False}


def _from_front():
    import front
    try:
        rows = front.held_composition()
    except front.NotHeld as e:
        raise Unreachable(str(e)) from e
    overlay = _overlay()
    return [_apply_listed(dict(r), overlay["devices"].get(r.get("key"), {}),
                          r.get("routes") or []) for r in rows]


def clear_compositions():
    """Forget the remembered answer and a one-shot process's members readings — for a caller
    that changed an input the memo is not keyed on (the suite)."""
    with _MEMO_LOCK:
        _MEMO.clear()
    with _ONE_SHOT_LOCK:
        _ONE_SHOT_MEMBERS.clear()


def _compose_now(include_shades=True, include_hue=True, include_lutron=True,
                 include_somfy=True, include_enphase=True):
    """The composition itself, from held inputs. Every family is composed tolerating its loss;
    each loss is named and says whether its gateway is a required input."""
    import time

    overlay = _overlay()
    per_device = overlay["devices"]
    lease_rows = _lease_rows()
    swept = _sweep_rows()
    identity = _identity_rows()
    out = []

    # THE MAC DEVICES, FROM THE STORE'S SWEEP ROWS. Every named
    # sweep row is a device: its name the listed name of its `mac:` row, else the sweep's; a
    # row with neither is inventory the register does not serve. The names file and its need
    # are gone; the identity job's table gives the model and the serial, the lease row the
    # DHCP hostname.
    for mac, v in swept.items():
        key = f"{MAC_PREFIX}{v.get('mac')}"
        own = per_device.get(key, {})
        name = own.get("name") or v.get("name")
        if not name:
            continue
        # CLASSIFIED ON THE NAME THE ROW SERVES. A rename can change a row's kind
        # and never delete it: an excluded name is served `infrastructure`, a name no rule
        # claims `unclassified`, and `register --check` reports a rename that moved a row.
        klass = _classify(name) or INFRASTRUCTURE_TYPE
        # THE ADDRESS: the lease at the sweep row's site, then any
        # lease, then the sweep's own observed ip. `ip_kind` names which; `lease` carries the
        # lease's site and `observed` the sighting's last_seen.
        mine = lease_rows.get(mac) or []
        at_site = [r for r in mine if r.get("site") == v.get("site")]
        lease = (at_site or mine or [None])[-1]
        if lease:
            ip, ip_kind = lease.get("address"), "lease"
        elif v.get("ip"):
            ip, ip_kind = v.get("ip"), "observed"
        else:
            ip, ip_kind = None, None
        ident = identity.get(mac) or {}
        row = {
            "key": key,
            "name": name,
            # A DEVICE THAT MOVES HAS NO HOUSE: a location on it would be wrong much of the time.
            # A device seen in one house and leased in another, or leased in both, is served with
            # house null; one that stays is served the house its sweep row and its leases agree on.
            "house": (None if len(sites := {r.get("site") for r in mine if r.get("site")}
                                  | ({v["site"]} if v.get("site") else set())) > 1
                      else next(iter(sites), None)),
            "room": None,
            "type": klass,
            "vendor": None,
            "model": ident.get("model"),
            "firmware": None,
            "ids": {"mac": v.get("mac"), "serial": ident.get("serial"), "gateway_id": None,
                    "dhcp_hostname": (lease or {}).get("hostname"), "vendor_id": None},
            "network": {"segment": None, "name": None, "ip": ip, "ip_kind": ip_kind,
                        "lease": (lease or {}).get("site"),
                        "observed": v.get("last_seen") if ip_kind == "observed" else None,
                        # The sweep's own sighting, kept beside the lease so a moved device —
                        # leased in one place, seen in another — is reported, never hidden.
                        "observed_ip": v.get("ip"),
                        "reachable_from": []},
            "via": None,
            "controllable": False,
            # A GATEWAY IS NOT AN UNREACHABLE DEVICE: served on the row, from the
            # listed cell, so a reader can tell a bridge from a television nothing reaches.
            "gateway": False,
            "routes": [],
            # The sweep's free text is kept verbatim: it is the only place some facts live.
            "notes": v.get("note")
                     or (INFRASTRUCTURE_REASON if klass == INFRASTRUCTURE_TYPE else None),
        }
        row = _apply_listed(row, own)
        row["network"]["name"] = _preferred_address(row["routes"])
        # EVERY ROUTELESS DEVICE SAYS WHY. A named sweep row nobody wrote a note for is
        # still a device the register serves; its reason is that nothing here drives it.
        if not row["routes"] and not (row.get("notes") or "").strip():
            row["notes"] = NO_ROUTE_REASON
        out.append(row)

    wanted = {"shades": include_shades, "hue": include_hue,
              "lutron": include_lutron, "somfy": include_somfy, "enphase": include_enphase}
    unreachable, theirs = [], []
    # THE FAMILIES READ HELD MEMBERS, SO THEY RUN IN TURN: no family
    # composer opens a gateway, so there is nothing to wait on in parallel. Each keeps its own
    # exception contract: a family whose members reading is absent or aged is that family's
    # loss, named, and never another family's.
    _t_family = []

    for family, composer, defaults_keys in GATEWAY_FAMILIES:
        if not wanted[family]:
            continue
        t0 = time.time()
        try:
            rows_ = composer(overlay)
            err = None
        except (Unreachable, NotConfigured) as e:
            rows_, err = None, e
        _t_family.append((family, time.time() - t0))
        if err is None:
            # A row of a family's key space that a person listed is overlaid here, one row,
            # listed cells over the family's.
            out.extend(_apply_listed(r, per_device.get(r["key"], {}), r["routes"])
                       for r in rows_)
            continue
        # NO FAMILY IS REQUIRED: a lost family is named here, and the complete
        # composition serves its last published rows (`_carried`) rather than refuse.
        prefixes = sorted(p for p, t in TEMPLATE_OF_PREFIX.items() if t in defaults_keys)
        family_reaches = {r.get("reach") for k in defaults_keys
                          for r in (overlay["defaults"].get(k) or {}).get("routes") or []}
        if isinstance(err, NotOurs):
            # ANOTHER SERVER'S GATEWAY: its devices are the store's rows, in every
            # composition, so a command to one is refused from its own route and no save drops it.
            theirs.append({"family": family, "another": min(r for r in family_reaches if r),
                           "prefixes": prefixes})
            continue
        # The failure is CARRIED, never swallowed. What is lost is named by the categories the
        # family would have filled, read from the templates rather than typed here.
        unreachable.append({
            "family": family,
            "detail": str(err),
            "categories": sorted({
                overlay["defaults"][k]["type"]
                for k in defaults_keys if k in overlay["defaults"]}),
            "reaches": sorted(r for r in family_reaches if r),
            # The key spaces this family composes, which `_carried` reads the store by.
            "prefixes": prefixes,
        })
    _t0 = time.time()
    out.extend(_listed_devices(overlay, swept))
    _t_family.append(("listed", time.time() - _t0))
    _total = sum(s for _, s in _t_family)
    if _total > 1.0:
        _log.warning("register: composed in %.1fs — %s", _total,
                     ", ".join(f"{f} {s:.1f}s" for f, s in _t_family))

    # EVERY ROW SAYS WHY IT HAS NO MODEL OR NO SERIAL. Composed here, once,
    # rather than in each of the six family builders above: the rule is about the finished
    # row and applies identically to a MAC device, a shade and a Lutron zone. `identity`
    # writes the per-device sentence onto the curated inventory row when it probes and gets
    # nothing; where there is none, the DRIVER's own account answers.
    stored = {m: v.get("identity_note") for m, v in identity.items()}
    for d in out:
        d["identity_note"] = identity_note(
            d, stored.get(((d.get("ids") or {}).get("mac") or "").upper()))

    # EVERY ROUTE NAMES A REACH THAT HAS A ROW. A route without
    # one has no owner placement can name, so the composition refuses rather than serve a
    # register whose routes nothing can be held to.
    import register_publish
    refused = register_publish.reach_refusals(
        [dict(r, device_key=d["key"]) for d in out for r in (d.get("routes") or [])],
        set(register_store.reaches()))
    if refused:
        raise Unreachable("the register is incomplete — " + "; ".join(refused[:5])
                          + (f"; and {len(refused) - 5} more" if len(refused) > 5 else ""))

    by_name = lambda d: ((d["house"] or ""), (d["name"] or "").lower())
    _validate(sorted(out, key=by_name))
    return sorted(out + _carried(theirs), key=by_name), unreachable


# WHAT THE VALIDATOR LAST SAID OF THE STORE'S ROWS AND THIS COMPOSITION.
# A WITNESS: at compose a refused row is REPORTED and the composition is still
# served — the rows that turn it green are written by the `register` job after the deploy's gate,
# so refusing here would hold every door down until then. Health names the rows; `api --check`
# writes each INCONCLUSIVE; `register --check` and the suite fail on them.
VALIDATION: dict[str, typing.Any] = {"refused": [], "graded_at": None, "error": None}


def _validate(rows):
    """Grade the held store rows and the composed devices; record, never raise."""
    import time
    try:
        import register_validate
        sets = register_validate.from_holds()
        sets["devices"] = rows
        refused = register_validate.grade(sets)
        VALIDATION.update(refused=refused, graded_at=time.time(), error=None)
    except Exception as e:   # a report, never a crash
        logger.exception("register: validate")
        VALIDATION.update(graded_at=time.time(), error=f"{type(e).__name__}: {e}")
        _log.warning("register: the validator did not run: %s", VALIDATION["error"])


def devices(**kw):
    """The complete register of devices: every composed row, and a lost family's rows from the
    store's last publish, each marked `$held`. A gateway that does not answer shrinks
    nothing and stops nothing; `devices_whole` names what is lost."""
    return _compose(**kw, tolerate_unreachable=False)[0]


def devices_whole(**kw):
    """(devices, lost) — `devices()` and, per lost family, its name, reason and categories."""
    return _compose(**kw, tolerate_unreachable=False)


def devices_partial(**kw):
    """(devices, unreachable) -- every device that CAN be composed, and what was lost, named.

    One gateway off the network must not take down the reading of every device in every house,
    most of which have nothing behind that hub. `devices()` above is right to refuse -- a bare
    list must not shrink in silence -- but the grid is the one caller that has somewhere
    to PUT the failure. It renders a reason wherever it cannot render a reading, so it can be
    told the truth in parts, and this is the door that tells it: the rows that composed, and a
    row per family that did not, carrying the gateway's own error and the categories it fills.

    Never use this to serve a list AS a register. The pair is the contract; the caller that
    drops the second half has re-created the quiet shrink by hand.
    """
    return _compose(**kw, tolerate_unreachable=True)


def everything():
    """The whole register, in the shape schema.json describes.

    Ten kinds, and the unit is NOT the device. A thing is everything the program can sense,
    detect, touch, feel, connect with, probe or know on its own. So a
    `device` is one face of that — the face that answers a probe — and the kinds below
    partition what can be known rather than narrowing it to what is drivable.

        device      a physical item with an address
        thing       a physical item without one — the larger half of a house
        network     the ground a device sits on, including the segments it CANNOT reach
        credential  the name of a secret-store item, and the ones that are missing
        endpoint    a door that answers with machine-readable data, driven or not
        artefact    data and documents held, with what writes them or nothing
        service     an outside account a cloud-only device is exactly as reachable as
        device_type / driver / knowledge   how any of it is driven, and what was measured
    """
    rows, lost = devices_whole()
    return {
        "devices": [{k: v for k, v in d.items() if k != "key"} for d in rows],
        "another_servers": another_servers(),
        # A family whose gateway did not answer, served from the store's last publish.
        "lost": [{"family": u.get("family"), "reason": u.get("detail"),
                  "types": u.get("categories") or []} for u in lost],
        "things": things(),
        "networks": networks(),
        "credentials": credentials(),
        "endpoints": endpoints(),
        "artefacts": artefacts(),
        "services": services(),
        "device_types": device_types(),
        "drivers": drivers(),
        "knowledge": knowledge(),
    }


# ---------------------------------------------------------------------- resolution


def derived_depths(devices):
    """{reach: depth} — each reach's queue depth, derived: the count of composed
    devices with a route on it, plus one, so a rule may act on every device of a reach in one
    evaluation with one fresh read beside them. Computed from the composition it is handed and
    held on no row; a `depth_ceiling` below it is a report, never a refusal."""
    count: dict = {}
    for d in devices:
        for reach in {r.get("reach") for r in d.get("routes") or [] if r.get("reach")}:
            count[reach] = count.get(reach, 0) + 1
    return {reach: n + 1 for reach, n in count.items()}


def depth_reports(devices, reach_rows):
    """[(reach, ceiling, derived)] for every reach whose declared ceiling lies below its derived
    depth — a fact about the vendor and a `busy` a rule will meet, never a broken row."""
    depths = derived_depths(devices)
    return [(k, r.get("depth_ceiling"), depths[k]) for k, r in sorted(reach_rows.items())
            if r.get("depth_ceiling") is not None and k in depths
            and int(r["depth_ceiling"]) < depths[k]]


def range_problems(type_row, state):
    """[(field, value, range)] — every served value outside its declared range.

    The grammar: a `|` range on a string, enum or integer field is graded by equality of the
    served value's string form against the split; a range ending in `…` is open and grades
    nothing; a boolean's range is its datatype's. A null is the field's `nullable`, graded in
    later, and is not this grade's.
    """
    out = []
    for f in (type_row or {}).get("state") or []:
        rng = f.get("range")
        if not rng or "|" not in rng or f.get("datatype") == "boolean" \
                or rng.rstrip().endswith("…"):
            continue
        value = (state or {}).get(f["field"])
        if value is None:
            continue
        if str(value) not in {o.strip() for o in rng.split("|")}:
            out.append((f["field"], value, rng))
    return out


class Refused(Exception):
    """An action the register will not attempt, with the reason it names.

    Every refusal here is derived from the register, never from a guess: not
    controllable, inventory-only, no such verb, a param out of range. The caller gets
    the reason, so 'it did not work' is never the answer.
    """

    def __init__(self, reason, detail):
        self.reason = reason
        self.detail = detail
        self.cost: str | None = None          # a wire's verdict, where one was the reason
        self.until: float | None = None
        super().__init__(f"{reason}: {detail}")


def find_device(name):
    """Resolve a caller's name to exactly one device, or refuse.

    Exact match on the curated name first, case-insensitively; then a unique substring.
    An ambiguous name is REFUSED with the candidates named — picking the likeliest is
    how the wrong shade moves.
    """
    # FROM THE PARTIAL PAIR: one name is resolved from the held inputs
    # that compose it, so a dark family costs its own members and no other device. A name not
    # found while a family is lost says so, since it may be that family's.
    all_devices, lost = devices_partial()
    want = (name or "").strip().lower()
    if not want:
        raise Refused("no-device-named", "the request named no device")

    exact = [d for d in all_devices if (d["name"] or "").lower() == want]
    if len(exact) == 1:
        return exact[0]
    if len(exact) > 1:
        raise Refused("ambiguous", f"{len(exact)} devices are named {name!r}")

    partial = [d for d in all_devices if want in (d["name"] or "").lower()]
    if len(partial) == 1:
        return partial[0]
    if len(partial) > 1:
        raise Refused("ambiguous", "candidates: " + ", ".join(sorted(d["name"] for d in partial)))
    raise Refused("no-such-device", f"nothing in the register is named {name!r}"
                  + ("" if not lost else " — and " + "; ".join(
                      f"the {u['family']} family is lost ({u['detail']})" for u in lost)
                     + ", so a device of it cannot be named here"))


# The key spaces a gateway composes: a key under one of these is that gateway's template's.
TEMPLATE_OF_PREFIX = {g["key_prefix"]: g["template"] for g in homes.GATEWAYS}


def find_key(key):
    """One device by the register's own key, from the held inputs that compose it.
    A key of a lost gateway is refused naming its family and reason; no other loss refuses it."""
    rows, lost = devices_partial()
    found = next((d for d in rows if d.get("key") == key), None)
    if found is not None:
        return found
    tmpl = next((t for p, t in TEMPLATE_OF_PREFIX.items() if (key or "").startswith(p)), None)
    reach = None
    if tmpl:
        try:
            reach = ((_overlay()["defaults"].get(tmpl) or {}).get("routes") or [{}])[0].get("reach")
        except Exception:
            logger.exception("register: find_key")
            reach = None
    gone = next((u for u in lost if reach and reach in (u.get("reaches") or [])), None)
    fam = gone.get("family") if gone else None
    if gone is not None:
        raise Refused("family-lost",
                      f"{key!r} is a {fam} key and the {fam} family is lost: {gone['detail']}")
    raise Refused(
        "no-such-device",
        f"no device in the register has key {key!r}. Keys come from /v1/grid or "
        f"/v1/register/devices and are the register's own — a NAME goes to "
        f"/v1/state/<name> instead, and that door refuses a name two devices share.")


def find_action(device, verb):
    types = {t["type"]: t for t in device_types()}
    t = types.get(device["type"])
    if t is None:
        raise Refused("no-such-type", f"device type {device['type']!r} has no row in device_types")
    for a in t["actions"]:
        if a["verb"] == verb:
            return t, a
    if not t["actions"]:
        raise Refused("read-only-type",
                      f"no verb is proven for type {device['type']!r} — the register claims none")
    raise Refused("no-such-verb",
                  f"type {device['type']!r} takes " + ", ".join(a["verb"] for a in t["actions"]))


def pick_route(device, kind=None):
    routes = device.get("routes") or []
    if not routes:
        raise Refused("inventory-only",
                      f"{device['name']} is in the register with no route — nothing can reach it yet")
    usable = list(routes)
    if kind:
        usable = [r for r in usable if r["kind"] == kind]
        if not usable:
            raise Refused("no-such-route", f"{device['name']} has no usable {kind} route")
    preferred = [r for r in usable if r.get("preferred")]
    return (preferred or usable)[0]


def check_params(action, given):
    """Validate against the type's declared params. Range is enforced, not documented."""
    out = {}
    declared = {p["name"]: p for p in action.get("params", [])}
    for name in given:
        if name not in declared:
            raise Refused("no-such-param",
                          f"verb {action['verb']!r} takes " +
                          (", ".join(declared) or "no parameters"))
    for name, spec in declared.items():
        if name in given:
            value = given[name]
        elif "default" in spec:
            value = spec["default"]
        elif spec.get("required"):
            raise Refused("missing-param", f"{name} is required for {action['verb']!r}")
        else:
            continue
        if spec["datatype"] in ("float", "integer"):
            # Integers are range-checked too: an out-of-range value that reached the wire
            # would come back refused by the DRIVER, which names the wrong kind of fault.
            try:
                value = float(value) if spec["datatype"] == "float" else int(value)
            except (TypeError, ValueError):
                raise Refused(
                    "bad-parameter",
                    f"{name} must be " + ("a number" if spec["datatype"] == "float"
                                          else "a whole number")) from None
            rng = spec.get("range")
            if rng and ".." in rng:
                lo, hi = (float(x) for x in rng.split(".."))
                if not lo <= value <= hi:
                    raise Refused("out-of-range", f"{name} must be within {rng}, got {value}")
        elif spec["datatype"] == "string":
            # Same omission, other datatype: a declared value set that nothing checked.
            # `range` here is the vendor's own enumeration, "a|b|c".
            rng = spec.get("range")
            if rng and "|" in rng and str(value) not in rng.split("|"):
                raise Refused("out-of-range",
                              f"{name} must be one of {rng.replace('|', ', ')}, got {value!r}")
        elif spec["datatype"] == "boolean" and not isinstance(value, bool):
            # A web form sends the two words as text. The text "false" is truthy, so it is turned
            # into false here: a driver that cast it would switch the thing on.
            if value not in ("true", "false"):
                raise Refused("bad-parameter", f"{name} must be true or false, got {value!r}")
            value = value == "true"
        out[name] = value
    return out


# EVERY PRECONDITION A TYPE MAY DECLARE, and for each one either the check or the reason
# there is none. A name that is not here is REFUSED — see check_preconditions.
#
# WHY THIS LIST EXISTS: a declared guard that nothing enforces is worse than no guard,
# because the declaration is what a reader trusts.
_PRECONDITIONS = {
    "controllable": "enforced here — the register's own flag",
    "routable": "enforced here — the register's own routes",
    # NOT ENFORCEABLE HERE, AND THAT IS A PROPERTY OF THE REGISTER RATHER THAN AN OMISSION.
    # The register says what a thing IS and how to reach it; what it is doing now is read
    # through the route (see _shade_devices). So there is no liveness field to test, and the
    # only way to answer "is it reachable" before acting is a wire read — which is the same
    # wire the action is about to use, and would double the traffic to learn what the action
    # itself reveals a moment later. The verify pass catches it as verified:false, which is
    # why a wrong claim never reaches a caller.
    "reachable": "checked by the WIRE, not here — the attempt is the probe, and a failure "
                 "surfaces as verified:false rather than as a refusal",
}


def check_preconditions(device, action):
    """Refuse before the wire on what the register can answer, and NAME what it cannot.

    THE FAIL-CLOSED HALF IS THE POINT. An unrecognised precondition raises rather than
    being skipped, so a type declaring a guard this code does not implement breaks loudly
    at the first attempt instead of quietly permitting the thing it was written to stop.
    """
    for pre in action.get("preconditions", []):
        if pre not in _PRECONDITIONS:
            raise Refused(
                "unknown-precondition",
                f"{device['name']}: the action declares a precondition this door does not "
                f"implement ({pre!r}). Refusing rather than ignoring it — a guard nothing "
                f"enforces is why this check exists. Known: "
                f"{', '.join(sorted(_PRECONDITIONS))}")
        if pre == "controllable" and not device.get("controllable"):
            raise Refused("not-controllable",
                          f"{device['name']} is marked not controllable — {device.get('notes') or 'no reason recorded'}")
        if pre == "routable" and not device.get("routes"):
            raise Refused("inventory-only", f"{device['name']} has no route")
