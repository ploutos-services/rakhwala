"""What `api --check` reads off the running server: its health body, and how long each door takes."""
import json
import os
import time
import urllib.error
import urllib.request

import environment
import front
import keep
import keep_wire

import fault_log
from commands.found import Row
from commands.rows import Rows

logger = fault_log.logger

# ---- 5. HOW LONG EACH DOOR TAKES.
#
# A latency instrument that is only a TIMEOUT says pass or hang, nothing in between, and a
# door drifting from 6s to 14s reads green until the day it crosses.
# So this reports each door's wall-clock and FAILS at a THIRD of the timeout its consumer
# allows (drift reads /actuator/info with timeout=15). A third is deliberate: it turns a
# cliff into a slope, so a door that is getting slower is a number days before it is an
# outage. /v1/grid is excluded by name — it reads every device live and its seconds are
# the house answering, not this process waiting.
DOOR_BUDGET_SECONDS = 5.0
CONSUMER_TIMEOUT_SECONDS = 15.0


def ask(rows: Rows) -> None:
    base = (os.environ.get("RAKHWALA_API_URL") or "").rstrip("/")
    if not base:
        rows.row("latency:doors", True,
                 "NOT EXERCISED — RAKHWALA_API_URL is unset, so there is no door to time from here")
        return
    warming = health(rows, base)
    if warming == "composition failed":
        rows.row("latency:doors", True,
                 "NOT EXERCISED — the composition failed (above), so the composition doors "
                 "answer 503 and there is nothing steady to time")
    elif warming and warming != "unreachable":
        rows.row("latency:doors", True,
                 "NOT EXERCISED — this process is still warming (its own /health says the "
                 "register composition has not finished its first read), and a cold store read "
                 "is legitimately tens of seconds. A budget applied here fails a deploy for "
                 "being new, which is exactly what it did once")
    doors(rows, base, warming)


def health(rows: Rows, base: str) -> str | None:
    """Every row the health body gives. Answers why the doors cannot be timed yet, or None.

    NOT WHILE THE PROCESS IS WARMING, AND THIS CHECK LEARNED THAT THE EXPENSIVE WAY.

    The deploy runs `api --check` as its ACCEPTANCE gate seconds after restarting the
    units, when the store holds nothing and /v1/register legitimately takes 45s. A latency
    row failing there rolls back the very deploy that carried it.

    store_cache's own docstring says it in one line: a budget that refuses a read which
    is merely slow is not a fix, it is the outage with a different message. A latency
    budget is a STEADY-STATE instrument and there is exactly one honest thing to say
    inside the warm-up window: not measured yet.

    The process answers that question itself — /health reports whether the composition
    has finished its first read (that row was added the same day) — so this ASKS rather
    than guessing from a clock.
    """
    try:
        try:
            with urllib.request.urlopen(base + "/health", timeout=10.0) as r:
                body = json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            body = json.loads(e.read().decode() or "{}")
        # THE LEASE NOTE IS THE HEALTH BODY'S, read off the lease
        # hold's own state — this check makes no lease read of its own.
        notes = [n for n in body.get("notes") or [] if "lease" in n]
        rows.row("store:leases", not notes, notes[0] if notes else
                 "the lease hold holds addresses (the health body's lease note is empty)")
        # THE WARMING KEY, read as a key: every hold with nothing held.
        for w in body.get("warming") or []:
            rows.row("warming:" + str(w.get("hold")), True,
                     "nothing held, attempt {}{}".format(w.get("attempt"),
                                                   (" — " + str(w.get("last_error"))[:160])
                                                   if w.get("last_error") else ""))
        for r in body.get("reaches") or []:
            reach(rows, r)
        kept(rows, body)
        composition(rows, body)
        validator_and_ledger(rows, body)
        return {"warming": "composition warming", "failed": "composition failed"}.get(body.get("composition"))
    except Exception as e:
        logger.exception("api_check_health: health")
        rows.row("latency:doors", False,
                 f"/health did not answer, so nothing below it can be timed: "
                 f"{type(e).__name__}")
        return "unreachable"


def reach(rows: Rows, r: Row) -> None:
    """EACH REACH'S MEASURED CYCLE BESIDE ITS PERIOD: a cycle longer than the period is red; a reach with no measured cycle
    is NOT EXERCISED, green."""
    c, p = r.get("cycle_seconds"), r.get("period")
    if c is None:
        rows.row("reach:" + str(r.get("reach")), True,
                 "NOT EXERCISED — no measured cycle yet ({})".format(r.get("state")))
        return
    rows.row("reach:" + str(r.get("reach")), p is None or c <= p,
             "cycle {:.1f}s, period {}, {}, depth {}".format(c, (f"{p}s") if p is not None else "underived", r.get("state"),
                r.get("depth")))
    if r.get("meta_unanswered"):
        rows.row("meta:" + str(r.get("reach")), True, "{} device(s) whose identity read has not answered; re-read on "
                 "each answering cycle until it does".format(r.get("meta_unanswered")))
    undeclared = r.get("undeclared") or {}
    if undeclared:
        rows.row("undeclared:" + str(r.get("reach")), True,
                 "{} undeclared served key(s), dropped: {}".format(int(sum(len(v) for v in undeclared.values())),
                    "; ".join(f"{t}: {', '.join(v)}" for t, v in undeclared.items())[:200]))
    if r.get("asleep"):
        rows.row("asleep:" + str(r.get("reach")), True, "{} device(s) asleep: the LAN route went unanswered, "
                 "which a device that sleeps is not red for".format(r.get("asleep")))
    if "history-behind" in r:
        history(rows, r)
    # EACH ACTION'S CEILINGS ON THE REACH: the span, the reach's ceiling with
    # the fair lock's term per take, and `deadline`'s default — or absent, by name.
    for verb, c in (r.get("ceilings") or {}).items():
        rows.row("ceiling:{}:{}".format(r.get("reach"), verb), True,
                 "absent — the reach's listing has not landed, so an act sent with no "
                 "deadline is not dropped" if c == "absent" else
                 "span {}s, ceiling {}s ({} takes × depth {} × {}s), deadline default {}s".format(c["span"], c["ceiling"], c["takes"], r.get("depth"), c["take"],
                    c["deadline_default"]))
    if r.get("token_wait_until"):
        rows.row("token-wait:" + str(r.get("reach")), True,   # a name, no value — pragma: allowlist secret
                 "a refused token or refresh: nothing is sent on the reach until {}".format(r.get("token_wait_until")))
        rows.inconclusive.append("token-wait:" + str(r.get("reach")))   # a name, no value — pragma: allowlist secret
    if r.get("sign_in_floor_until"):
        rows.row("sign-in-floor:" + str(r.get("reach")), True,
                 "a read met the sign-in floor; no sign-in is sent until {}".format(r.get("sign_in_floor_until")))


def history(rows: Rows, r: Row) -> None:
    """THE REACH'S HISTORY WRITER: cycles waiting for the store, cycles a full queue dropped, and a `tz` past its age."""
    # MORE THAN ONE HANG'S WORTH WAITING IS AN OUTAGE, red though nothing is lost
    # yet: the queue is in memory, and a restart loses what it holds.
    behind, depth = r.get("history-behind") or 0, r.get("history-depth-derived")
    rows.row("history:behind:" + str(r.get("reach")), depth is None or behind <= depth,
             "{} cycle(s) wait for the store, of {} the queue holds{}".format(behind, r.get("history-depth"),
                (" — " + str(r.get("history-error"))[:200])
                if r.get("history-error") else ""))
    lost = r.get("history-lost") or 0
    rows.row("history:lost:" + str(r.get("reach")), not lost,
             "none" if not lost else f"{lost} dropped: a cycle by a full queue, or a row "
             "the store refused (`ledger-refused` in the journal)")
    if r.get("history-tz"):
        rows.row("history:tz:" + str(r.get("reach")), False,
                 str(r.get("history-tz"))[:240])


def kept(rows: Rows, body: Row) -> None:
    # THE PORTAL'S KEPT LANDING: the last non-JSON answer the TCC wire met,
    # named by its path where it is neither the sign-in page nor an error page.
    landing = body.get("tcc_landing")
    if landing:
        rows.row("tcc:landing", True, "{} at {} — {}".format(landing.get("path"), landing.get("at"),
                                                        landing.get("kind")))
    if body.get("pool_tokens") is not None:
        rows.row("pool:tokens", True, "{} token(s): the derived depths plus one per store "
                 "hold, no headroom".format(body.get("pool_tokens")))
    # WHAT THE STORE TOOK WHILE ITS DATABASE WAS AWAY AND COULD NOT KEEP AFTERWARDS: it was
    # answered `saved`, so nothing else would ever say it was not.
    try:
        clashed = keep.clashed("api")
        rows.row("store:clashed", not clashed, "none" if not clashed else
                 f"{len(clashed)} held save(s) were not kept: {str(clashed[:3])[:300]}")
    except (keep_wire.KeepError, environment.StoreWorldRefusal) as e:
        rows.row("store:clashed", True, f"not asked — {str(e)[:200]}")
    for m in body.get("mirror") or []:
        rows.row("mirror:" + str(m.get("reach")),
                 m.get("verdict") not in ("local-only", "mismatch"),
                 "{} (calls {}, pages {})".format(m.get("verdict"), m.get("calls"),
                                              m.get("pages")))
    # A NO-REACH INSTANCE'S FRONT: its composition doors are timed only
    # while `front: held`; otherwise they are NOT EXERCISED naming it, rc 3.
    if "front" in body:
        rows.row("front", True, str(body.get("front")))
        if body.get("front") != "held":
            rows.inconclusive.append("front")


def composition(rows: Rows, body: Row) -> None:
    # THE COMPOSITION'S VERDICT IS A FIELD, read as one — never a sentence
    # grepped out of the notes.
    comp = body.get("composition")
    # `failed` IS THE INCONCLUSIVE ARM, NOT THE GROUND'S RED: a
    # gateway or a store hold did not answer, or the store does not yet hold what the
    # register job writes — the job runs after the gate, so failing here would roll the
    # deploy back over rows only the deployed code can write. rc 3.
    if comp == "failed":
        rows.inconclusive.append("composition")
    if body.get("another_servers"):
        rows.row("another-servers", True, "{}: {}".format(
                 "gateways this server does not own",
                 ", ".join(x.get("reach", "?") for x in body["another_servers"])))
    rows.row("composition", comp in ("held", "warming", "failed"),
             f"{comp}" + (f" — {body.get('composition_failed')}: "
                          f"{body.get('composition_detail')}" if comp == "failed" else "")
             + (f" (warming: {', '.join(body.get('composition_warming') or [])})"
                if comp == "warming" else "")
             + (f"; a gateway not answering, its family served from the last publish: "
                f"{', '.join(x.get('gateway', '?') for x in body['composition_lost'])}"
                if body.get("composition_lost") else ""))


def validator_and_ledger(rows: Rows, body: Row) -> None:
    # A ROW THE VALIDATOR REFUSES IS INCONCLUSIVE, BY NAME, NEVER FAIL.
    # The owner serves the composition and names the rows on its health body; the rows
    # that turn the validator green are the `register` job's corrections, which run past
    # this gate — so a refused row is the store behind its corrections, or a curated
    # cell out of its enum, and never this ground's red.
    for v in body.get("validator_refused") or []:
        name = "validator:" + str(v.get("row"))
        rows.inconclusive.append(name)
        rows.row(name, True, "the store's row is refused: " + str(v.get("why"))[:240])
    if body.get("validator_error"):
        rows.row("validator", True, "did not run on the owner: "
                 + str(body.get("validator_error"))[:240])
    # THE COMMAND LEDGER'S WRITER: accepted acts whose rows
    # wait for the store, and rows a full queue lost to the journal.
    if "ledger-behind" in body:
        rows.row("ledger:behind", True, "{} row(s) wait for the store{}".format(body.get("ledger-behind"),
                    (" — " + str(body.get("ledger-error"))[:200])
                    if body.get("ledger-error") else ""))
        lost = body.get("ledger-lost") or 0
        rows.row("ledger:lost", not lost,
                 "none" if not lost else f"{lost} row(s) lost to a full queue — each is written "
                 "whole to the journal as `ledger-lost`, to be imported")


def doors(rows: Rows, base: str, warming: str | None) -> None:
    """Time each door, once the process is steady."""
    slow, unreachable = [], []
    front_dark = "front" in rows.inconclusive
    if front_dark:
        rows.row("latency:composition", True,
                 "NOT EXERCISED — front is not held, so this instance's composition doors have "
                 "nothing to serve; the estate doors are its own store holds and are timed")
    for path in (() if warming else
                 (("/health", "/v1/estate", "/v1/estate/gaps") if front_dark else
                  ("/health", "/v1/register", "/v1/estate", "/v1/estate/gaps",
                   "/v1/devices"))):
        started = time.monotonic()
        try:
            with urllib.request.urlopen(base + path, timeout=CONSUMER_TIMEOUT_SECONDS,
                                        context=front.identity_context()) as r:
                r.read(1)
            took = time.monotonic() - started
        except Exception as e:
            logger.exception("api_check_health: doors")
            took = time.monotonic() - started
            unreachable.append(f"{path} {type(e).__name__} after {took:.1f}s")
            continue
        if took >= DOOR_BUDGET_SECONDS:
            slow.append(f"{path} {took:.2f}s")
        rows.row("latency:" + path, took < DOOR_BUDGET_SECONDS, f"{took:.3f}s")
    if warming:
        pass                       # the row is already written above
    elif unreachable:
        rows.row("latency:doors", False, "did not answer: " + "; ".join(unreachable))
    elif slow:
        rows.row("latency:doors", False,
                 f"over the {DOOR_BUDGET_SECONDS:.0f}s budget: " + ", ".join(slow)
                 + f" — the budget is a third of the {CONSUMER_TIMEOUT_SECONDS:.0f}s its "
                 f"consumer allows, so this is a warning with days in hand, not an outage")
    else:
        rows.row("latency:doors", True,
                 f"every door under {DOOR_BUDGET_SECONDS:.0f}s (a third of the consumer's "
                 f"{CONSUMER_TIMEOUT_SECONDS:.0f}s)")
