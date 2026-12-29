"""What a driver's arm leans on: the wire of its kind, the session its reach holds, and a wire's verdict as the door names it."""
import collections.abc
import contextlib
import importlib
import threading
import types
import typing

import refusals
import wire

import fault_log

if typing.TYPE_CHECKING:
    import wire_http

went_on_logger = fault_log.went_on_logger


# The reach's exchange sets these on the thread that runs the wire call: `provider`, a function
# (sign_in, values) -> the held session object, and `recorder`, the reach's recording.
# Unset, no session is handed and nothing is recorded.
_SESSION = threading.local()

# EACH WIRE KIND'S WIRE MODULE. The table's keys are graded against the schema's `wire` enum
# (tests-wire-dispatch.py) and the walk reads the modules off it. No second copy of it exists.
WIRE_MODULES = {
    "http": "wire_http",
    "udp-gree": "wire_udp_gree",
    "telnet-lutron": "wire_telnet_lutron",
    "tcp-tuya": "wire_tcp_tuya",
    "https-tahoma": "wire_https_tahoma",
    "https-nexia": "wire_https_nexia",
    "https-miele": "wire_https_miele",
    "https-smarthq": "wire_https_smarthq",
    "http-tesla": "wire_http_tesla",
    "http-bluos": "wire_http_bluos",
    "http-samsung": "wire_http_samsung",
    "http-sony": "wire_http_sony",
    "tcp-eiscp": "wire_tcp_eiscp",
    "https-eero": "wire_https_eero",
    "https-rinnai": "wire_https_rinnai",
    "https-thinq": "wire_https_thinq",
    "https-smartthings": "wire_https_smartthings",
    "tcp-screenlogic": "wire_tcp_screenlogic",
    "https-ring": "wire_https_ring",
    "adc": "wire_adc",
    "https-tcc": "wire_https_tcc",
    "http-enphase": "wire_http_enphase",
    "tcp-nut": "wire_tcp_nut",
    "telnet-wattbox": "wire_telnet_wattbox",
}

# EACH DRIVER ROW'S DRIVER MODULE, keyed by driver — the module that parses what its
# kind's wire answers and imports no network client. Graded against the driver rows both ways.
DRIVER_MODULES = {
    "hue": "hue",
    "powerview": "powerview",
    "gree": "gree",
    "lutron-ra2": "lutron",
    "tuya": "tuya",
    "adc": "adc",
    "nexia": "nexia",
    "miele": "miele",
    "ring": "ring",
    "bluos": "bluos",
    "smartthings": "smartthings",
    "samsung": "samsung",
    "sony": "sony",
    "integra": "integra",
    "eero": "eero",
    "rinnai": "rinnai",
    "thinq": "thinq",
    "tesla": "tesla",
    "pentair": "pentair",
    "smarthq": "smarthq",
    "somfy-tahoma": "somfy",
    "https-tcc": "tcc",
    "http-enphase": "enphase",
    "tcp-nut": "nut",
    "tcp-nut-runtime": "nut",
    "telnet-wattbox": "wattbox",
    "telnet-wattbox-outlets": "wattbox",
}

# THE VERBS THAT READ: the state read, the identity read the owner serves as
# `meta`, an account listing, a gateway's members read and a gateway row's own read. Every other
# verb a driver declares writes, and the gate stands in front of it.
READ_VERBS = wire.READ_VERBS

# The door's own `requires` read of `self`, handed to the driver as `reading`
#  so a verb that needs the device's state to pick its wire key opens no read of its
# own. It is NOT a derived value: no param may carry it and no template may name it.
_DOOR_READING = "reading"


def _wire_module(kind: str) -> types.ModuleType:
    return importlib.import_module(WIRE_MODULES[kind])


def _driver_module(name: str) -> types.ModuleType:
    """A driver's module, by the table alone: a name the table does not hold imports nothing."""
    if name not in DRIVER_MODULES:
        raise refusals.Refused("no-such-driver", f"no driver of this program is named {name!r}")
    return importlib.import_module(DRIVER_MODULES[name])


def wire_for(kind: str) -> typing.Any:
    """A wire of `kind` for one exchange, carrying the reach's recorder where the owner set one."""
    return _wire_module(kind).new(getattr(_SESSION, "recorder", None))


def wire_kind(kind: str) -> types.ModuleType:
    """A wire kind's module: its timeouts, exchange counts and declarations."""
    return _wire_module(kind)


def _held_or_new(kind: str, values: dict[str, typing.Any]) -> typing.Any:
    """The reach's held wire where one is handed, else a wire made for this exchange."""
    held = values.get("session")
    return held if held is not None else wire_for(kind)


def _refuse(e: typing.Any) -> 'refusals.Refused':
    """A wire's verdict as the door names it — the wire's own cost carried on the refusal, so the
    owner can tell a lost session from an unanswered read."""
    cost = getattr(e, "cost", None)
    reason = cost if cost in ("session-lost", "locked-out", "token-refused", "token-wait",
                              "sign-in-floor") else "unreachable"
    r = refusals.Refused(reason, str(e))
    r.cost = cost
    r.until = getattr(e, "until", None)
    return r


@contextlib.contextmanager
def named(reasons: dict[type[Exception], str | None]) -> typing.Iterator[None]:
    """A driver's own failures under the door's names, the first class that holds deciding
    (None: the reason it carries itself), and a wire's verdict under its own."""
    failures: tuple[type[Exception], ...] = (*reasons, wire.WireFailure)
    try:
        yield
    except failures as e:
        for kind, reason in reasons.items():
            if isinstance(e, kind):
                raise refusals.Refused(reason or getattr(e, "reason", "unreachable"), str(e)) from e
        raise _refuse(e) from e


def _bearer_session(w: 'wire_http.HttpWire', token: typing.Any, cache_path: str,
                    cache_read: collections.abc.Callable[..., typing.Any],
                    cache_write: collections.abc.Callable[..., typing.Any]) -> 'wire_http.HttpWire':
    """An HTTP kind's wire as a held token session: its bearer, its clock from the cache, and —
    where a bypass minted the token — the mark cleared at the first read answered with it."""
    w.bearer = token
    try:
        state = cache_read(cache_path) or {}
    except Exception:
        went_on_logger.exception("seam: bearer_session")
        state = {}
    w.expires_at = state.get("expires_at") or None
    if state.get("bypass"):
        def clear() -> None:
            cur = cache_read(cache_path) or {}
            if cur.get("bypass") and cur.get("access_token") == token:
                cache_write(cache_path, dict(cur, bypass=False))
        w.on_answered = clear
    return w
