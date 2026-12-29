"""The credentials of the devices and clouds a home's routes name: each read from the environment by the name its route carries, and refused by that name when it is unset."""
import json

import refusals

import homes

# The GREE keys, same rule as above and one variable for all units. These keys are
# PER DEVICE — the vault item holds one for each unit — so the variable carries a JSON object keyed
# by MAC. One declaration means a new unit is a vault edit and a register row, never
# a manifest change and a deploy; and the register still says WHICH variable, so the
# drift check can see it.
# The Tuya local key, one variable per device because a Tuya key IS per device. The gwId
# the protocol needs travels with it in the same value, as JSON, so a second unit is a
# vault edit and a register row rather than two more manifest keys.
TUYA_KEY_ENV = homes.readers("tuya")

SONY_PSK_ENV = homes.readers("sony")

EERO_TOKEN_ENV = homes.readers("eero")

SAMSUNG_TOKEN_ENV = homes.readers("samsung")

GREE_KEY_ENV = homes.readers("gree")

# Total Connect Comfort thermostats. The variables are named once here, so the manifest gate
# and this door cannot disagree about which ones it takes.
TCC_ENV = homes.readers("tcc")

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

# Rinnai Control-R, the water heater (api/rinnai.py): the Control-R app's login, read by Cognito's
# SRP sign-in. A refused password is never retried: a repeat is a lockout.
RINNAI_ENV = homes.readers("rinnai")

# LG ThinQ Connect, the washer and dryer (api/thinq.py): the account's personal access token.
THINQ_ENV = homes.readers("thinq")

# Miele. FOUR values and only three of them are credentials: the fourth is a PATH, because
# Miele rotates the refresh token on every refresh and the current value therefore cannot
# live in the environment. The env seeds the cache once; after that the cache owns it.
MIELE_ENV = homes.readers("miele")

RING_ENV = homes.readers("ring")

SMARTTHINGS_ENV = homes.readers("smartthings")

SMARTHQ_ENV = homes.readers("smarthq")


def tuya_key(env_name: str) -> tuple[bytes, str, str]:
    """(key, gw_id, version) for one Tuya device, or a refusal naming what is missing. An absent
    `version` is 3.3, the fireplace's."""
    reader = TUYA_KEY_ENV.get(env_name)
    if reader is None:
        raise refusals.NotConfigured(
            f"a route asks for a Tuya key in {env_name!r} and this application knows only "
            + ", ".join(sorted(TUYA_KEY_ENV)))
    raw = reader()
    if not raw:
        raise refusals.NotConfigured(
            f"{env_name} is not set. It carries {{\"key\": ..., \"gwId\": ...}} for one Tuya "
            f"device.")
    try:
        v = json.loads(raw)
        key, gw, version = v["key"].encode(), v["gwId"], str(v.get("version") or "3.3")
    except (ValueError, KeyError) as e:
        raise refusals.NotConfigured(
            f"{env_name} is set but is not {{\"key\": ..., \"gwId\": ...}} ({e}). The gwId is "
            f"not optional: this protocol carries it in every message.") from e
    if version not in ("3.3", "3.5"):
        raise refusals.NotConfigured(
            f"{env_name} names Tuya protocol {version!r}; this application speaks 3.3 and 3.5")
    return key, gw, version


def sony_psk(env_name: str) -> str:
    """One Sony set's IP-control pre-shared key, or a refusal naming what is missing."""
    reader = SONY_PSK_ENV.get(env_name)
    if reader is None:
        raise refusals.NotConfigured(
            f"a route asks for a Sony pre-shared key in {env_name!r} and this application knows "
            f"only " + ", ".join(sorted(SONY_PSK_ENV)))
    value = reader()
    if not value:
        raise refusals.NotConfigured(
            f"{env_name} is not set. It carries one Sony set's IP-control pre-shared key.")
    return value


def eero_token(env_name: str) -> str:
    """The eero account's session token, or a refusal naming what is missing."""
    reader = EERO_TOKEN_ENV.get(env_name)
    if reader is None:
        raise refusals.NotConfigured(
            f"a route asks for an eero session token in {env_name!r} and this application knows "
            f"only " + ", ".join(sorted(EERO_TOKEN_ENV)))
    value = reader()
    if not value:
        raise refusals.NotConfigured(
            f"{env_name} is not set. It carries the eero account's session token.")
    return value


def samsung_token(env_name: str) -> str:
    """One Samsung set's remote-control pairing token, or a refusal naming what is missing."""
    reader = SAMSUNG_TOKEN_ENV.get(env_name)
    if reader is None:
        raise refusals.NotConfigured(
            f"a route asks for a Samsung pairing token in {env_name!r} and this application knows "
            f"only " + ", ".join(sorted(SAMSUNG_TOKEN_ENV)))
    value = reader()
    if not value:
        raise refusals.NotConfigured(
            f"{env_name} is not set. It carries the pairing token one Samsung set issued to "
            f"'rakhwala'.")
    return value


def tcc_credentials(env_name: str) -> tuple[str, str]:
    """The Total Connect Comfort login, or a refusal naming the missing half."""
    reader = TCC_ENV.get(env_name)
    if reader is None:
        raise refusals.NotConfigured(
            f"a route asks for Total Connect Comfort credentials in {env_name!r} and this "
            f"application knows only " + ", ".join(sorted(TCC_ENV)))
    user, password = reader()
    missing = [n for n, v in zip(homes.names("tcc", env_name), (user, password)) if not v]
    if missing:
        raise refusals.NotConfigured(
            ", ".join(missing) + " is not set. It carries the Total Connect Comfort login.")
    return user, password


def nexia_credentials(env_name: str) -> tuple[str, str]:
    """The Nexia login a route names, or a refusal saying which half is missing."""
    reader = NEXIA_ENV.get(env_name)
    if reader is None:
        raise refusals.NotConfigured(
            f"a route asks for Nexia credentials in {env_name!r} and this application knows "
            f"only " + ", ".join(sorted(NEXIA_ENV)))
    user, password = reader()
    if not user or not password:
        missing = [n for n, v in ((f"{env_name}_USER", user),
                                  (f"{env_name}_PASSWORD", password)) if not v]
        raise refusals.NotConfigured(
            ", ".join(missing) + " is not set. It carries the Nexia / Trane Home login.")
    return user, password


def rinnai_credentials(env_name: str) -> tuple[str, str]:
    """The Control-R login a route names, or a refusal saying which half is missing."""
    reader = RINNAI_ENV.get(env_name)
    if reader is None:
        raise refusals.NotConfigured(
            f"a route asks for Rinnai credentials in {env_name!r} and this application knows "
            f"only " + ", ".join(sorted(RINNAI_ENV)))
    user, password = reader()
    if not user or not password:
        missing = [n for n, v in ((f"{env_name}_USER", user),
                                  (f"{env_name}_PASSWORD", password)) if not v]
        raise refusals.NotConfigured(
            ", ".join(missing) + " is not set. It carries the Control-R login.")
    _app_present("rinnai")
    return user, password


def _app_present(vendor: str) -> None:
    """Refuse, naming them, where the settings lack the keys of the vendor's own app."""
    lacks = homes.app_lacks(vendor)
    if lacks:
        raise refusals.NotConfigured("the vendor's own app keys are not set: " + ", ".join(lacks))


def thinq_token(env_name: str) -> str:
    """The ThinQ personal access token a route names, or a refusal naming what is missing."""
    reader = THINQ_ENV.get(env_name)
    if reader is None:
        raise refusals.NotConfigured(
            f"a route asks for a ThinQ token in {env_name!r} and this application knows only "
            + ", ".join(sorted(THINQ_ENV)))
    value = reader()
    if not value:
        raise refusals.NotConfigured(
            f"{env_name} is not set. It carries the LG ThinQ Connect personal access token.")
    _app_present("thinq")
    return value


def miele_credentials(env_name: str) -> tuple[str, str, str, str]:
    """(client_id, client_secret, seed_refresh_token, cache_path), or a refusal by name.

    The seed refresh token is the ONLY one that may legitimately be missing once a ground
    has run: after the first refresh the cache holds a newer value and the env's copy is
    stale by design. So it is not required here — the driver refuses later, and with a
    better sentence, if the cache is empty too.
    """
    reader = MIELE_ENV.get(env_name)
    if reader is None:
        raise refusals.NotConfigured(
            f"a route asks for Miele credentials in {env_name!r} and this application knows "
            f"only " + ", ".join(sorted(MIELE_ENV)))
    client_id, client_secret, seed, cache = reader()
    missing = [n for n, v in zip(homes.names("miele", env_name), (client_id, client_secret, "seed", cache))
               if not v]
    if missing:
        raise refusals.NotConfigured(
            ", ".join(missing) + " is not set. They carry the Miele third-party API OAuth "
            "client, and the path of the file that holds the CURRENT refresh token. The path "
            "has no default on purpose: where a rotating credential is written is a "
            "deployment fact.")
    return client_id, client_secret, seed, cache


def ring_credentials(env_name: str) -> tuple[str, str]:
    """(seed refresh token, cache path), or a refusal by name.

    The SEED may legitimately be absent once a ground has refreshed: Ring rotates on every
    refresh and the cache owns the current value. The path may not.
    """
    reader = RING_ENV.get(env_name)
    if reader is None:
        raise refusals.NotConfigured(
            f"a route asks for Ring credentials in {env_name!r} and this application knows "
            f"only " + ", ".join(sorted(RING_ENV)))
    seed, cache = reader()
    if not cache:
        raise refusals.NotConfigured(
            homes.names("ring", env_name)[1] + " is not set. It is a PATH and not a secret, and it has no "
            "default because where a rotating credential is written is a deployment fact "
            ". Ring returns a new refresh token on every refresh; the cache owns the current "
            "value.")
    return seed, cache


def smartthings_token(env_name: str) -> tuple[str, str, str, str]:
    """The SmartThings token a route names, or a refusal that says what kind of thing it is.

    SHORT-LIVED BY SAMSUNG'S DESIGN: a Personal Access Token lasts 24
    hours. The refusal says so, because the failure this produces — a driver that worked
    yesterday and 401s today — reads like a broken integration and is not one.
    """
    reader = SMARTTHINGS_ENV.get(env_name)
    if reader is None:
        raise refusals.NotConfigured(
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
        raise refusals.NotConfigured(
            ", ".join(missing) + " is not set. SmartThings is Samsung's CLOUD and it is how the "
            "phone app reaches a set whose local door issues no pairing token. The CACHE is a PATH and not a secret, and it "
            "has no default because where a rotating credential is written is a deployment fact "
            "— the refresh token rotates on every use and the cache owns the current "
            "value.")
    if not seed and not cache:
        raise refusals.NotConfigured(
            "no SmartThings refresh token to seed from. A Personal Access Token is NOT a substitute — "
            "since 2024-12-30 a PAT expires 24 hours after it is minted.")
    return seed, cache, client_id, client_secret


def smarthq_credentials(env_name: str) -> tuple[str, str]:
    """The GE SmartHQ login a route names, or a refusal saying which half is missing."""
    reader = SMARTHQ_ENV.get(env_name)
    if reader is None:
        raise refusals.NotConfigured(
            f"a route asks for SmartHQ credentials in {env_name!r} and this application knows "
            f"only " + ", ".join(sorted(SMARTHQ_ENV)))
    user, password = reader()
    if not user or not password:
        missing = [n for n, v in zip(homes.names("smarthq", env_name), (user, password)) if not v]
        raise refusals.NotConfigured(
            ", ".join(missing) + " is not set. It carries the GE SmartHQ login. "
            "Unset means the oven refuses by name.")
    _app_present("smarthq")
    return user, password


def gree_key(env_name: str, mac: str) -> bytes:
    """The key for ONE mini-split, or a refusal that names what is missing.

    Keys are per device and permanent — this firmware rejects both documented
    hand-rolled bind shapes, so they were obtained by binding and cannot be re-derived.
    A wrong key does not fail loudly on the wire: the unit answers a pack this key
    cannot open, which reads like a broken device. So a MAC that is not in the map
    refuses BY NAME here rather than being sent to the unit to find out.
    """
    reader = GREE_KEY_ENV.get(env_name)
    if reader is None:
        raise refusals.NotConfigured(
            f"a route asks for GREE keys in {env_name!r} and this application knows only "
            + ", ".join(sorted(GREE_KEY_ENV))
        )
    raw = reader()
    if not raw:
        raise refusals.NotConfigured(
            f"{env_name} is not set. It carries a JSON object of MAC -> GREE device key."
        )
    try:
        keys = json.loads(raw)
    except ValueError as e:
        raise refusals.NotConfigured(
            f"{env_name} is set but is not JSON ({e}). It carries an object of "
            f"MAC -> key, not a single key.") from e
    wanted = mac.replace(":", "").replace("-", "").lower()
    for k, v in keys.items():
        if k.replace(":", "").replace("-", "").lower() == wanted:
            return v.encode()
    raise refusals.NotConfigured(
        f"{env_name} carries no key for {mac} — it holds " + str(len(keys)) +
        " key(s), and a GREE key is per device rather than per house.")
