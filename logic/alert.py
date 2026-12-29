"""The alert — a rule's one outbound call besides `state()` and `act()`.

ONE POST TO ALERTMANAGER: every alert this program raises is one alert POSTed to
`$ALERTS_API_URL/api/v2/alerts`, presenting the pair in `ALERT_IDENTITY_DIR` —
`rakhwala-alert@<world>`, an identity admitted at no rakhwala door. Alertmanager says it in
#alerts under the owner label homes.json names (`alert_owner`). The scan of network clients admits this module's
client library and no other module's but the door client's (logic/door.py).

WHAT ALERTMANAGER DOES WITH A POST (measured at its producers' door): a POST whose labels
equal an active alert's IS that alert — its annotations replaced, its `endsAt` the later one unless
the POST is ended, which ends it; #alerts is told nothing until it is said resolved, in the words
of its last annotations. A new alert is said after `group_wait`; one that arrives already ended is
never said. So what #alerts must be told is a change of LABELS, and what it must read is `summary`.

    SUBJECTS — a condition that holds until it changes. Sent EVERY RUN: BAD held
    `ALERT_HOLD_SECONDS`, OK ended. `reason` is the subject's change key; when it changes the run
    first sends the standing key ended, in this run's words — that is the resolution #alerts says.

    EVENTS — a thing that went wrong. One alert ending `EVENT_SECONDS` on; `at` is its `startsAt`
    to the millisecond, so every occurrence is its own alert.

    NOTICES — a thing that happened and went right. An event's shape under its own
    alertname, which Alertmanager routes to #house with no resolve, never to #alerts.

    DRILLS — a post that tests the alert path. An event's shape, its summary beginning
    `DRILL`, routed to a receiver with no config: Alertmanager's own API shows it took the post.

Every send writes one line to the alert log beside the heartbeat under RAKHWALA_VERDICT_DIR.
"""
import datetime
import json
import os
import socket
import ssl
import time
import typing
import urllib.error
import urllib.request

import fault_log
import homes

logger = fault_log.logger

SUBJECT, EVENT = "RakhwalaSubject", "RakhwalaEvent"
NOTICE, DRILL = "RakhwalaNotice", "RakhwalaDrill"
KINDS = (SUBJECT, EVENT, NOTICE, DRILL)
OWNER = homes.SETTINGS.get("alert_owner", "rakhwala")
# NEVER A HOST: a job that moves ground resolves its own alert. What is about the server itself, which
# several servers say of themselves, names it in its check: `on_server`.
INSTANCE = "rakhwala"
# THE AUTHOR'S NUMBER: a subject left unsent this long is said resolved, reading
# `held until`. Three days — longer than two daily runs and a third.
ALERT_HOLD_SECONDS = 259200
# Past `group_wait`, so the owner's receiver's `send_resolved` says it resolved.
EVENT_SECONDS = 600
TIMEOUT_SECONDS = 10
WATCHED = "the program ran fine; this is the thing it watches"
NOT_READ = "not read this run"


def _host() -> str:
    return socket.gethostname().split(".")[0]


def on_server(name: str) -> str:
    """The check of a condition that each server has of its own (is its rule well, is its build right):
    one server's OK must not end another's BAD."""
    return f"{name}@{_host()}"


def _stamp(t: datetime.datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%S.") + f"{t.microsecond // 1000:03d}Z"


def fire(kind: str, check: str, summary: str, description: str = "", reason: str | None = None, ends: int | None = None,
         page: typing.Any = None) -> tuple[bool, str]:
    """POST one alert; returns (delivered: bool, detail: str). NEVER RAISES.

    `kind` is SUBJECT, EVENT, NOTICE or DRILL; `check` the subject's posted name or the event's
    name; `summary` begins with the check. `ends` is seconds from now to `endsAt` — 0 ends it now —
    and defaults to the hold for a subject and EVENT_SECONDS for the other three. The clock is read once: `startsAt`
    is that instant, and an ended alert's `endsAt` equals it. `page` is a label Alertmanager may route
    by, to a second way of reaching a person.

    ALERTS_API_URL is tested first: unset, nothing is sent and the log says
    `not-announced(ALERTS_API_URL unset)` — journal only, and the run is not red. A non-200, an
    unreachable door, ALERT_IDENTITY_DIR unset, or its pair missing or unreadable each write
    `FAILED(<reason>)`."""
    if kind not in KINDS:
        raise ValueError(f"{kind!r} is none of {', '.join(KINDS)}")
    now = datetime.datetime.now(datetime.UTC)
    if ends is None:
        ends = ALERT_HOLD_SECONDS if kind == SUBJECT else EVENT_SECONDS
    end = now + datetime.timedelta(seconds=ends)
    labels = {"alertname": kind, "check": check, "owner": OWNER, "instance": INSTANCE}
    if kind == SUBJECT:
        labels["reason"] = str(reason)
    else:
        labels["at"] = _stamp(now)
    if page:
        labels["page"] = page
    lines = [f"host {_host()}"]
    if kind == SUBJECT:
        lines.append(WATCHED)
        if ends > 0:
            lines.append(f"held until {_stamp(end)}")
    if description:
        lines.append(description)
    body = [{"labels": labels,
             "annotations": {"summary": summary, "description": "\n".join(lines)},
             "startsAt": _stamp(now), "endsAt": _stamp(end)}]
    said = f"{'ENDED ' if ends == 0 else ''}{summary}"

    url = os.environ.get("ALERTS_API_URL")
    if not url:
        print("ALERTS_API_URL not set — not announced:", summary)
        _alert_log("not-announced(ALERTS_API_URL unset)", said)
        return False, "ALERTS_API_URL unset"
    ident = os.environ.get("ALERT_IDENTITY_DIR")
    if not ident:
        detail = "FAILED(ALERT_IDENTITY_DIR unset)"
    else:
        try:
            ctx = ssl.create_default_context()
            ctx.load_cert_chain(os.path.join(ident, "cert.pem"), os.path.join(ident, "key.pem"))
        except (OSError, ssl.SSLError) as e:
            detail = f"FAILED(identity: {type(e).__name__})"
        else:
            detail = _post(url.rstrip("/") + "/api/v2/alerts", body, ctx)
    ok = detail == "delivered"
    _alert_log(detail, said)
    if not ok:
        print("could not announce:", detail)
    return ok, detail


def _post(url: str, body: list[dict[str, typing.Any]], ctx: ssl.SSLContext) -> str:
    try:
        req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS, context=ctx) as r:
            return "delivered" if r.status == 200 else f"FAILED(http={r.status})"
    except urllib.error.HTTPError as e:
        return f"FAILED(http={e.code})"
    except Exception as e:   # never raises
        logger.exception("alert: post")
        return f"FAILED({type(e).__name__})"


def subject_key(word: str, classes: list[str] | tuple[typing.Any, ...] = ()) -> str:
    """A subject's change key: its verdict word and its sorted reasons' classes."""
    return ":".join([word] + sorted(classes)) if classes else word


def send_subject(check: str, word: str, key: str, summary: str, description: str = "",
                 standing: str | None = None) -> tuple[bool, str, str | None]:
    """One run's send for one subject: the standing key ended first where it differs from this
    run's, in this run's words, then this run's — BAD held, OK ended. Returns (landed, detail,
    ended): landed only when every send landed; `ended` the key it sent ended, or None."""
    ended = standing if standing is not None and standing != key else None
    results = []
    if ended is not None:
        results.append(fire(SUBJECT, check, summary, description, reason=ended, ends=0))
    results.append(fire(SUBJECT, check, summary, description, reason=key,
                        ends=0 if word == "OK" else None))
    bad = [d for ok, d in results if not ok]
    return not bad, (bad[0] if bad else "delivered"), ended


def end_again(check: str, key: str, summary: str, description: str = "") -> tuple[bool, str]:
    """A change row whose post did not land: its ended key, sent ended again."""
    return fire(SUBJECT, check, summary, description, reason=key, ends=0)


def event(check: str, summary: str, description: str = "") -> tuple[bool, str]:
    return fire(EVENT, check, summary, description)


def alarm(check: str, summary: str, description: str = "") -> tuple[bool, str]:
    """An event that must reach a person by a second route as well: it carries `page: offsite`."""
    return fire(EVENT, check, summary, description, page="offsite")


def notice(check: str, summary: str, description: str = "") -> tuple[bool, str]:
    return fire(NOTICE, check, summary, description)


def drill(check: str, summary: str) -> tuple[bool, str]:
    """A drill of the alert path; its summary begins `DRILL` whatever it was handed."""
    return fire(DRILL, check, summary if summary.startswith("DRILL") else f"DRILL {summary}")


def _alert_log(result: str, text: str) -> None:
    """One greppable line — timestamp, host, result, text flattened — on standard output, which the
    journal collects. rakhwala keeps no log file of its own (factor 11). Never raises."""
    line = "\t".join((time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), _host(), result,
                       " ".join(str(text).split())))
    try:
        print(line, flush=True)
    except (OSError, ValueError):
        pass   # the log line itself cannot be written, so there is nowhere to say so
