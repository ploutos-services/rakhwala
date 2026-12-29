"""The SmartThings credential rotates, and a rotation that is not persisted is a dead credential.

Samsung gives two credentials for the same API and only one lasts: a Personal Access Token, which
expires 24 HOURS after it is minted, and an OAuth refresh token, which renews itself for ever. The
driver runs on the second. But SmartThings
grades is not "the token expired", it is:

    the driver refreshes, gets a new token, fails to write it down, and the OLD one keeps working
    for a short grace window. Nothing breaks today. It breaks on some later morning, in a way that
    reads as an outage rather than as the write that was skipped.

Ring's driver already carries that warning in prose. This is the same trap and it is graded here
instead.

Nothing in this file touches Samsung, the network, or the vault: the token endpoint is faked, and
what is being measured is what the driver DOES with the answer.

    python3 tests-smartthings-rotation.py
"""
import json
import os
import pathlib
import sys
import tempfile

sys.path.insert(0, "api")
import urllib.parse

import smartthings
import wire

fail = 0


def check(label, ok, detail=""):
    global fail
    print(f"{'ok  ' if ok else 'FAIL'}  {label}" + (f"\n          {detail}" if detail else ""))
    if not ok:
        fail = 1


class FakeWire:
    """The SmartThings kind's wire, as the owner hands it: every exchange is answered by the
    suite's token endpoint and counted, nothing leaves the box."""

    def __init__(self, answer, sent=None):
        self.answer = answer
        self.calls = []
        self.sent = sent if sent is not None else {}
        self.secrets = wire.Secrets()

    def send(self, cls, method, url, form=None, **_):
        self.calls.append(url)
        if form is not None:
            self.sent["body"] = urllib.parse.urlencode(form)
        return wire.Answer(200, {}, json.dumps(self.answer).encode(), url)


def with_token_endpoint(answer, fn):
    """Run fn(wire) with the OAuth token endpoint answering `answer`."""
    w = FakeWire(answer)
    return fn(w), w.calls


tmp = tempfile.mkdtemp()
CACHE = os.path.join(tmp, "nested", "st-cache.json")   # nested: the driver must create the dir

# ── 1 · A COLD START SEEDS FROM THE VAULT VALUE AND PERSISTS WHAT COMES BACK ──────────────────
ROTATED = {"access_token": "AAA-access-1", "refresh_token": "BBB-rotated-1", "expires_in": 86400}
tok, calls = with_token_endpoint(
    ROTATED, lambda w: smartthings.access_token(w, "SEED-from-vault", CACHE, "cid", "sec"))
check("a cold start refreshes once and returns an access token", tok == "AAA-access-1", tok)
check("  ...and it went to the OAuth token endpoint", calls and calls[0] == smartthings.OAUTH,
      str(calls))
check("  ...and the cache file was created, nested directory and all", os.path.exists(CACHE))
saved = json.loads(pathlib.Path(CACHE).read_text())
check("THE ROTATED REFRESH TOKEN IS WRITTEN DOWN — the whole point of this file",
      saved.get("refresh_token") == "BBB-rotated-1", json.dumps(saved))
check("  ...and the cache is not world-readable", oct(os.stat(CACHE).st_mode)[-3:] == "600",
      oct(os.stat(CACHE).st_mode)[-3:])

# ── 2 · A LIVE CACHE IS USED WITHOUT TOUCHING THE NETWORK ─────────────────────────────────────
tok2, calls2 = with_token_endpoint(
    {"access_token": "SHOULD-NOT-BE-USED", "refresh_token": "x", "expires_in": 1},
    lambda w: smartthings.access_token(w, "SEED-from-vault", CACHE, "cid", "sec"))
check("a valid cached token is served without a refresh", tok2 == "AAA-access-1" and not calls2,
      f"{tok2} after {len(calls2)} call(s)")

# ── 3 · THE SEED IS ONLY A SEED: once the cache holds one, the cache wins ─────────────────────
# Expire the cached access token but leave the rotated refresh token in place, then refresh with a
# DIFFERENT seed. If the driver reached for the seed here it would be using a token SmartThings
# has already invalidated — which is the decay this whole design exists to prevent.
c = json.loads(pathlib.Path(CACHE).read_text())
c["expires_at"] = 0
pathlib.Path(CACHE).write_text(json.dumps(c))
sent = {}


def capture():
    w = FakeWire({"access_token": "AAA-access-2", "refresh_token": "CCC-rotated-2",
                  "expires_in": 86400}, sent)
    return smartthings.access_token(w, "SEED-from-vault", CACHE, "cid", "sec")


tok3 = capture()
check("the refresh uses the CACHED token, never the seed, once one exists",
      "BBB-rotated-1" in sent.get("body", "") and "SEED-from-vault" not in sent.get("body", ""),
      sent.get("body", "")[:120])
check("  ...and the second rotation is persisted too", tok3 == "AAA-access-2"
      and json.loads(pathlib.Path(CACHE).read_text()).get("refresh_token") == "CCC-rotated-2")

# ── 4 · A RESPONSE WITH NO NEW REFRESH TOKEN KEEPS THE OLD ONE ────────────────────────────────
# SmartThings is not documented to do this, but an OAuth server is allowed to. Defaulting to empty
# here would erase a working credential on a perfectly successful refresh.
c = json.loads(pathlib.Path(CACHE).read_text())
c["expires_at"] = 0
pathlib.Path(CACHE).write_text(json.dumps(c))
with_token_endpoint({"access_token": "AAA-3", "expires_in": 86400},
                    lambda w: smartthings.access_token(w, "SEED", CACHE, "cid", "sec"))
check("a refresh that returns no new token keeps the current one, never blanks it",
      json.loads(pathlib.Path(CACHE).read_text()).get("refresh_token") == "CCC-rotated-2",
      json.loads(pathlib.Path(CACHE).read_text()).get("refresh_token"))

# ── 5 · THE CONTROL: an unwritable cache must RAISE, not carry on ─────────────────────────────
# This is the check that makes the rest mean anything. If a failed write were swallowed, every
# assertion above would still pass while the credential quietly died.
c = json.loads(pathlib.Path(CACHE).read_text())
c["expires_at"] = 0
pathlib.Path(CACHE).write_text(json.dumps(c))
raised = None
try:
    with_token_endpoint({"access_token": "A", "refresh_token": "D", "expires_in": 86400},
                        lambda w: smartthings.access_token(w, "S", "/proc/not-writable/st.json",
                                                         "cid", "sec"))
except smartthings.TokenLost as e:
    raised = str(e)
check("A ROTATION THAT CANNOT BE WRITTEN RAISES TokenLost — it is never swallowed",
      raised is not None, "no exception was raised")
check("  ...and the message says why today looks fine and a later morning will not",
      bool(raised) and "grace window" in raised, (raised or "")[:100])

# ── 6 · NO CREDENTIAL AT ALL IS A NAMED REFUSAL, not a crash ──────────────────────────────────
missing = None
try:
    smartthings.access_token(FakeWire({}), "", os.path.join(tmp, "absent.json"), "cid", "sec")
except smartthings.NotAuthorised as e:
    missing = str(e)
check("no seed and no cache refuses by name",
      missing is not None and "no SmartThings refresh token" in missing, (missing or "")[:110])

# ── SEED-FALLBACK ON A REJECTED CACHE TOKEN ──────────────────────────────────────────────────
# A cache holding a token SmartThings now rejects must fall through to the vault seed once. Using
# the seed only when the cache is EMPTY would loop on 400 for ever after a re-mint.
tmp2 = tempfile.mkdtemp()
CACHE2 = os.path.join(tmp2, "st.json")
pathlib.Path(CACHE2).write_text(json.dumps({"refresh_token": "DEAD-cache-token", "access_token": "old", "expires_at": 0}))


class AnsweringWire(FakeWire):
    """A token endpoint that answers per request: `respond(body)` -> (status, payload)."""

    def __init__(self, respond):
        super().__init__({})
        self.respond = respond

    def send(self, cls, method, url, form=None, **_):
        self.calls.append(url)
        status, payload = self.respond(urllib.parse.urlencode(form or {}))
        return wire.Answer(status, {}, json.dumps(payload).encode(), url)


def selective(body):
    if "DEAD-cache-token" in body:
        return 400, {"error": "invalid_grant"}     # the dead cache token
    # the seed refreshes fine
    return 200, {"access_token": "healed-access", "refresh_token": "SEED-rotated-1",
                 "expires_in": 86400}


w2 = AnsweringWire(selective)
tok = smartthings.access_token(w2, "FRESH-seed", CACHE2, "cid", "sec")
check("a REJECTED cache token falls back to the vault seed and heals",
      tok == "healed-access", tok)
check("  ...and the healed token is persisted, so the ground self-heals once",
      json.loads(pathlib.Path(CACHE2).read_text()).get("refresh_token") == "SEED-rotated-1",
      json.loads(pathlib.Path(CACHE2).read_text()).get("refresh_token"))
check("  ...it tried the dead cache FIRST, then the seed (2 calls)", len(w2.calls) == 2,
      len(w2.calls))

# CONTROL: both dead -> the reach's red, naming a re-mint, not an infinite loop
pathlib.Path(CACHE2).write_text(json.dumps({"refresh_token": "DEAD-cache-token", "access_token": "old", "expires_at": 0}))
raised = None
try:
    smartthings.access_token(AnsweringWire(lambda body: (400, {"error": "invalid_grant"})),
                             "DEAD-seed-too", CACHE2, "cid", "sec")
except wire.TokenRefused as e:
    raised = str(e)
check("both cache AND seed dead -> the reach's red naming a re-mint, no loop",
      raised is not None and "BOTH" in raised and "browser approval" in raised, (raised or "")[:80])

print("\nstatus:", "ok" if not fail else "FAILED")
sys.exit(fail)
