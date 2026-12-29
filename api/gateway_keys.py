"""The credentials of a home's gateways, its alarm panel and its power units: each read from the environment by the name its route carries, and refused by that name when it is unset."""
import pathlib
import typing

import refusals
import register

import homes

# The two bridge keys, read as literals so `check-manifest.py` can see them. Selecting
# the variable by name from the route (os.environ.get(route["auth_env"])) would read the
# same value and be INVISIBLE to the drift check, which is static — a manifest that
# cannot see a variable is the exact staleness that check exists to stop. So the
# register data says WHICH key a route needs, and this map is the only place the estate's
# variable names are spelled out in code.
HUE_KEY_ENV = homes.readers("hue")

# alarm.com. THREE values, not two: the cookie is a per-MACHINE credential and
# lives in a file rather than the environment, so what is handed in is its PATH.
ADC_ENV = homes.readers("alarm.com")

SOMFY_ENV = homes.readers("somfy")

LUTRON_ENV = homes.readers("lutron")

# THE UPS DAEMONS: where each home's upsd sits is a placed
# need, `host[:port]`, named as the NUT routes' `auth_env`; the driver reads the daemon from it.
# Their routes' `address` is null and is never resolved: the unit's lease is its network name, and
# the driver's answer grades the daemon.
DAEMON_ROUTED_DRIVERS = ("tcp-nut", "tcp-nut-runtime")

UPS_DAEMON_ENV = homes.readers("ups-daemon")

# THE UPS's COMMAND LOGIN, by the label the NUT route's `auth_env` carries: an upsd user with
# `instcmds` rights. A read needs none — upsd serves
# `LIST VAR` to anyone — so only a command asks for it, and an unset login refuses by name.
NUT_COMMAND_ENV = homes.readers("ups-command")

# The WattBox's login, by the label a route's `auth_env` carries. Two variables, as the Lutron and
# TCC logins are: a username is not a secret and a password is.
WATTBOX_ENV = homes.readers("wattbox")

ENPHASE_ENV = homes.readers("enphase")


def adc_credentials(env_name: str) -> tuple[str, str, str]:
    """The alarm.com login and the cookie the owner minted, or a refusal naming the missing half.

    THE COOKIE IS THE OWNER'S: the owner of `cloud:alarm.com` mints it
    into ADC_COOKIE_FILE and enrols. A file that does not exist yet is an empty cookie — the
    owner mints on its first sign-in, and a per-call signer is refused naming the owner's mint."""
    reader = ADC_ENV.get(env_name)
    if reader is None:
        raise refusals.NotConfigured(
            f"a route asks for alarm.com credentials in {env_name!r} and this application "
            f"knows only " + ", ".join(sorted(ADC_ENV)))
    user, password, cookie_path = reader()
    missing = [n for n, v in zip(homes.names("alarm.com", env_name), (user, password, cookie_path))
               if not v]
    if missing:
        raise refusals.NotConfigured(
            ", ".join(missing) + " is not set. They carry the alarm.com login, and the path of the file "
            "that holds this machine's cookie.")
    p = pathlib.Path(cookie_path)
    return user, password, (p.read_text().strip() if p.is_file() else "")


def adc_cookie_path(env_name: str) -> typing.Any:
    """Where the owner keeps the cookie it minted."""
    reader = ADC_ENV.get(env_name)
    return reader()[2] if reader is not None else None


def somfy_token(env_name: str) -> str:
    """The TaHoma local token a route names, or a refusal that says who must act."""
    reader = SOMFY_ENV.get(env_name)
    if reader is None:
        raise refusals.NotConfigured(
            f"a route asks for a Somfy token in {env_name!r} and this application knows only "
            + ", ".join(sorted(SOMFY_ENV)))
    value = reader()
    if not value:
        raise refusals.NotConfigured(
            f"{env_name} is not set. It carries the TaHoma LOCAL API token. No program can "
            f"mint it where the cloud refuses, as the North American one does: its owner generates it "
            f"at developer.somfy.com.")
    return value


def lutron_credentials(env_name: str) -> tuple[str, str]:
    """The integration login a route names, or a refusal that says which half is missing."""
    reader = LUTRON_ENV.get(env_name)
    if reader is None:
        raise refusals.NotConfigured(
            f"a route asks for Lutron credentials in {env_name!r} and this application knows "
            f"only " + ", ".join(sorted(LUTRON_ENV)))
    user, password = reader()
    if not user or not password:
        missing = [n for n, v in ((f"{env_name}_USER", user), (f"{env_name}_PASSWORD", password))
                   if not v]
        raise refusals.NotConfigured(
            ", ".join(missing) + " is not set. It carries the RadioRA 2 integration login.")
    return user, password


def ups_daemon(env_name: str) -> str:
    """The daemon's `host[:port]` a UPS route names, or a refusal naming the need."""
    reader = UPS_DAEMON_ENV.get(env_name)
    if reader is None:
        raise refusals.NotConfigured(
            f"a route asks for a UPS daemon in {env_name!r} and this application knows only "
            + ", ".join(sorted(UPS_DAEMON_ENV)))
    v = (reader() or "").strip()
    if not v:
        raise refusals.NotConfigured(f"{env_name} is not set — where the daemon of this UPS sits, "
                            f"`host[:port]`.")
    host, sep, port = v.partition(":")
    if "@" in v or not host or (sep and not port.isdigit()):
        raise refusals.NotConfigured(f"{env_name}={v!r} is not `host[:port]` — the upsd name is the route's "
                            f"gateway_id, never part of the need")
    return v


def nut_command_credentials(env_name: typing.Any) -> tuple[str, str]:
    """The upsd command login a NUT route names, or a refusal that says which half is missing."""
    reader = NUT_COMMAND_ENV.get(env_name)
    if reader is None:
        raise refusals.NotConfigured(
            f"a route asks for a UPS command login under {env_name!r} and this application knows "
            f"only " + ", ".join(sorted(NUT_COMMAND_ENV)) + " — this UPS takes no command")
    user, password = reader()
    missing = [n for n, v in ((f"{env_name}_USER", user), (f"{env_name}_PASSWORD", password))
               if not v]
    if missing:
        raise refusals.NotConfigured(", ".join(missing) + " is not set — the upsd user with instcmds "
                            "rights on this UPS's daemon.")
    return user, password


def wattbox_credentials(env_name: str) -> tuple[str, str]:
    """The WattBox login a route names, or a refusal that says which half is missing."""
    reader = WATTBOX_ENV.get(env_name)
    if reader is None:
        raise refusals.NotConfigured(
            f"a route asks for a WattBox login in {env_name!r} and this application knows only "
            + ", ".join(sorted(WATTBOX_ENV)))
    user, password = reader()
    missing = [n for n, v in ((f"{env_name}_USER", user), (f"{env_name}_PASSWORD", password))
               if not v]
    if missing:
        raise refusals.NotConfigured(", ".join(missing) + " is not set. It carries the WattBox's login.")
    return user, password


def hue_key(env_name: str) -> str:
    """The bridge key named by a route, or a refusal that names what is missing.

    Never a default and never a fallback: an application must not know its environment,
    and a Hue key that silently resolves to the wrong bridge would turn on a light in the
    wrong house.
    """
    reader = HUE_KEY_ENV.get(env_name)
    if reader is None:
        raise refusals.NotConfigured(
            f"a route asks for the Hue key in {env_name!r} and this application knows only "
            + ", ".join(sorted(HUE_KEY_ENV))
        )
    value = reader()
    if not value:
        raise refusals.NotConfigured(
            f"{env_name} is not set. It carries a Philips Hue bridge API key."
        )
    return value


def enphase_credentials(env_name: str) -> tuple[str, str, str]:
    """(user, password, token cache path) for the Enlighten account a route's label names."""
    fn = ENPHASE_ENV.get(env_name)
    if fn is None:
        raise refusals.NotConfigured(f"no Enphase account is declared under the label {env_name!r}")
    return fn()


def enphase_serial(overlay: dict[str, dict[str, dict[str, typing.Any]]]) -> str:
    """The gateway's serial, from the register: the `things` row whose `becomes_device` names the
    device a route of driver `http-enphase` is on. The mint posts no other serial."""
    keys = [k for k, own in overlay["devices"].items()
            if any(r.get("driver") == "http-enphase" for r in own.get("routes") or [])]
    # The device's name as the register serves it: its listed name, else its sweep row's.
    swept = register._sweep_rows() if any(k.startswith(register.MAC_PREFIX) for k in keys) else {}
    names = {overlay["devices"][k].get("name")
             or (swept.get(k[len(register.MAC_PREFIX):].upper()) or {}).get("name") or "" for k in keys}
    for t in register.things():
        if t.get("becomes_device") and t["becomes_device"] in names and t.get("serial"):
            return t["serial"]
    raise refusals.NotConfigured("no things row names the Enphase gateway's device, so the register "
                        "holds no serial for the mint to post")
