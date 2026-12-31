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

import os
import time
import typing

import catalog
import compose
import gateway_members
import standing
import store_cache

import fault_log

logger = fault_log.logger
went_on_logger = fault_log.went_on_logger

Body = dict[str, typing.Any]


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

# THE COMMIT THIS PROCESS LOADED: captured ONCE, at import, in full,
# and served on the health body from memory. The checkout may move under a running process (the
# carrier advances it before the restart), so a read of the checkout later says what is on disk,
# never what is running; this is the one value that cannot drift from the code in memory. The
# owner writes it to no file.
RUNNING_COMMIT = standing._git("rev-parse", "HEAD")


def check_caller(identity: str = "") -> tuple[bool, str | None, str]:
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


def _parse_identity(identity: str) -> tuple[str, str, str]:
    """CN=<application>@<environment> -> (application, '@' present, environment)."""
    cn = identity.strip()
    if cn.upper().startswith("CN="):
        cn = cn[3:]
    cn = cn.split(",")[0].strip()
    who, sep, world = cn.partition("@")
    return who.strip(), sep, world.strip()


# ── THE DOORS THIS APPLICATION CALLS, ANSWERED BY THIS GROUND ────────────────────────────────
# WHY THIS IS HERE AND NOT ONLY IN `rakhwala.py utility --check`. That check's output can only be
# read by someone with a shell on this ground, which no developer has. So the verdict a reader
# needs is served here, by the ground, over the identity the ground already holds.
#
# IT IS A READ AND IT STAYS A READ. No write door is ever called — a probe that stores a bill to
# prove it can store a bill is not a probe. The write door is reported as declared-and-not-called,
# in those words, so its absence from the evidence is a statement rather than a gap.


def info() -> dict[str, typing.Any]:
    m = standing._manifest()
    return {
        "application": m.get("name"),
        "owner": m.get("owner"),
        "roles": (m.get("identity") or {}).get("roles"),
        # Which world this is running as is handed in, like everything else, and it is ONE
        # need: DEPLOY_ENV, its second spelling, is retired.
        "environment": os.environ.get("RAKHWALA_ENVIRONMENT"),
        "commit": standing._git("rev-parse", "--short", "HEAD"),
        "committed_at": standing._git("log", "-1", "--format=%cI"),
        # dirty = the TRACKED tree differs from the commit above. Untracked residue is
        # counted beside it and is not dirt — see _tree_state.
        **standing._tree_state(),
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(STARTED)),

        # Rule 2 in the output: every row below came from the manifest, not from here.
        "requirements": standing._requirements(),

        # THE OUTBOUND DOORS, probed by this ground — so a reader with no
        # shell can answer "does the read door admit us". Held, one probe a period.
        "doors": standing._doors(),

        # Rule 3: named, not embedded.
        "health": "/actuator/health",

        # DID THE SCHEDULED JOBS RUN — answered by the jobs themselves, not by a scheduler.
        #
        # A scheduler reports whether it fired; this reports whether the work finished, and
        # those come apart exactly when it matters.
        #
        # Rule 1 holds: names and verdicts, never values. An rc and an age are both.
        "jobs": standing._jobs(),

        "auth": {
            # Read-only, names and verdicts only.
            "door": "client certificate, CN=<application>@<environment>; admits "
                    "'monitoring' and 'rakhwala' in this door's own world, and 'audit' "
                    "in ANY world; check_caller is the authority",
            "page": "none",
            "note": "The health page is open. THIS endpoint is gated and fails closed.",
        },
        "owns": [],
        "owns_note": "rakhwala owns no facts. Every value it serves is read from the owner "
                     "named in the manifest and attributed. One fact, one owner.",
    }


def _put_holds(out: Body) -> list[store_cache.Held]:
    """What is held in memory, as `holds`; the holds themselves are returned for the verdict."""
    import standing
    holds = list(standing.STORE_HOLDS())
    if compose.FRONT_SOURCE["on"]:
        import front
        holds += list(front.holds())
        # A NO-REACH INSTANCE'S FRONT, a field of its own read by no gate.
        out["front"] = front.front_field()
    out["holds"] = [h.state() for h in holds]
    return holds


def _put_reaches(out: Body) -> None:
    """The gateways this server owns, as `reaches`, and the verdict of each mirrored credential."""
    import owner
    rt = owner.runtime()
    if rt is not None:
        out["reaches"] = rt.health()
        out["pool_tokens"] = rt.pool.tokens
        # THE GATEWAYS ANOTHER SERVER OWNS: named, and no reason for any verdict here.
        try:
            out["another_servers"] = gateway_members.another_servers()
        except Exception:   # the store hold says why
            went_on_logger.exception("actuator: health")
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


def _put_verdict(out: Body, field: Body, holds: list[store_cache.Held]) -> None:
    """DEGRADED, and why: a failed composition, a dark gateway, or a hold whose last attempt failed."""
    failing = [h for h in holds if h.rows is not None and h.last_error is not None]
    if field["composition"] == "failed":
        out["status"] = "DEGRADED"
        out["broken"] = ["register"]
        out["detail"] = standing._safe_detail(f"the composition's input {field['composition_failed']} "
                                     f"failed: {field['composition_detail']}")
    elif field.get("composition_lost"):
        # A DARK GATEWAY IS NAMED, AND HOLDS NOTHING BACK: DEGRADED naming it, while
        # the composition stays `held` and its family is served from the store's last publish.
        g = field["composition_lost"]
        out["status"] = "DEGRADED"
        out["broken"] = [x["gateway"] for x in g]
        out["detail"] = standing._safe_detail(f"the gateway {g[0]['gateway']} is not answering: "
                                     f"{g[0]['detail']}; its devices are served from the "
                                     f"register's last publish")
    elif failing:
        h = failing[0]
        out["status"] = "DEGRADED"
        out["broken"] = ["register"]
        out["detail"] = standing._safe_detail(f"{h.name} holds rows whose last attempt failed: "
                                     f"{h.last_error}")


def _put_catalog(out: Body) -> None:
    """DEGRADED where the composed register does not make a catalogue."""
    try:
        cat = catalog.build()
        if cat.get("register_error"):
            out["status"] = "DEGRADED"
            out["broken"] = sorted(set(out["broken"]) | {"register"})
            out.setdefault("detail", standing._safe_detail(str(cat["register_error"])))
    except Exception as e:
        logger.exception("actuator: health")
        out["status"] = "DEGRADED"
        out["broken"] = sorted(set(out["broken"]) | {type(e).__name__})
        out.setdefault("detail", standing._safe_detail(str(e)))


def _put_refused_rows(out: Body) -> None:
    """The rows the validator refuses."""
    # THE ROWS THE VALIDATOR REFUSES, BY NAME — never a reason for
    # DEGRADED; `api --check` reads this key and writes each row INCONCLUSIVE.
    v = compose.VALIDATION
    if v.get("graded_at") is not None:
        out["validator_refused"] = [{"row": n, "why": standing._safe_detail(w) or ""}
                                    for n, w in v.get("refused") or []]
        if v.get("error"):
            out["validator_error"] = standing._safe_detail(v["error"])


def _put_ledger(out: Body) -> None:
    """How far behind the ledger's writer is."""
    # THE COMMAND LEDGER'S WRITER.
    import ledger
    lh = ledger.WRITER.health()
    out["ledger-behind"] = lh["ledger-behind"]
    out["ledger-lost"] = lh["ledger-lost"]
    if lh.get("ledger-error"):
        out["ledger-error"] = standing._safe_detail(lh["ledger-error"])


def health() -> dict[str, typing.Any]:
    """The health body, from memory, composing nothing.

    `composition` is the carrier's gate field, derived from the inputs' states; `warming` lists
    every hold with nothing held as its `{hold, attempt, last_error}` object. `status` is
    DEGRADED on `composition: failed`, on a gateway named in `composition_lost` and on a hold
    that holds rows whose last attempt failed.
    """
    state = standing._composition_state()
    field = standing.composition_field(state)
    out: dict[str, typing.Any] = {"status": "UP", "broken": []}
    out.update(field)
    out["warming"] = standing.warming_objects()
    out["running_commit"] = RUNNING_COMMIT
    import liveness
    out["code_commit"] = liveness.CODE_COMMIT
    holds = _put_holds(out)
    _put_reaches(out)
    _put_verdict(out, field, holds)
    if field["composition"] == "held":
        _put_catalog(out)
    notes = standing._lease_notes()
    if notes:
        out["notes"] = notes
    _put_refused_rows(out)
    _put_ledger(out)
    return out
