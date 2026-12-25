#!/usr/bin/env python3
"""A re-authorised Miele seed is used once the cached refresh token is refused.

The cache's refresh token is preferred over MIELE_REFRESH_TOKEN, so without this a dead cached token
would shadow a freshly minted seed for ever. These checks drive api/miele.access_token against a
fake token endpoint and a temporary cache file — no network, no credential.
"""
import json
import pathlib
import sys
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "api"))
import miele  # noqa: E402
import wire  # noqa: E402
import wire_https_miele  # noqa: E402

FAILED = []


def check(what, got, want=True):
    ok = got == want
    print(f"{'ok  ' if ok else 'FAIL'} {what}" + ("" if ok else f" — got {got!r}, want {want!r}"))
    if not ok:
        FAILED.append(what)


def endpoint(live):
    """A token endpoint that accepts only the refresh tokens in `live`, rotating each one."""
    sent = []

    def fake(w, client_id, client_secret, refresh_token):
        sent.append(refresh_token)
        if refresh_token not in live:
            raise miele.RefreshRefused(400, "invalid_grant")
        live.discard(refresh_token)
        nxt = refresh_token + "-next"
        live.add(nxt)
        return {"access_token": "AT-" + refresh_token, "refresh_token": nxt, "expires_in": 3600}
    return fake, sent


# The kind's wire, handed in as the owner hands it; `_refresh` is the suite's, so nothing is sent
# on it.
W = wire_https_miele.new()


def cache_with(path, refresh):
    path.write_text(json.dumps({"access_token": "old", "refresh_token": refresh,
                                "expires_at": time.time() - 10}))


with tempfile.TemporaryDirectory() as d:
    cache = pathlib.Path(d) / "miele.json"

    # 1. The cached token is dead and the seed is new: the seed is spent, and the rotation it
    #    returns becomes the cache's.
    cache_with(cache, "DEAD")
    miele._refresh, sent = endpoint({"SEED"})
    tok = miele.access_token(W, "c", "s", "SEED", str(cache))
    check("a refused cached token falls through to a different seed", sent, ["DEAD", "SEED"])
    check("and the seed's access token is returned", tok, "AT-SEED")
    check("and the rotated token is persisted as the cache's own",
          json.loads(cache.read_text())["refresh_token"], "SEED-next")

    # 2. Next time the cache is live again and the seed is never touched.
    cache_with(cache, "SEED-next")
    miele._refresh, sent = endpoint({"SEED-next"})
    miele.access_token(W, "c", "s", "SEED", str(cache))
    check("a live cached token is used and the seed is not sent", sent, ["SEED-next"])

    # 3. The seed IS the cached token: nothing new to try — the refusal is the reach's red, and
    #    its hour's wait is written with the token.
    cache_with(cache, "SAME")
    miele._refresh, sent = endpoint(set())
    try:
        miele.access_token(W, "c", "s", "SAME", str(cache))
        check("a refusal with no different seed is the reach's red", False)
    except wire.TokenRefused:
        check("a refusal with no different seed is the reach's red", True)
    check("and the same token is not sent twice", sent, ["SAME"])
    check("and the hour's start is written with the token",
          bool(json.loads(cache.read_text()).get("wait_from")), True)

    # 4. A failure that is not a refusal (endpoint down) never spends the seed.
    cache_with(cache, "LIVE")

    def down(w, client_id, client_secret, refresh_token):
        down.sent.append(refresh_token)
        raise miele.WireError("the Miele token endpoint did not answer: timed out")
    down.sent = []
    miele._refresh = down
    try:
        miele.access_token(W, "c", "s", "SEED", str(cache))
        check("an unreachable endpoint is raised", False)
    except miele.WireError:
        check("an unreachable endpoint is raised", True)
    check("and the seed is not spent on it", down.sent, ["LIVE"])

print()
if FAILED:
    print(f"{len(FAILED)} FAILED: {FAILED}")
    sys.exit(1)
print("all miele-seed checks pass")
