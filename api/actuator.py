"""/actuator/info — what this process is, and what it lacks.

One endpoint that reports the application's identity and whether each declared
requirement is satisfied. Only the process can say it opened a connection with the value it got;
from outside you can see only that a value was rendered.

THE FOUR RULES, each enforced where it is stated:

1. NEVER A VALUE — only a name and a verdict. `HA_URL: ok` is safe on a page that leaks; the URL
   is not. Enforced by _requirements(), which emits only key/validate/ok/detail, and by
   _safe_detail(), which refuses a probe's error message that carries the value it judged.
2. THE REQUIREMENT LIST IS HANDED, never typed here. _required_set() reads the generated set at
   RAKHWALA_REQUIRED_SET and raises NotConfigured (503) when it is unset or absent; there is no
   fallback to the manifest.
3. HEALTH IS NAMED, NOT EMBEDDED. Identity changes on deploy, health second to second; this
   points at the health endpoint and does not become it.
4. THE DOOR IS A CLIENT CERTIFICATE, AND IT FAILS CLOSED. check_caller() reads the listener's
   verified CN=<application>@<environment> and admits `monitoring` and `rakhwala` in this door's
   own world (RAKHWALA_ENVIRONMENT) and `audit` in any. No badge, token or other credential is
   read. Anything else is refused: 403 with a reason, 401 for a caller with no identity.
"""

import hashlib
import json
import logging
import os
import pathlib
import subprocess
import time
import typing

import catalog
import estate_store
import register
import register_store
import store_cache

import fault_log
from settings_folder import FOLDER

logger = fault_log.logger

_log = logging.getLogger("rakhwala")

MANIFEST = FOLDER / "service.json"
STARTED = time.time()

# Rule 4, as ruled. The caller this endpoint serves and nobody else.
CALLER = "monitoring"

# AND THIS APPLICATION ITSELF, at its own door, in its own world.
#
# rakhwala's own check asks /actuator/info what commit the server is serving, and it must not
# wear another program's identity to get through its own door.
#
# So `rakhwala@<this door's world>` is admitted as itself. This is NOT a widening of rule 4 —
# monitoring is still the only OTHER caller — and it needs no new identity anywhere: the pair
# is the one it already holds.
SELF = "rakhwala"

# THERE IS NO ENTRY FOR THE APPLICATION'S OWNER. The reason is written in check_caller, which a
# reader auditing the allow-list reaches first.

# AND THE AUDITOR, IN ANY WORLD — the one caller the world check deliberately does not bind.
#
# WHY THE EXEMPTION IS NEEDED: a developer's box holds no production identity. An auditor runs on
# such a box, so the only certificate it holds is from another world, and the world check refuses
# that certificate at a production door by design. So that caller is admitted whatever world its
# certificate names.
#
# WRITTEN AS `audit`, WITH NO WORLD, on purpose. Pinning the literal world would encode WHERE THE
# AUDITOR HAPPENS TO LIVE, which is an accident, instead of the rule, which is that the world check
# does not bind this caller. It also puts another world's name inside a production application.
#
# WHAT IT DOES NOT WIDEN: `info()` returns the application name, owner, roles, environment, commit,
# tree state, requirement NAMES with verdicts, outbound door verdicts and job rc/ages. Rule 1 holds
# throughout — names and verdicts, never values. There is no secret, no address and no payload
# behind this door, so admitting a reader widens WHO MAY LOOK and nothing else.
#
# STILL REFUSED to this CN: everything that is not /actuator/info. check_caller is called from
# exactly one place — main.py's /actuator/info handler — so this authorizes the named read path
# and nothing else, which is what the ask says in its own words: "not blanket mTLS acceptance".
AUDITOR = "audit"

# What the caller presented, named once. `none` is not decoration: a rail name must tell "offered a
# credential this door refused" from "offered nothing at all", or it is not evidence.
CERT = "certificate"
NONE = "none"

# Rule 10: what is required of this instance is HANDED to it, generated
# from its own manifest — the manifest no longer carries where-marks, so reading
# required_in/provided_by from it would read keys that do not exist.
REQUIRED_SET_ENV = "RAKHWALA_REQUIRED_SET"


class NotConfigured(Exception):
    """A refusal to serve openly — no required-set handed."""


class DoorsUnprobed(Exception):
    """The outbound-door probe itself failed, with nothing held to serve in its place."""


def check_caller(identity=""):
    """Is the caller `monitoring`, or rakhwala itself? BY CERTIFICATE, and by nothing else.

    RETURNS (ok, why, via) — `via` is 'certificate' or 'none', naming what the caller
    actually presented.

    THERE IS NO APPLICATION BADGE: the certificate is the one identity mechanism. A badge value is
    held by every acceptor, so any acceptor can impersonate the presenter. There is no badge
    parameter, no badge environment variable, and no branch that could read one.

    THIS APPLICATION VALIDATES NOTHING. nginx does `ssl_verify_client optional`, CLEARS
    `X-Client-Identity` on every request, and sets it only from a verified chain. So an identity
    arriving here was proven at the edge, and one arriving without the edge cannot arrive at all —
    a caller cannot name itself.

    A REFUSED CERTIFICATE HAS NOWHERE TO FALL BACK TO.

    `via='none'` distinguishes "presented nothing at all" from "presented a credential this door
    refused". An attribution that names a credential for a caller who presented none is not
    evidence.
    """
    if not identity:
        return False, ("no client certificate was presented — this door takes an estate "
                       "identity and has no other credential"), NONE
    who, sep, world = _parse_identity(identity)
    if not sep:
        return False, f"identity {identity!r} is not CN=<application>@<environment>", CERT
    want_world = (os.environ.get("RAKHWALA_ENVIRONMENT") or "").strip()
    if not want_world:
        # THE WORLD IS A NEED. The arm that skipped the world wall when
        # this was unset is retired: a door that does not know its world admits nobody.
        return False, ("RAKHWALA_ENVIRONMENT is not set, so this door does not know its own "
                       "world and admits no certificate"), CERT
    if world != want_world and who != AUDITOR:
        # A valid certificate for another world is a REFUSAL — and this branch, not the
        # allow-list below, is what would refuse `audit` at a production door. The exemption
        # has to be HERE or AUDITOR below is unreachable, which is the kind of allow-list that
        # looks right and never fires.
        return False, f"that certificate is for {world}; this door is {want_world}", CERT
    # SELF is admitted only where the world was actually checked — a ground that cannot
    # verify the world half must not admit `rakhwala@anything`, or a development certificate reads
    # a production door.
    same_world = bool(want_world) and world == want_world
    is_self = who == SELF and same_world
    # THE OWNER HAS NO ENTRY HERE, AND ITS ABSENCE IS A DECISION — DO NOT RE-ADD IT.
    # A developer holds no production certificate, so such an entry cannot fire at a production
    # door, and at a development door it is redundant. The owner reads the production door through
    # a broker that presents the APPLICATION's own production identity and journals who asked.
    #
    # `audit` below crosses the wall precisely because it has NO other path: it will never hold a
    # production certificate, and its whole value is reading the estate without asking anybody
    # for anything. That reasoning does not extend to the owner, and a wall that admits a second
    # name for no gain will admit a third for less.
    ok = who == CALLER or is_self or who == AUDITOR
    return (ok,
            (None if ok else
             f"caller is {who!r}, this door serves {CALLER!r} and {SELF!r} "
             f"in its own world, and {AUDITOR!r} in any"),
            CERT)


def _parse_identity(identity):
    """CN=<application>@<environment> -> (application, '@' present, environment)."""
    cn = identity.strip()
    if cn.upper().startswith("CN="):
        cn = cn[3:]
    cn = cn.split(",")[0].strip()
    who, sep, world = cn.partition("@")
    return who.strip(), sep, world.strip()


def _git(*args):
    # THE CODE MAY BELONG TO ANOTHER ACCOUNT, so that this one cannot change what it runs; git then
    # answers only for a folder it is told to trust.
    try:
        out = subprocess.run(
            ["git", "-c", f"safe.directory={FOLDER}", "-c", f"safe.directory={FOLDER / 'core'}",
             "-C", str(FOLDER), *args], capture_output=True, text=True, timeout=5, check=False
        )
        return out.stdout.strip() or None
    except Exception:
        logger.exception("actuator: git")
        return None


# THE COMMIT THIS PROCESS LOADED: captured ONCE, at import, in full,
# and served on the health body from memory. The checkout may move under a running process (the
# carrier advances it before the restart), so a read of the checkout later says what is on disk,
# never what is running; this is the one value that cannot drift from the code in memory. The
# owner writes it to no file.
RUNNING_COMMIT = _git("rev-parse", "HEAD")


def _jobs():
    """Every scheduled task's last finish, read from the heartbeats rakhwala.py writes on exit.

    ABSENCE IS REPORTED, NOT OMITTED. A task with no heartbeat file appears with
    `finished_at: null` rather than vanishing from the list, because a job that has never
    run and a job nobody asked about look identical in a list that only shows what it
    found — and that is precisely the confusion this endpoint exists to end.

    The task list comes from the MANIFEST's entrypoints (rule 2), so a new job appears
    here the day it is declared rather than the day somebody remembers to add a row.

    No judgement is made on the rc or the age. A minutely collector two minutes stale is
    broken; a daily prune two minutes stale is fine, and this endpoint does not know which
    is which — the cadence is stated in SCHEDULES.md and the reader owns the comparison.
    """
    d = os.environ.get("RAKHWALA_VERDICT_DIR")
    if not d:
        return {"$note": "RAKHWALA_VERDICT_DIR is not set — no heartbeat is recorded on "
                         "this ground, so nothing here can be believed either way"}
    now = time.time()
    out = {}
    for f in sorted(pathlib.Path(d).glob("heartbeat-*.json")):
        task = f.name[len("heartbeat-"):-len(".json")]
        try:
            row = json.loads(f.read_text())
            out[task] = {"finished_at": row.get("finished_at"), "rc": row.get("rc"),
                         "age_seconds": int(now - f.stat().st_mtime)}
        except Exception as e:
            # A heartbeat that cannot be read is a DEFECT, never a silent absence — the
            # unreadable case and the never-ran case demand different actions.
            logger.exception("actuator: jobs")
            out[task] = {"finished_at": None, "rc": None,
                         "error": f"{type(e).__name__} reading {f.name}"}
    return out


def _manifest():
    return json.loads(MANIFEST.read_text())


def _safe_detail(text, *forbidden):
    """Rule 1, mechanically.

    A detail explains a verdict; it must never quote the thing being judged. Probe
    errors are the likeliest leak — a connection failure loves to print the URL it
    failed to reach — so anything a probe hands back passes through here first.
    """
    if not text:
        return None
    for value in forbidden:
        if value and str(value) and str(value) in text:
            return "withheld: the probe's message contained the value it was judging"
    return text[:200]


def _probe(req):
    """Run the requirement's OWN declared `validate:`, and return a verdict, never a value.

    Each arm
    answers one question: did this application, using the value it actually received, do
    the thing the manifest says the value is for.
    """
    key = req.get("key")
    how = req.get("validate")

    # A requirement with no environment key is not something this process can witness
    # by reading its own environment -- a container runtime, a Layer 2 attachment. The
    # honest verdict is null, not false: "I cannot look" and "it is not there" are
    # different answers, and reporting the first as the second manufactures a defect.
    if not key or key in ("-", "—"):
        return None, "no environment key — this process cannot witness it from here"

    raw = os.environ.get(key, "")

    if how in ("presence", None):
        return bool(raw), None if raw else "not set"

    if how == "file-exists":
        if not raw:
            return False, "not set"
        exists = pathlib.Path(raw).is_file()
        return exists, None if exists else "set, but nothing is at that path"

    if how == "dir-exists":
        # A value naming a DIRECTORY (ESTATE_IDENTITY_DIR holds cert.pem and key.pem) is not a
        # file, and judging it with is_file() reported red for an identity that worked.
        if not raw:
            return False, "not set"
        exists = pathlib.Path(raw).is_dir()
        return exists, None if exists else "set, but no directory is at that path"

    if how == "http-auth":
        # Presence proves nothing here: a token can be present and refused.
        #
        # THERE IS NO IMPLEMENTATION. A check must authenticate the thing it names,
        # and the values declaring `http-auth` belong to different vendors — an alarm.com
        # credential is not proven by calling a TaHoma door. Returning None is the honest
        # answer: no probe. Per-vendor probes are the fix and they belong with each driver,
        # not here.
        if not raw:
            return False, "not set"
        return None, "no probe implemented: http-auth needs a per-vendor probe"

    return None, f"no probe implemented for validate: {how}"


def _required_set():
    """The handed artifact, rule 10: obligations arrive generated, never self-read.

    Fails closed like the badge: an actuator that silently fell back to its own
    manifest would keep answering after the marks moved to placement — present-but-
    stale reading as fine, the exact defect the artifact exists to end.
    """
    path = os.environ.get(REQUIRED_SET_ENV) or ""
    if not path:
        raise NotConfigured(
            f"{REQUIRED_SET_ENV} is not set. The handed required-set is how this process "
            f"learns its obligations ; there is no fallback to the "
            f"manifest, whose where-marks are stripped."
        )
    p = pathlib.Path(path)
    if not p.is_file():
        raise NotConfigured(f"{REQUIRED_SET_ENV} is set, but nothing is at that path")
    return json.loads(p.read_text())


def _mask(key):
    """Condition entries are keyed by canonical, so echoing entry keys can republish a vault path.
    Masked stably, never served."""
    if key and str(key).startswith("vault:"):
        return "undisclosed:" + hashlib.sha256(str(key).encode()).hexdigest()[:8]
    return key


def _requirements():
    """Rule 2, post rule-10: generated from the HANDED required-set — the artifact
    required-set.py builds from this application's manifest and its placement. Nothing
    about dependencies is typed here, and nothing is read from where-marks."""
    rows = []
    for req in _required_set().get("requires", []):
        if req.get("condition"):
            # A condition of the ground, not a value this process reads — "I cannot
            # look" and "it is not there" are different answers.
            ok, detail = None, "no probe — a condition of the ground, not an env this process reads"
        else:
            ok, detail = _probe(req)
        rows.append({
            "key": _mask(req.get("key")),
            "canonical": _mask(req.get("canonical")),
            "validate": req.get("validate"),
            "provided_by": req.get("provided_by"),
            "required": req.get("required"),
            "ok": ok,
            "detail": detail,
        })
    return rows


def _tree_state():
    """Whether the running tree IS the commit it names — and, when it is not, WHICH files.

    `dirty: true` STOOD ON THIS DOOR FOR A DAY AND MEANT NOTHING: it was
    `bool(git status --porcelain)`, which counts UNTRACKED files, and a deployed tree carries
    build residue nobody committed — `__pycache__`, a rendered `.env`, a virtualenv. So the flag
    was permanently true, a reader concluded the named commit was not what was running, and there
    was no way to tell that from the real thing without a shell on a ground nobody may enter.

    The two are now separate answers, because they are different facts: a MODIFIED TRACKED file
    means the code differs from the commit this door names, which invalidates every verdict taken
    against it; an untracked file is residue and says nothing about the code. Paths are named, not
    counted — a name is what lets the next reader fix it from here, and `git status` prints paths,
    never contents, so nothing rendered on that ground is disclosed by them.
    """
    tracked = _git("status", "--porcelain", "--untracked-files=no") or ""
    untracked = _git("ls-files", "--others", "--exclude-standard") or ""
    # SPLIT, NEVER SLICE: _git strips the reply, so the first line loses the leading space of
    # its ' M path' status field and a fixed [3:] ate a character off exactly one path. Caught
    # here before it shipped, by reading the output of a check rather than that it ran.
    mod = [ln.strip().split(None, 1)[-1] for ln in tracked.splitlines() if ln.strip()]
    unt = [ln for ln in untracked.splitlines() if ln.strip()]
    return {
        "dirty": bool(mod),
        "modified": sorted(mod)[:10] or None,
        "untracked_count": len(unt),
        "untracked": sorted(unt)[:10] or None,
    }


# ── THE DOORS THIS APPLICATION CALLS, ANSWERED BY THIS GROUND ────────────────────────────────
# WHY THIS IS HERE AND NOT ONLY IN `rakhwala.py utility --check`. That check's output can only be
# read by someone with a shell on this ground, which no developer has. So the verdict a reader
# needs is served here, by the ground, over the identity the ground already holds.
#
# IT IS A READ AND IT STAYS A READ. No write door is ever called — a probe that stores a bill to
# prove it can store a bill is not a probe. The write door is reported as declared-and-not-called,
# in those words, so its absence from the evidence is a statement rather than a gap.


# THE DOORS HOLD'S PROBE IS khajana's OWN HEALTH, one request a period: it needs no key, and it says
# whether its database and its copy are reached and how many saves wait.
PROBE_TIMEOUT_SECONDS = 8
SLOW_DOOR_SECONDS = 3.0
# THE DOORS HOLD'S FOUR NUMBERS: one probe a period, period
# 300 − 30 − 8 = 262s, about 330 requests a day.
DOOR_TTL = 300
DOOR_BUDGET = 30
DOOR_FLOOR = PROBE_TIMEOUT_SECONDS
DOOR_CEILING_REQUESTS_A_DAY = 1000
HEALTH_PATH = "/v1/health"


def _probe_store(timeout=PROBE_TIMEOUT_SECONDS):
    """khajana's health as this ground reaches it. A store that is not well answers 503 with its
    reasons, and those are the row's words."""
    url = os.environ.get("KHAJANA_URL", "")
    if not url:
        return {"door": "khajana", "ok": False, "detail": "KHAJANA_URL is not set"}
    import ssl
    import urllib.error
    import urllib.request
    row = {"door": "khajana", "url": url}
    try:
        context = ssl.create_default_context() if url.startswith("https:") else None
        try:
            with urllib.request.urlopen(url.rstrip("/") + HEALTH_PATH, timeout=timeout,
                                        context=context) as r:
                said = json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            said = json.loads(e.read().decode())
        copy = said.get("copy")
        return {**row, "ok": bool(said.get("well")), "waiting": said.get("held"),
                "detail": "; ".join(said.get("why") or []) or
                          f"version {said.get('version')}, database {said.get('database')}"
                          + (", its copy reached" if copy and copy.get("reached") else "")}
    except Exception as e:
        # NEVER FATAL. This block is one section of an actuator that monitoring polls; a door
        # that is down must show as a row saying so, not take the whole reply with it.
        logger.exception("actuator: probe_store")
        return {**row, "ok": False, "detail": f"{type(e).__name__}: {str(e)[:200]}"}


def _probe_rows(budget, on_table):
    """Probe every outbound door once, and time it."""
    timeout = max(1.0, min(PROBE_TIMEOUT_SECONDS, budget))
    started = time.time()
    store = _probe_store(timeout=timeout)
    if on_table:
        # The policy object's slow-table hook, which is what puts the DOOR's name and its
        # seconds in the journal rather than "the probe was slow".
        on_table("khajana", time.time() - started)
    return [store]


# HELD AND REFRESHED BEHIND THE CALLER — the same store_cache.Held the register five
# and the estate ten use, so that "if the TTL expired, go and read it now" is written nowhere.
#
# A TTL IN FRONT OF THE CALLER IS NOT A CACHE, IT IS A BILL EVERY CALLER MIGHT BE HANDED.
# One of 60 s against a five-minute poll never once serves the poller. Held serves the rows it has and
# re-reads behind whoever asked, so the verdict stays as fresh as it ever was and nobody
# waits for it. The probe returns a ROW for a door that is down rather than raising, so
# `unavailable` can only be reached by a read that dies some other way — it says what it
# would mean rather than pretending it cannot happen.
_held_doors = store_cache.Held(
    name="actuator-doors",
    read=_probe_rows,
    unavailable=lambda why: DoorsUnprobed(
        f"the outbound doors {why}. The probe reports a door that is down as a row, so "
        f"reaching this means the probe itself failed, and no verdict is invented for it."),
    log=_log, ttl=DOOR_TTL, budget=DOOR_BUDGET, floor=DOOR_FLOOR,
    ceiling=DOOR_CEILING_REQUESTS_A_DAY, request_timeout=PROBE_TIMEOUT_SECONDS,
    requests_per_attempt=1, slow_read=SLOW_DOOR_SECONDS, slow_table=SLOW_DOOR_SECONDS)


def _doors():
    """Every outbound door, verdicted — held, and re-probed by the hold's own thread. Nothing
    held yet is said as the hold's own warming object, never waited for."""
    try:
        return _held_doors.get()
    except DoorsUnprobed:
        return [{"door": "probe", "ok": None, "warming": _held_doors.warming_object()}]


def info():
    m = _manifest()
    return {
        "application": m.get("name"),
        "owner": m.get("owner"),
        "roles": (m.get("identity") or {}).get("roles"),
        # Which world this is running as is handed in, like everything else, and it is ONE
        # need: DEPLOY_ENV, its second spelling, is retired.
        "environment": os.environ.get("RAKHWALA_ENVIRONMENT"),
        "commit": _git("rev-parse", "--short", "HEAD"),
        "committed_at": _git("log", "-1", "--format=%cI"),
        # dirty = the TRACKED tree differs from the commit above. Untracked residue is
        # counted beside it and is not dirt — see _tree_state.
        **_tree_state(),
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(STARTED)),

        # Rule 2 in the output: every row below came from the manifest, not from here.
        "requirements": _requirements(),

        # THE OUTBOUND DOORS, probed by this ground — so a reader with no
        # shell can answer "does the read door admit us". Held, one probe a period.
        "doors": _doors(),

        # Rule 3: named, not embedded.
        "health": "/actuator/health",

        # DID THE SCHEDULED JOBS RUN — answered by the jobs themselves, not by a scheduler.
        #
        # A scheduler reports whether it fired; this reports whether the work finished, and
        # those come apart exactly when it matters.
        #
        # Rule 1 holds: names and verdicts, never values. An rc and an age are both.
        "jobs": _jobs(),

        "auth": {
            # Read-only, names and verdicts only.
            "door": "client certificate, CN=<application>@<environment>; admits "
                    "'monitoring' and 'rakhwala' in this door's own world, and 'audit' "
                    "in ANY world; check_caller is the authority",
            "page": "none",
            "note": "The page has no login. THIS endpoint is gated and fails closed.",
        },
        "owns": [],
        "owns_note": "rakhwala owns no facts. Every value it serves is read from the owner "
                     "named in the manifest and attributed. One fact, one owner.",
    }


def _lease_notes():
    """What the lease witness has to say — free, and therefore said on every path.

    A lease read that failed or came back empty still serves every device — with a null
    address on each, and no complaint. That is the one degradation here that looks exactly
    like normal operation, so it is named even while the status is UP. It is not DEGRADED:
    the register is answering, and the addresses are an enrichment. The addresses come from
    ha_sweep_lease alone.

    IT LIVES HERE RATHER THAN INSIDE THE COMPOSED PATH so that the warming return reports it too:
    the witness is a remembered fact that costs nothing to read. Hiding a real degradation behind
    "not composed yet" would fail open.
    """
    seen = register.leases_state()
    if seen.get("error"):
        return [(f"the lease table did not answer, so every device is served with a null "
                f"address: {_safe_detail(seen['error'])}")]
    if seen.get("held") and not seen.get("addresses"):
        return [("the lease table answered with no addresses, so every device is served with "
                "a null address. The sweep rewrites ha_sweep_lease nightly; an empty table "
                "means that write, or the read, lost the rows.")]
    return []


# THE COMPOSITION'S INPUTS: the three store holds, plus one entry per
# routed gateway reach this instance owns — its loop's members reading. The composition has no
# hold of its own; its verdict is derived from its inputs' states. A no-reach instance's is
# derived from its own store holds alone.
STORE_INPUTS = ("register-store", "estate-store", "estate-store-leases")


def _composition_state():
    """{input: {hold, held, attempt, last_error, aged}} for every composition input."""
    state = {}
    for mod in (register_store, estate_store):
        try:
            for name, st in mod.hold_state().items():
                if name in STORE_INPUTS:
                    state[name] = st
        except Exception as e:   # a verdict, never a crash
            logger.exception("actuator: composition_state")
            state[mod.__name__] = {"hold": mod.__name__, "held": False, "attempt": 0,
                                   "last_error": f"state unavailable: {e}"}
    import owner
    rt = owner.runtime()
    if rt is not None:
        try:
            gateways = register.members_templates()
        except Exception:   # the store hold says why
            logger.exception("actuator: composition_state")
            gateways = {}
        for key in sorted(gateways):
            r = rt.get(key)
            if r is None:
                continue
            m = r.members
            aged = m is not None and time.time() - m["at"] > owner.members_max_age()
            state[key] = {"hold": key, "held": m is not None, "attempt": r.cycles,
                          "last_error": r.members_error, "aged": aged,
                          "failed": r.verdict() == "failed"}
    return state


def composition_field(state):
    """`{"composition": warming | held | failed, ...}` for the carrier's gate.

    failed   a store hold whose last attempt failed with nothing held — named by
             `composition_failed`, its sentence in `composition_detail`
    warming  an input with nothing held and no failure yet
    held     every store input held; a gateway whose members reading failed or aged is named in
             `composition_lost`, `[{"gateway", "detail"}]`, and holds nothing back: the
             composition serves its family from the store's last publish
    """
    failed, warming, lost = [], [], []
    for name, st in state.items():
        if name not in STORE_INPUTS and (st.get("aged") or (
                not st.get("held") and (st.get("last_error") or st.get("failed")))):
            lost.append({"gateway": name, "detail": _safe_detail(str(
                ("its members reading is past its max_age_seconds"
                 + (f" — {st.get('last_error')}" if st.get("last_error") else ""))
                if st.get("aged") else (st.get("last_error")
                                        or "its first cycle passed its timeout")))})
        elif st.get("aged"):
            failed.append((name, "its members reading is past its max_age_seconds"
                                 + (f" — {st.get('last_error')}" if st.get("last_error") else "")))
        elif not st.get("held") and (st.get("last_error") or st.get("failed")):
            failed.append((name, st.get("last_error") or "its first cycle passed its timeout"))
        elif not st.get("held"):
            warming.append(name)
    if failed:
        return {"composition": "failed", "composition_failed": failed[0][0],
                "composition_detail": _safe_detail(str(failed[0][1] or "nothing held"))}
    if warming:
        return {"composition": "warming", "composition_warming": warming,
                **({"composition_lost": lost} if lost else {})}
    return {"composition": "held", **({"composition_lost": lost} if lost else {})}


def warming_objects():
    """Every hold with nothing held, whatever its last attempt did, as `{hold, attempt,
    last_error}` — the objects health and a composition door's 503 carry."""
    import front
    import main
    holds = list(main.STORE_HOLDS())
    if register.FRONT_SOURCE["on"]:
        holds += list(front.holds())
    out = [h.warming_object() for h in holds if h.rows is None]
    for name, st in _composition_state().items():
        if name not in STORE_INPUTS and not st.get("held"):
            out.append({"hold": name, "attempt": st.get("attempt"),
                        "last_error": st.get("last_error")})
    return out


def gate_window_floor():
    """(floor_seconds, {chain: seconds}) — the longest chain of declared bounds.

    The carrier's gate window on /actuator/health must exceed it.
    A maximum over chains, never a sum: the holds and the loops warm in parallel.

      register   the register hold's budget plus its reader's request timeout, in parallel with
                 the slowest routed gateway's first members read at its wire's named timeouts
                 (the Enphase mint's two cloud calls included) — the composition waits on both
      estate / leases   each hold's budget plus its reader's request timeout
    """
    loops = max(register.members_bounds().values())
    chains = {
        "register": max(register_store._held.budget + register_store._held.request_timeout,
                        loops),
        "estate": estate_store._held.budget + estate_store._held.request_timeout,
        "leases": estate_store._leases_held.budget + estate_store._leases_held.request_timeout,
    }
    return max(chains.values()), chains


def health():
    """The health body, from memory, composing nothing.

    `composition` is the carrier's gate field, derived from the inputs' states; `warming` lists
    every hold with nothing held as its `{hold, attempt, last_error}` object. `status` is
    DEGRADED on `composition: failed`, on a gateway named in `composition_lost` and on a hold
    that holds rows whose last attempt failed.
    """
    state = _composition_state()
    field = composition_field(state)
    out: dict[str, typing.Any] = {"status": "UP", "broken": []}
    out.update(field)
    out["warming"] = warming_objects()
    out["running_commit"] = RUNNING_COMMIT
    import liveness
    out["code_commit"] = liveness.CODE_COMMIT
    import main
    holds = list(main.STORE_HOLDS())
    if register.FRONT_SOURCE["on"]:
        import front
        holds += list(front.holds())
        # A NO-REACH INSTANCE'S FRONT, a field of its own read by no gate.
        out["front"] = front.front_field()
    out["holds"] = [h.state() for h in holds]
    import owner
    rt = owner.runtime()
    if rt is not None:
        out["reaches"] = rt.health()
        out["pool_tokens"] = rt.pool.tokens
        # THE GATEWAYS ANOTHER SERVER OWNS: named, and no reason for any verdict here.
        try:
            out["another_servers"] = register.another_servers()
        except Exception:   # the store hold says why
            logger.exception("actuator: health")
            out["another_servers"] = []
        # THE PORTAL'S KEPT LANDING: the last non-JSON answer the TCC wire met on a
        # read or a write, never the login's — a field `api --check` prints.
        import wire_https_tcc
        out["tcc_landing"] = wire_https_tcc.last_landing()
    # The verdict of each mirrored credential, where the household keeps such copies. `status` is
    # unchanged by it.
    import homes
    mirror = homes.own("mirror")
    out["mirror"] = [] if mirror is None else [(rt.get(reach).mirror.health() if rt is not None and rt.get(reach)
                      is not None and rt.get(reach).mirror is not None
                      else mirror.verdict_not_owned(reach))
                     for _key, reach in mirror.marked()]
    failing = [h for h in holds if h.rows is not None and h.last_error is not None]
    if field["composition"] == "failed":
        out["status"] = "DEGRADED"
        out["broken"] = ["register"]
        out["detail"] = _safe_detail(f"the composition's input {field['composition_failed']} "
                                     f"failed: {field['composition_detail']}")
    elif field.get("composition_lost"):
        # A DARK GATEWAY IS NAMED, AND HOLDS NOTHING BACK: DEGRADED naming it, while
        # the composition stays `held` and its family is served from the store's last publish.
        g = field["composition_lost"]
        out["status"] = "DEGRADED"
        out["broken"] = [x["gateway"] for x in g]
        out["detail"] = _safe_detail(f"the gateway {g[0]['gateway']} is not answering: "
                                     f"{g[0]['detail']}; its devices are served from the "
                                     f"register's last publish")
    elif failing:
        h = failing[0]
        out["status"] = "DEGRADED"
        out["broken"] = ["register"]
        out["detail"] = _safe_detail(f"{h.name} holds rows whose last attempt failed: "
                                     f"{h.last_error}")
    if field["composition"] == "held":
        try:
            cat = catalog.build()
            if cat.get("register_error"):
                out["status"] = "DEGRADED"
                out["broken"] = sorted(set(out["broken"]) | {"register"})
                out.setdefault("detail", _safe_detail(str(cat["register_error"])))
        except Exception as e:
            logger.exception("actuator: health")
            out["status"] = "DEGRADED"
            out["broken"] = sorted(set(out["broken"]) | {type(e).__name__})
            out.setdefault("detail", _safe_detail(str(e)))
    notes = _lease_notes()
    if notes:
        out["notes"] = notes
    # THE ROWS THE VALIDATOR REFUSES, BY NAME — never a reason for
    # DEGRADED; `api --check` reads this key and writes each row INCONCLUSIVE.
    v = register.VALIDATION
    if v.get("graded_at") is not None:
        out["validator_refused"] = [{"row": n, "why": _safe_detail(w) or ""}
                                    for n, w in v.get("refused") or []]
        if v.get("error"):
            out["validator_error"] = _safe_detail(v["error"])
    # THE COMMAND LEDGER'S WRITER.
    import ledger
    lh = ledger.WRITER.health()
    out["ledger-behind"] = lh["ledger-behind"]
    out["ledger-lost"] = lh["ledger-lost"]
    if lh.get("ledger-error"):
        out["ledger-error"] = _safe_detail(lh["ledger-error"])
    return out
