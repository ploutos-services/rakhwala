#!/usr/bin/env python3
"""A person's act at /v1/act.

What this proves, against the real door with the device path stubbed below admission:

  adm  a token signed by the configured issuer's key, aud rakhwala, unexpired, holding the role
       operator on client rakhwala, is admitted as `person:<preferred_username>`, and that
       identity is the one the ledger row is written with
  ref  refused `not-admitted`, naming the check, and never reaching the device path: a wrong
       issuer, a wrong audience, an expired token, no operator role, a bad signature, and an
       unset RAKHWALA_OIDC_ISSUER (naming the variable)
  wall a person is admitted without ownership's rakhwala@<world> comparison (the issuer is the
       wall); a bearer is never downgraded to the listener's identity
  cert with no bearer the door is unchanged: an absent identity is `not-admitted` as before
  keys the JWKS comes from the configured issuer's discovery document; an unknown kid refetches once

The RSA key is generated here with `cryptography` (already in the suite's environment); the
code under test verifies in plain Python.

    python3 tests-person-act.py
"""
import asyncio
import base64
import io
import json
import os
import pathlib
import sys
import time
import types

REPO = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(REPO / "api"))

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

ISSUER = "https://door.suite/realms/suite"
os.environ.update(RAKHWALA_ENVIRONMENT="development", RAKHWALA_OWNS_REACHES='["lan:cottage:sony"]',
                  RAKHWALA_REACH_DIRECTORY="{}", RAKHWALA_OIDC_ISSUER=ISSUER)

import act
import acts
import ledger
import main
import ownership
import person

fail = 0


def check(label, ok, detail=""):
    global fail
    print(f"{'ok  ' if ok else 'FAIL'}  {label}" + (f"\n          {detail}" if detail and not ok
                                                    else ""))
    if not ok:
        fail = 1


def b64(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode("ascii")


def intb(i):
    return i.to_bytes((i.bit_length() + 7) // 8, "big")


KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PUB = KEY.public_key().public_numbers()
JWKS = {"keys": [{"kty": "RSA", "kid": "k1", "n": b64(intb(PUB.n)), "e": b64(intb(PUB.e))}]}
DISCOVERY = {"issuer": ISSUER, "jwks_uri": ISSUER + "/protocol/openid-connect/certs"}
fetched = []


def fake_fetch(url):
    fetched.append(url)
    if url == ISSUER + "/.well-known/openid-configuration":
        return DISCOVERY
    if url == DISCOVERY["jwks_uri"]:
        return JWKS
    raise OSError(f"no such door {url}")


person._fetch = fake_fetch


def token(claims=None, kid="k1", key=KEY, **over):
    c = {"iss": ISSUER, "aud": ["rakhwala"], "exp": time.time() + 300,
         "preferred_username": "alex", "resource_access": {"rakhwala": {"roles": ["operator"]}}}
    c.update(claims or {})
    c.update(over)
    h = b64(json.dumps({"alg": "RS256", "kid": kid, "typ": "JWT"}).encode())
    p = b64(json.dumps(c).encode())
    sig = key.sign(f"{h}.{p}".encode(), padding.PKCS1v15(), hashes.SHA256())
    return f"{h}.{p}.{b64(sig)}"


# ── the device path below admission, stubbed: what reaches it, and what the ledger is given ──
reached, recorded = [], []
act.prepare = lambda name, verb, params, **k: {"device": name, "verb": verb, "command": k["command"]}
acts.default_deadline = lambda plan: None


async def fake_entry(plan, wait=None, deadline=None):
    reached.append(plan)
    result = {"accepted": True, "verified": True}
    plan["command"].leaves("ledger", plan["device"], plan["verb"], {}, {})
    plan["command"].answered(result)
    return result

acts.act_entry = fake_entry
ledger.WRITER = types.SimpleNamespace(enqueue=lambda row: recorded.append((row["identity"], row["by"])))
admit_asked = []
real_admit = ownership.admit
ownership.admit = lambda action, identity: admit_asked.append(identity) or real_admit(action,
                                                                                      identity)
ownership.reset()

journal = io.StringIO()


async def post(c, headers=None):
    real = sys.stderr
    sys.stderr = journal
    try:
        return await c.post("/v1/act", json={"device": "TV — Den", "verb": "off",
                                             "by": "front-end"}, headers=headers or {})
    finally:
        sys.stderr = real


def reason(r):
    d = r.json().get("detail") or {}
    return r.status_code, d.get("reason"), d.get("detail") or ""


async def run():
    import httpx
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),
                                 base_url="http://suite") as c:
        r = await post(c, {"Authorization": f"Bearer {token()}"})
        check("adm  a token with operator is admitted, the act reaches the device path",
              r.status_code == 200 and r.json().get("accepted") is True and len(reached) == 1,
              r.text[:300])
        check("adm  the ledger row names the person and the front end's `by`",
              recorded == [("person:alex", "front-end")], str(recorded))
        check("wall ownership's rakhwala@<world> comparison is not asked for a person",
              admit_asked == [], str(admit_asked))
        check("keys the keys came from the configured issuer's discovery document",
              fetched[:2] == [ISSUER + "/.well-known/openid-configuration",
                              DISCOVERY["jwks_uri"]], str(fetched))

        cases = [
            ("a wrong issuer", token(iss="https://elsewhere/realms/production"), "issuer"),
            ("a wrong audience", token(aud=["another-app"]), "audience"),
            ("an expired token", token(exp=time.time() - 5), "expired"),
            ("no operator role", token(resource_access={"rakhwala": {"roles": ["reader"]}}),
             "operator"),
            ("a person who may only look", token(resource_access={"rakhwala": {"roles": ["viewer"]}}), "operator"),
            ("a role on another client only", token(resource_access={"front-end": {"roles":
                                                                                ["operator"]}}),
             "operator"),
            ("a bad signature", token(key=OTHER), "signature"),
            ("a token that is not a JWT", "not-a-jwt", "JWT"),
        ]
        for label, tok, word in cases:
            n = len(reached)
            r = await post(c, {"Authorization": f"Bearer {tok}"})
            code, why, detail = reason(r)
            check(f"ref  {label} is refused not-admitted naming it, never reaching the device",
                  code == 409 and why == "not-admitted" and word in detail and len(reached) == n,
                  r.text[:300])

        # A READ takes the role `viewer` too, and no other: /v1/register is one that asks for a name (who_may.reader).
        os.environ["RAKHWALA_READS"] = "closed"
        for role, past in (("viewer", True), ("operator", True), ("reader", False)):
            r = await c.get("/v1/register", headers={"Authorization": f"Bearer {token(resource_access={'rakhwala': {'roles': [role]}})}"})
            check(f"read a person with the role {role} is {'let in' if past else 'refused'}", (r.status_code != 409) is past, r.text[:300])

        # A bearer is never downgraded: a forged listener header beside a bad token stays refused.
        n = len(reached)
        r = await post(c, {"Authorization": f"Bearer {token(key=OTHER)}",
                           "X-Client-Identity": "CN=rakhwala@development"})
        check("wall a bearer that fails is not downgraded to the listener's identity",
              reason(r)[1] == "not-admitted" and len(reached) == n, r.text[:300])

        # An unknown kid refetches the issuer's documents once, then refuses.
        before = len(fetched)
        r = await post(c, {"Authorization": f"Bearer {token(kid='k9')}"})
        check("keys an unknown kid refetches once and is refused naming the kid",
              reason(r)[1] == "not-admitted" and "k9" in reason(r)[2]
              and len(fetched) - before == 2, f"{fetched[before:]} {r.text[:200]}")


async def away_and_unset():
    import httpx
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),
                                 base_url="http://suite") as c:
        # THE DOOR AWAY: its keys are used for as long as the setting says, and not after.
        def away(url):
            raise OSError("the sign-in door is away")
        person._fetch = away
        read_at = {u: at for u, (at, _d) in person._cache.items()}
        try:
            for said, age, code in ((None, 3500, 200), (None, 3700, 409), ("86400", 86000, 200),
                                    ("86400", 86500, 409), ("60", 50, 200), ("60", 70, 409)):
                os.environ.pop("RAKHWALA_SIGN_IN_KEYS_SECONDS", None)
                if said:
                    os.environ["RAKHWALA_SIGN_IN_KEYS_SECONDS"] = said
                for u, (_at, doc) in list(person._cache.items()):
                    person._cache[u] = (time.monotonic() - age, doc)
                r = await post(c, {"Authorization": f"Bearer {token()}"})
                check(f"keys the door away for {age} s, the setting {said or 'unset'}: "
                      f"{'admitted' if code == 200 else 'refused'}", r.status_code == code and
                      (code == 200 or "could not be read" in reason(r)[2]), r.text[:300])
            r = await post(c, {"Authorization": f"Bearer {token(exp=time.time() - 5)}"})
            check("keys   ...and a token that has ended is refused all the same",
                  reason(r)[1] == "not-admitted", r.text[:200])
        finally:
            os.environ.pop("RAKHWALA_SIGN_IN_KEYS_SECONDS", None)
            person._fetch = fake_fetch
            for u, (_at, doc) in list(person._cache.items()):
                person._cache[u] = (read_at[u], doc)

        # The issuer unset: every bearer refused, naming the variable.
        os.environ.pop("RAKHWALA_OIDC_ISSUER")
        try:
            r = await post(c, {"Authorization": f"Bearer {token()}"})
        finally:
            os.environ["RAKHWALA_OIDC_ISSUER"] = ISSUER
        check("ref  an unset issuer refuses every bearer, naming RAKHWALA_OIDC_ISSUER",
              reason(r)[1] == "not-admitted" and "RAKHWALA_OIDC_ISSUER" in reason(r)[2],
              r.text[:300])

        # No bearer: the door as it was — no listener identity here, so not-admitted.
        n = len(reached)
        r = await post(c)
        check("cert with no bearer, an absent identity is refused not-admitted as before",
              reason(r)[1] == "not-admitted" and len(reached) == n
              and "identity listener" in reason(r)[2], r.text[:300])

        check("ref  every refusal is a journal line",
              journal.getvalue().count("act refused not-admitted") >= 10,
              journal.getvalue()[-300:])


asyncio.run(run())
asyncio.run(away_and_unset())
sys.exit(fail)
