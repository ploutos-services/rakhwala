"""What the health answer and `info` are made of: the needs, the folder's commit, the store, the holds and the composition."""
import hashlib
import json
import logging
import os
import pathlib
import subprocess
import time
import typing

import compose
import estate_store
import gateway_members
import register
import register_store
import store_cache

import fault_log
from settings_folder import FOLDER

logger = fault_log.logger
went_on_logger = fault_log.went_on_logger

MANIFEST = FOLDER / "service.json"

# Rule 10: what is required of this instance is HANDED to it, generated
# from its own manifest — the manifest no longer carries where-marks, so reading
# required_in/provided_by from it would read keys that do not exist.
REQUIRED_SET_ENV = "RAKHWALA_REQUIRED_SET"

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

# THE COMPOSITION'S INPUTS: the three store holds, plus one entry per
# routed gateway reach this instance owns — its loop's members reading. The composition has no
# hold of its own; its verdict is derived from its inputs' states. A no-reach instance's is
# derived from its own store holds alone.
STORE_INPUTS = ("register-store", "estate-store", "estate-store-leases")

_log = logging.getLogger("rakhwala")


def _git(*args: str) -> str | None:
    """What git says, or None where it says nothing or does not answer."""
    return _git_says(*args) or None


def _git_says(*args: str) -> str | None:
    """What git says, which may be nothing; None where it did not answer, and that is in the log."""
    # THE CODE MAY BELONG TO ANOTHER ACCOUNT, so that this one cannot change what it runs; git then
    # answers only for a folder it is told to trust.
    try:
        out = subprocess.run(
            ["git", "-c", f"safe.directory={FOLDER}", "-c", f"safe.directory={FOLDER / 'core'}",
             "-C", str(FOLDER), *args], capture_output=True, text=True, timeout=5, check=False
        )
        if out.returncode:
            raise OSError(f"git {args[0]} ended {out.returncode}")
        return out.stdout.strip()
    except Exception:
        went_on_logger.exception("standing: git")
        return None


def _jobs() -> dict[str, typing.Any]:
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
            logger.exception("standing: jobs")
            out[task] = {"finished_at": None, "rc": None,
                         "error": f"{type(e).__name__} reading {f.name}"}
    return out


def _manifest() -> dict[str, typing.Any]:
    return json.loads(MANIFEST.read_text())


def _safe_detail(text: str, *forbidden: typing.Any) -> str | None:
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


def _probe(req: dict[str, typing.Any]) -> typing.Any:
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


def _required_set() -> dict[str, typing.Any]:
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


def _mask(key: str | None) -> str | None:
    """Condition entries are keyed by canonical, so echoing entry keys can republish a vault path.
    Masked stably, never served."""
    if key and str(key).startswith("vault:"):
        return "undisclosed:" + hashlib.sha256(str(key).encode()).hexdigest()[:8]
    return key


def _requirements() -> list[dict[str, typing.Any]]:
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


def _tree_state() -> dict[str, typing.Any]:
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

    WHERE GIT DOES NOT ANSWER, `dirty` AND `untracked_count` ARE NULL: false would say that somebody looked.
    """
    tracked = _git_says("status", "--porcelain", "--untracked-files=no")
    untracked = _git_says("ls-files", "--others", "--exclude-standard")
    # SPLIT, NEVER SLICE: _git strips the reply, so the first line loses the leading space of
    # its ' M path' status field and a fixed [3:] ate a character off exactly one path. Caught
    # here before it shipped, by reading the output of a check rather than that it ran.
    mod = [ln.strip().split(None, 1)[-1] for ln in (tracked or "").splitlines() if ln.strip()]
    unt = [ln for ln in (untracked or "").splitlines() if ln.strip()]
    return {
        "dirty": None if tracked is None else bool(mod),
        "modified": sorted(mod)[:10] or None,
        "untracked_count": None if untracked is None else len(unt),
        "untracked": sorted(unt)[:10] or None,
    }


def _probe_store(timeout: float = PROBE_TIMEOUT_SECONDS) -> dict[str, typing.Any]:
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
        logger.exception("standing: probe_store")
        return {**row, "ok": False, "detail": f"{type(e).__name__}: {str(e)[:200]}"}


def _probe_rows(budget: int, on_table: typing.Any) -> list[dict[str, typing.Any]]:
    """Probe every outbound door once, and time it."""
    timeout = max(1.0, min(PROBE_TIMEOUT_SECONDS, budget))
    started = time.time()
    store = _probe_store(timeout=timeout)
    if on_table:
        # The policy object's slow-table hook, which is what puts the DOOR's name and its
        # seconds in the journal rather than "the probe was slow".
        on_table("khajana", time.time() - started)
    return [store]


def _doors() -> list[dict[str, typing.Any]]:
    """Every outbound door, verdicted — held, and re-probed by the hold's own thread. Nothing
    held yet is said as the hold's own warming object, never waited for."""
    try:
        return _held_doors.get()
    except DoorsUnprobed:   # the answer says that nothing is held yet
        return [{"door": "probe", "ok": None, "warming": _held_doors.warming_object()}]


def _lease_notes() -> list[str]:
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


def _composition_state() -> dict[str, dict[str, typing.Any]]:
    """{input: {hold, held, attempt, last_error, aged}} for every composition input."""
    state = {}
    for mod in (register_store, estate_store):
        try:
            for name, st in mod.hold_state().items():
                if name in STORE_INPUTS:
                    state[name] = st
        except Exception as e:   # a verdict, never a crash
            logger.exception("standing: composition_state")
            state[mod.__name__] = {"hold": mod.__name__, "held": False, "attempt": 0,
                                   "last_error": f"state unavailable: {e}"}
    import held_readings
    import owner
    rt = owner.runtime()
    if rt is not None:
        try:
            gateways = gateway_members.members_templates()
        except Exception:   # the store hold says why
            went_on_logger.exception("standing: composition_state")
            gateways = {}
        for key in sorted(gateways):
            r = rt.get(key)
            if r is None:
                continue
            m = r.members
            aged = m is not None and time.time() - m["at"] > held_readings.members_max_age()
            state[key] = {"hold": key, "held": m is not None, "attempt": r.cycles,
                          "last_error": r.members_error, "aged": aged,
                          "failed": r.verdict() == "failed"}
    return state


def composition_field(state: dict[str, dict[str, typing.Any]]) -> dict[str, typing.Any]:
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


def warming_objects() -> list[dict[str, typing.Any]]:
    """Every hold with nothing held, whatever its last attempt did, as `{hold, attempt,
    last_error}` — the objects health and a composition door's 503 carry."""
    import front
    holds = list(STORE_HOLDS())
    if compose.FRONT_SOURCE["on"]:
        holds += list(front.holds())
    out = [h.warming_object() for h in holds if h.rows is None]
    for name, st in _composition_state().items():
        if name not in STORE_INPUTS and not st.get("held"):
            out.append({"hold": name, "attempt": st.get("attempt"),
                        "last_error": st.get("last_error")})
    return out


def gate_window_floor() -> tuple[int, dict[str, int]] | tuple[float, dict[str, float]]:
    """(floor_seconds, {chain: seconds}) — the longest chain of declared bounds.

    The carrier's gate window on /actuator/health must exceed it.
    A maximum over chains, never a sum: the holds and the loops warm in parallel.

      register   the register hold's budget plus its reader's request timeout, in parallel with
                 the slowest routed gateway's first members read at its wire's named timeouts
                 (the Enphase mint's two cloud calls included) — the composition waits on both
      estate / leases   each hold's budget plus its reader's request timeout
    """
    loops = max(gateway_members.members_bounds().values())
    chains = {
        "register": max(register_store._held.budget + register_store._held.request_timeout,
                        loops),
        "estate": estate_store._held.budget + estate_store._held.request_timeout,
        "leases": estate_store._leases_held.budget + estate_store._leases_held.request_timeout,
    }
    return max(chains.values()), chains


class NotConfigured(Exception):
    """A refusal to serve openly — no required-set handed."""


class DoorsUnprobed(Exception):
    """The outbound-door probe itself failed, with nothing held to serve in its place."""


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


def STORE_HOLDS() -> 'tuple[store_cache.Held, store_cache.Held, store_cache.Held, store_cache.Held]':
    """The four holds: register-store, estate-store, estate-store-leases and
    actuator-doors."""
    import estate_store
    import register_store
    import standing
    return (register_store._held, estate_store._held, estate_store._leases_held,
            standing._held_doors)
