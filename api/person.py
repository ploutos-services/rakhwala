"""A person's act at `/v1/act`, and a person's read.

A front end carries the signed-in person: it exchanges the person's door token for one addressed to
`rakhwala` and presents it as `Authorization: Bearer <token>`. This module decides whether that
token admits the person, and nothing else.

THE CHECKS, in order, each refusing with a sentence naming which failed:
  1. `RAKHWALA_OIDC_ISSUER` is set (unset: every bearer is refused, naming the variable);
  2. the token is a JWT whose header names RS256 and a `kid`;
  3. the signature verifies against the key of that `kid`, from the JWKS the CONFIGURED issuer's
     discovery document names (`jwks_uri`) — never an address the token supplies;
  4. `iss` equals the configured issuer, `aud` contains `rakhwala`, `exp` is in the future;
  5. `resource_access.rakhwala.roles` holds a role the door asks for: `operator` to command, `operator` or `viewer` to read.
Admitted, the identity is `person:<preferred_username>`.

THE WORLD WALL IS THE ISSUER. Each world's door realm is its own issuer, so a token from another
world's realm fails check 4; `ownership.admit`'s `rakhwala@<world>` comparison does not apply.

RSA PKCS#1 v1.5 with SHA-256 is verified here in plain Python: no dependency is added for one
modular exponentiation and a byte comparison.
"""
import base64
import hashlib
import json
import os
import threading
import time
import typing
import urllib.request

import fault_log

logger = fault_log.logger

ISSUER_ENV = "RAKHWALA_OIDC_ISSUER"
AUDIENCE = "rakhwala"
ROLE = "operator"
READERS = (ROLE, "viewer")     # who may read; a viewer commands nothing
KEYS_SECONDS = 3600          # where RAKHWALA_SIGN_IN_KEYS_SECONDS is unset
FETCH_TIMEOUT_SECONDS = 10

# DER prefix of a SHA-256 DigestInfo (RFC 8017, EMSA-PKCS1-v1_5).
_SHA256_PREFIX = bytes.fromhex("3031300d060960864801650304020105000420")

_lock = threading.Lock()
_cache: dict = {}          # url -> (fetched_at, document)


class NotAdmitted(Exception):
    """The token does not admit a person; the message names the check that failed."""


def issuer() -> str:
    return (os.environ.get("RAKHWALA_OIDC_ISSUER") or "").strip().rstrip("/")


def keys_seconds(raw: str | None) -> int:
    """RAKHWALA_SIGN_IN_KEYS_SECONDS as a number: how long the sign-in door's keys are used without
    asking it again, so a person's command is admitted while the door is away. ValueError,
    by the setting's name, on anything but a whole number of at least 1."""
    raw = (raw or "").strip()
    if not raw:
        return KEYS_SECONDS
    if not (raw.isascii() and raw.isdigit()) or int(raw) < 1:
        raise ValueError(f"RAKHWALA_SIGN_IN_KEYS_SECONDS is {raw!r} — it is for how many seconds the "
                         f"sign-in door's keys are used, a whole number of at least 1")
    return int(raw)


def _b64(seg: str) -> bytes:
    return base64.urlsafe_b64decode(seg + "=" * (-len(seg) % 4))


def _fetch(url: str) -> typing.Any:
    with urllib.request.urlopen(url, timeout=FETCH_TIMEOUT_SECONDS) as r:
        return json.loads(r.read().decode("utf-8"))


def _cached(url: str, force: bool = False) -> dict[str, typing.Any]:
    now = time.monotonic()
    with _lock:
        hit = _cache.get(url)
    if hit and not force and now - hit[0] < keys_seconds(os.environ.get("RAKHWALA_SIGN_IN_KEYS_SECONDS")):
        return hit[1]
    doc = _fetch(url)
    with _lock:
        _cache[url] = (now, doc)
    return doc


def _key(iss: str, kid: str) -> tuple[int, int]:
    """The RSA key (n, e) of `kid` from the configured issuer's JWKS; one refetch on an unknown kid."""
    for force in (False, True):
        try:
            disc = _cached(f"{iss}/.well-known/openid-configuration", force=force)
            uri = disc.get("jwks_uri")
            if not uri:
                raise NotAdmitted(f"the issuer {iss} publishes no jwks_uri")
            keys = _cached(uri, force=force).get("keys") or []
        except NotAdmitted:
            raise
        except Exception as e:
            logger.exception("person: key")
            raise NotAdmitted(f"the issuer's keys could not be read: {e}") from e
        for k in keys:
            if k.get("kid") == kid and k.get("kty") == "RSA":
                return (int.from_bytes(_b64(k["n"]), "big"), int.from_bytes(_b64(k["e"]), "big"))
    raise NotAdmitted(f"the issuer publishes no RSA key with kid {kid!r}")


def _rsa_verify(n: int, e: int, sig: bytes, signed: bytes) -> bool:
    k = (n.bit_length() + 7) // 8
    if len(sig) != k:
        return False
    em = pow(int.from_bytes(sig, "big"), e, n).to_bytes(k, "big")
    t = _SHA256_PREFIX + hashlib.sha256(signed).digest()
    if k < len(t) + 11:
        return False
    expected = b"\x00\x01" + b"\xff" * (k - len(t) - 3) + b"\x00" + t
    return em == expected


def admit(authorization: str, now: float | None = None, may: tuple[str, ...] = (ROLE,)) -> str:
    """`person:<preferred_username>` for a bearer that admits a person, else NotAdmitted."""
    iss = issuer()
    if not iss:
        raise NotAdmitted(f"{ISSUER_ENV} is unset, so no person's token is admitted")
    scheme, _, token = (authorization or "").strip().partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not token:
        raise NotAdmitted("the Authorization header is not 'Bearer <token>'")
    parts = token.split(".")
    if len(parts) != 3:
        raise NotAdmitted("the bearer is not a JWT (three dot-separated parts)")
    try:
        header = json.loads(_b64(parts[0]))
        claims = json.loads(_b64(parts[1]))
        sig = _b64(parts[2])
    except Exception as e:
        logger.exception("person: admit")
        raise NotAdmitted(f"the bearer does not decode: {e}") from e
    if header.get("alg") != "RS256" or not header.get("kid"):
        raise NotAdmitted(f"the token's header is alg {header.get('alg')!r} kid "
                          f"{header.get('kid')!r}; RS256 with a kid is required")
    # THE ISSUER IS COMPARED BEFORE ANY KEY IS FETCHED: the keys come from the configured issuer only.
    if (claims.get("iss") or "").rstrip("/") != iss:
        raise NotAdmitted(f"the token's issuer {claims.get('iss')!r} is not this world's {iss!r}")
    modulus, exponent = _key(iss, header["kid"])
    if not _rsa_verify(modulus, exponent, sig, f"{parts[0]}.{parts[1]}".encode("ascii")):
        raise NotAdmitted("the token's signature does not verify")
    aud = claims.get("aud")
    auds = aud if isinstance(aud, list) else [aud]
    if AUDIENCE not in auds:
        raise NotAdmitted(f"the token's audience {aud!r} does not contain {AUDIENCE!r}")
    exp = claims.get("exp")
    if not isinstance(exp, (int, float)) or exp <= (time.time() if now is None else now):
        raise NotAdmitted("the token has expired")
    roles = (((claims.get("resource_access") or {}).get(AUDIENCE) or {}).get("roles")) or []
    if not set(may) & set(roles):
        raise NotAdmitted(f"the person holds no {' or '.join(map(repr, may))} role on client {AUDIENCE!r}")
    who = (claims.get("preferred_username") or "").strip()
    if not who:
        raise NotAdmitted("the token names no preferred_username")
    return f"person:{who}"
