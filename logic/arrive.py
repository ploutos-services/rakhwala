"""`arrive` — a phone reaches home: the landscape lights after dark, the garage door while
the house is unarmed.

    rakhwala.py arrive --serve   the endpoint an iOS Shortcut POSTs to
    rakhwala.py arrive --fire    run the rule once, no HTTP — a person's run
    rakhwala.py arrive --check   read the devices at the door; print cells and constants

THE RULE. On arrival the garage door opens, only while the alarm panel is disarmed; at night the
landscape lights turn on first, and go off a set number of minutes after the phone reaches home.
No other condition applies to the off: the rule owns the output for that long, whatever a keypad
did meanwhile.

ONE TRIGGER, TWO INDEPENDENT ACTIONS. The darkness test guards the lights and only the lights; the
panel guards the door and only the door; neither can cost the other.

DARK IS THE HOUSE'S, NOT AN ALMANAC'S. The Lutron processor runs astronomic timeclocks; its row's
`clock`, `sunset` and `sunrise` are read by keyless `state()`, each graded against its
`max_age_seconds`, the clock advanced by the time since its `as_of`.

THE OFF IS A DEBT, NOT A FILE. The switch-off is an owed act on the lights' row, `due` the hold
minutes on; the rule's tick pays it, and a restart reads it back. `converges: false`: no row of
this rule triggers anything at a start, so a restart never opens the garage with nobody at the
gate — its debts excepted, which are retried by their refusal's `retry`. While a debt is unpaid every
row of the lights carries it, so an arrival by day does not hide it. An arrival is acted on whether
or not the last rows can be read: it needs none; only an older `off` waits for them.

THE DOOR OPENS ONCE, where `garage_answer_minutes` is set (logic/once.py): an arrival opens it only
while it is enabled, and that uses it up. A person enables it again with a chat command, `/garage
on`, or answers and leaves it disabled with `/garage ok`; a use unanswered for that many minutes
raises an alarm by a second route. The command comes to `POST /garage` as the chat server sends a slash
command, is proved by the chat server's own token and the one user named, and is refused from the
public edge. Unset, every arrival may open the door.

THE TOKEN PROVES NOTHING ABOUT WHO IS DRIVING. It is a bearer secret in a Shortcut on a phone.
What keeps that small is that the endpoint expresses ONE instruction — no device, no verb, no
level — and that EVERY fire is announced, a refused one included.
"""
import datetime
import hmac
import json
import os
import threading
import time
import urllib.parse

import door_server
import edge
import fault_log
import liveness
import request_trace
from logic import alert, door, memory, once, process, settings

logger = fault_log.logger

SAID = settings.of("arrive", "home", "reaches", "lights", "garage", "sun", "panel", "lights_minutes")
HOME = SAID["home"]
RULE = memory.Rule("arrive", converges=False, retry_seconds=20, reaches=SAID["reaches"])

# THE RULE'S DEVICES, BY KEY, as `rules.json` names them.
LIGHTS = SAID["lights"]                 # the lights an arrival after dark turns on
GARAGE = SAID["garage"]                 # the door an arrival opens
PROCESSOR = SAID["sun"]                 # the device that knows the clock, sunset and sunrise
PARTITION = SAID["panel"]

HOLD_MINUTES = SAID["lights_minutes"]
UNARMED = "DISARMED"
# How long a person has to answer an opening; None where the door may open at every arrival.
ANSWER_MINUTES = SAID.get("garage_answer_minutes")
if ANSWER_MINUTES is not None and not (type(ANSWER_MINUTES) in (int, float) and ANSWER_MINUTES > 0):
    raise settings.BadSettings(f"the rule arrive: its garage_answer_minutes is {ANSWER_MINUTES!r}, not a "
                               f"number of minutes above zero")
USE = f"{GARAGE}#once"                  # the ledger's subject for whether the door is enabled
COMMAND_PATH = "/garage"
COMMAND_MAX_BYTES = 8192
REFUSE_WINDOW_SECONDS = 300


def _hms(s):
    h, m, sec = (int(x) for x in str(s).split(":"))
    return h * 3600 + m * 60 + sec


def _fmt(n):
    n %= 86400
    return f"{n // 3600:02d}:{n % 3600 // 60:02d}:{n % 60:02d}"


def darkness(readings, now=None):
    """(dark, detail, cells) from the processor row — or (None, (non_act, reason), cells)."""
    cells = {f: door.cell(readings, PROCESSOR, f) for f in ("clock", "sunset", "sunrise")}
    for f, c in cells.items():
        non_act, why = memory.grade(c, now)
        if non_act:
            return None, (non_act, f"{PROCESSOR}.{f}: {why}"), cells
    try:
        age = memory.age_seconds(cells["clock"], now) or 0
        clock = _hms(cells["clock"]["value"]) + int(max(0.0, age))
        sunset, sunrise = _hms(cells["sunset"]["value"]), _hms(cells["sunrise"]["value"])
    except (TypeError, ValueError, AttributeError):
        return None, (memory.NO_READING, (f"{PROCESSOR}: the clock or a sun time is not "
                                         f"HH:MM:SS")), cells
    clock %= 86400
    dark = clock >= sunset or clock <= sunrise
    return dark, (f"processor clock {_fmt(clock)} (advanced {int(age)} s since its as_of), "
                  f"sunset {cells['sunset']['value']}, sunrise {cells['sunrise']['value']}"), cells


# A NOTICE IS NOT AN ALERT: what happened and went right is posted as a notice, which
# reaches #house and never #alerts; every other name stays an event.
ARRIVAL = f"arrival-{HOME.lower()}"
NOTICES = (ARRIVAL, "arrival-coalesced", "lights-off", "garage-answered")


class Arrive:
    """The rule, its debt and its alert."""

    def __init__(self, book=None, act=None, post=None, notify=None, out=print, clock=time.time,
                 alarm=None, answer_minutes=ANSWER_MINUTES):
        self.book = book or memory.Book(RULE)
        self.act = act or door.act
        # AN EVENT IS ONE ALERT THAT ENDS: post(check, summary, description). A notice is
        # the same call to `notify`; a test that hands only `post` receives both.
        self.post = post or alert.event
        self.notify = notify or post or alert.notice
        self.out = out
        self.clock = clock
        self.alarm = alarm or post or alert.alarm
        self.once = (once.Once(self.book, USE, self.subjects, answer_minutes, self._unanswered, clock)
                     if answer_minutes else None)

    def event(self, check, summary):
        """One event or notice, `memory unreadable` in its description while that holds."""
        send = self.notify if check in NOTICES else self.post
        return send(check, f"{check} {summary}",
                         memory.UNREADABLE if self.book.blind else "")

    def subjects(self):
        return [LIGHTS, GARAGE] + ([USE] if self.once else [])

    # -- the fire ---------------------------------------------------------------------------
    def fire(self, source="unknown", on=None):
        """The whole rule: the lights first (night only), then the garage (unarmed only)."""
        on = on or memory.on("request")
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        try:
            readings = door.state()
        except (door.NotConfigured, door.Unreachable, door.Refused) as e:
            readings, door_error = None, str(e)
        else:
            door_error = ""
        light_line, light_row = self._lights(readings, door_error, on, source)
        garage_line, garage_row = self._garage(readings, door_error, on)
        msg = f"iPhone arrival at {HOME}, {stamp} ({source})\n{light_line}\n{garage_line}"
        ok, why = self.event(ARRIVAL, msg)
        if not ok:
            # AN EVENT'S REPORT GOES STALE: a failed post is journalled and not retried.
            self.out(f"arrive: the alert did not post ({why}) — {' '.join(msg.split())}")
        standing = self.book.newest.get(LIGHTS)
        if not light_row["owed"] and memory.is_owed_unpaid(standing):
            light_row["owed"] = standing["owed"]
        for r in (light_row, garage_row):
            r["alerted"] = bool(ok)
            self.book.write(r)
        return msg

    def _lights(self, readings, door_error, on, source):
        if readings is None:
            r = self.book.row(LIGHTS, on, decision={"dark": None}, non_act=memory.NO_READING,
                              reason=f"owner-unreachable: {door_error}", complete=False,
                              retry=memory.CLOCK)
            return (f"the door did not answer, so the lights were not touched: "
                    f"{door_error}"), r
        dark, detail, cells = darkness(readings)
        seen = [memory.reading(PROCESSOR, f, c) for f, c in cells.items()]
        if dark is None:
            non_act, why = detail
            r = self.book.row(LIGHTS, on, seen, {"dark": None}, non_act=non_act, reason=why,
                              complete=False, retry=memory.CLOCK)
            return (f"could not tell whether it is dark ({why}), so the lights were "
                    f"not touched"), r
        if not dark:
            r = self.book.row(LIGHTS, on, seen, {"dark": False, "detail": detail}, complete=True)
            return f"daylight, lights not touched. {detail}", r
        out = self.act(LIGHTS, "set_level", {"level": 100}, by="arrive")
        due = self.clock() + HOLD_MINUTES * 60
        # THE SWITCH-OFF IS OWED ONCE THE LIGHTS WERE TAKEN ON: a refused ON owes nothing.
        owed = ({"device": LIGHTS, "verb": "set_level", "params": {"level": 0},
                 "due": datetime.datetime.fromtimestamp(due, datetime.UTC).isoformat(
                     timespec="seconds")} if out.get("accepted") else None)
        r = self.book.row(LIGHTS, on, seen, {"dark": True, "detail": detail, "level": 100,
                                             "because": f"arrival from {source}"},
                          ledger_ref=out.get("ledger_ref"),
                          non_act=None if out.get("accepted") else memory.NOT_TAKEN,
                          reason=None if out.get("accepted") else out.get("reason"),
                          complete=memory.complete_of(out),
                          retry=memory.retry_of(out), owed=owed)
        return (f"landscape lights ON (accepted={out.get('accepted')}, "
                f"verified={out.get('verified')}"
                + ("" if out.get("accepted") else f", refused {out.get('reason')}")
                + (f"). Off due {owed['due']}. " if owed else "). ") + detail), r

    def _garage(self, readings, door_error, on):
        if readings is None:
            r = self.book.row(GARAGE, on, decision={"open": None}, non_act=memory.NO_READING,
                              reason=f"owner-unreachable: {door_error}", complete=False,
                              retry=memory.CLOCK)
            return f"garage NOT opened — the door did not answer: {door_error}", r
        part = door.cell(readings, PARTITION, "state")
        seen = [memory.reading(PARTITION, "state", part)]
        non_act, why = memory.grade(part)
        if non_act:
            r = self.book.row(GARAGE, on, seen, {"open": None}, non_act=non_act,
                              reason=f"{PARTITION}.state: {why}", complete=False,
                              retry=memory.CLOCK)
            return f"garage NOT opened — could not read the panel: {why}", r
        state = part.get("value")
        if state != UNARMED:
            # ARMED_STAY AND ARMED_NIGHT ARE REFUSED WITH THE REST: people are inside and the
            # perimeter is live, so opening a door would trip the alarm on the household.
            r = self.book.row(GARAGE, on, seen, {"open": False, "panel": state}, complete=True)
            return (f"garage NOT opened — the panel says {state}, and this rule opens a door "
                    f"only while the house is unarmed"), r
        use, opens_once = None, self.once
        if opens_once:
            use, why = opens_once.take(on)
            if use is None:
                r = self.book.row(GARAGE, on, seen, {"open": False, "panel": state, "once": why},
                                  complete=True)
                return f"garage NOT opened — {why}. `/garage on` enables the next opening", r
        out = self.act(GARAGE, "open", {}, by="arrive", wait=False)
        if opens_once and use and not out.get("accepted") and out.get("reason") in once.NEVER_SENT:
            opens_once.give_back(use, out.get("reason"))
            use = None
        ask = (f"\nAnswer within {opens_once.minutes:g} minutes: `/garage on` if this was you, which enables "
               f"the next opening; `/garage ok` leaves it disabled" if opens_once and use else "")
        r = self.book.row(GARAGE, on, seen, {"open": True, "panel": state},
                          ledger_ref=out.get("ledger_ref"),
                          non_act=None if out.get("accepted") else memory.NOT_TAKEN,
                          reason=None if out.get("accepted") else out.get("reason"),
                          complete=memory.complete_of(out), retry=memory.retry_of(out))
        if out.get("accepted"):
            return f"{GARAGE} OPEN requested (accepted=True) — panel was {state}{ask}", r
        if use:
            return (f"garage MAY have opened — no clear answer ({out.get('reason')}): "
                    f"{out.get('detail')}{ask}"), r
        return f"garage NOT opened — refused {out.get('reason')}: {out.get('detail')}", r

    # -- the answer ---------------------------------------------------------------------------
    def _unanswered(self, use):
        """The alarm: nobody said within the time that the opening was theirs."""
        return self.alarm("garage-unanswered",
                          f"garage-unanswered {GARAGE} was opened by an arrival at {HOME} at {use['at']} and "
                          f"nobody answered in time. If it was not you, close "
                          f"the door and change the Shortcut's token.")

    def command(self, text):
        """`on` or `ok`, from the one person admitted: the words to send back."""
        word = text.strip().lower()
        if word not in ("on", "ok"):
            return ("`/garage on` answers and enables the next opening. `/garage ok` answers and "
                    "leaves it disabled.")
        if self.once is None:
            return "the garage opens at every arrival here: there is nothing to answer"
        done, said = self.once.answer(word == "on")
        self.event("garage-answered" if done else "garage-answer-failed", f"`/garage {word}`: {said}")
        return said

    # -- the debt ---------------------------------------------------------------------------
    def _owed_now(self):
        """Whether the lights' newest row owes a switch-off that is due."""
        newest = self.book.newest.get(LIGHTS)
        if not memory.is_owed_unpaid(newest):
            return False
        due = memory.parse_at(newest["owed"].get("due"))
        return due is None or due.timestamp() <= self.clock()

    def tick(self, at_start=False):
        """Pay the lights' owed switch-off when it is due. A refused attempt is retried by
        its refusal's `retry` — `clock` every `retry_seconds`, `never` and `on-change` at start
        alone — whatever `converges` says; a retry refused under the name the debt's newest row
        carries writes no row and posts nothing."""
        if not self._owed_now():
            return None
        if self.book.ready:
            # THE LAST ROWS BEFORE THE ACT: a person's run may have paid it or owed a later one.
            self.book.read_back(self.subjects())
            if not self._owed_now():
                return None
        newest = self.book.newest.get(LIGHTS)
        if not memory.is_owed_unpaid(newest):
            return None
        owed = newest["owed"]
        refused_before = ((newest.get("on") or {}).get("kind") == "due"
                          and newest.get("non_act") == memory.NOT_TAKEN)
        if refused_before and not at_start and newest.get("retry") != memory.CLOCK:
            return None
        out = self.act(owed["device"], owed["verb"], owed.get("params") or {}, by="arrive")
        if out.get("accepted"):
            r = self.book.row(LIGHTS, memory.on("due"), decision={"level": 0, "paid": True},
                              ledger_ref=out.get("ledger_ref"),
                              complete=memory.complete_of(out), retry=memory.retry_of(out),
                              pays=memory.key_of_row(newest))
            ok, _ = self.event("lights-off", f"landscape lights OFF — {HOLD_MINUTES} minutes "
                                             f"after arrival (accepted=True, "
                                             f"verified={out.get('verified')}).")
            r["alerted"] = bool(ok)
            return self.book.write(r)
        if refused_before and newest.get("reason") == out.get("reason"):
            return None
        r = self.book.row(LIGHTS, memory.on("due"), decision={"level": 0, "paid": False},
                          non_act=memory.NOT_TAKEN, reason=out.get("reason"), complete=False,
                          retry=memory.retry_of(out), owed=owed)
        ok, _ = self.event("lights-off-refused",
                           f"landscape lights OFF was REFUSED ({out.get('reason')}) — the debt "
                           f"stays and is retried by its refusal's retry.")
        r["alerted"] = bool(ok)
        return self.book.write(r)


# ── the endpoint ────────────────────────────────────────────────────────────────────────────────

class RefusalWindow:
    """THE REFUSAL ALERT IS BOUNDED: the first refusal is announced at once, the rest of the
    window counted, and the count said once when the window closes — a burst that simply STOPS is
    still summarised. A burst of wrong-token requests would otherwise be a wall of alerts, and a
    real single probe would then arrive inside noise. What is bounded
    is the number of MESSAGES, never the number of facts."""

    def __init__(self, post, seconds=REFUSE_WINDOW_SECONDS, clock=time.time):
        self.post = post
        self.seconds = seconds
        self.clock = clock
        self.open_at, self.count, self.sources = 0.0, 0, set()
        self.lock = threading.Lock()

    def announce(self, source, why):
        with self.lock:
            now = self.clock()
            if now - self.open_at > self.seconds:
                self.open_at, self.count, self.sources = now, 1, {source}
                say = f"iPhone arrival endpoint REFUSED a request from {source}: {why}"
            else:
                self.count += 1
                self.sources.add(source)
                say = None
        # OUTSIDE the lock: a post is a network call, and a burst must not queue behind it.
        if say:
            self.post("arrive-refused", say)

    def close(self, force=False):
        with self.lock:
            if not self.open_at or (not force and self.clock() - self.open_at <= self.seconds):
                return
            extra, sources = self.count - 1, sorted(self.sources)
            self.open_at, self.count, self.sources = 0.0, 0, set()
        if extra > 0:
            self.post("arrive-refused",
                      f"iPhone arrival endpoint refused {extra} further request(s) "
                      f"in the {self.seconds // 60} minutes after the first, from "
                      f"{', '.join(sources)}.")


def caller_of(peer, headers, trusted):
    """The address to name in a log line or an alert: the forwarded header ONLY when the TCP peer
    is a trusted edge (a caller who could choose the address in its alert is worse than a useless
    address), both halves when they differ, and the peer when the edge sends nothing."""
    if peer not in trusted:
        return peer
    fwd = ((headers.get("X-Real-IP") or "").strip()
           or (headers.get("X-Forwarded-For") or "").split(",")[0].strip())
    return f"{fwd} via {peer}" if fwd else peer


def command_refused(form, peer, trusted, token, user):
    """Why a chat command is not admitted, or None. THE EDGE PASSES EVERY PATH ON, so a call from it is
    refused, and with no edge named none can be told from it: nothing is admitted."""
    if not (token and user and trusted):
        return 503, "the garage command is not configured here"
    if peer in trusted:
        return 404, "no"
    said = (form.get("token") or [""])[0]
    if not hmac.compare_digest(token.encode(), said.encode()):
        return 401, "no"
    if (form.get("user_id") or [""])[0] != user:
        return 403, "this account may not answer for the garage"
    return None


def _traced(say):
    """`say`, each line with its request's trace ID."""
    return lambda line: say(request_trace.prefixed(line))


def serve(rule=None, out=print, stop=None):
    """The door the Shortcut POSTs to, and the debt's tick every `retry_seconds`."""
    out = _traced(out)

    rule = rule or Arrive(out=out)
    token = os.environ.get("ARRIVE_TOKEN", "")
    port = int(os.environ.get("ARRIVE_PORT", "0") or 0)
    bind = os.environ.get("RAKHWALA_EDGE_BIND", "")
    # WHO IS ALLOWED TO TELL US WHO THE CALLER IS: the forwarded header counts ONLY when the TCP
    # peer is the edge itself. Handed in, never defaulted.
    trusted = tuple(p.strip() for p in os.environ.get("ARRIVE_TRUSTED_PROXIES", "").split(",")
                    if p.strip())
    if not port:
        raise Unavailable("ARRIVE_PORT is not set — the port is handed in, "
                          "never chosen here.")
    if not bind:
        raise Unavailable("RAKHWALA_EDGE_BIND is not set — the one address the public edge "
                          "reaches this ground on.")
    command_token = os.environ.get("GARAGE_COMMAND_TOKEN", "")
    command_user = os.environ.get("GARAGE_COMMAND_USER", "")
    firing = threading.Lock()
    window = RefusalWindow(rule.event)

    class Handler(door_server.Handler):
        trace_id = None

        def parse_request(self):
            self.trace_id = None
            ok = super().parse_request()
            if ok:
                self.trace_id = request_trace.begin(self.headers, self.command)
            return ok

        def send_response(self, code, message=None):
            super().send_response(code, message)
            if self.trace_id:
                self.send_header(request_trace.HEADER, self.trace_id)

        def caller(self):
            return caller_of(self.address_string(), self.headers, trusted)

        def log_message(self, fmt, *a):
            out(f"{self.caller()} {fmt % a}")

        def refused(self, no, _size):
            if no.announce:
                window.announce(self.caller(), no.words)
            super().refused(no, _size)

        def _may_command(self, body):
            """The chat server's own token, for the one person, and never through the edge."""
            form = urllib.parse.parse_qs(body.decode(errors="replace"))
            no = command_refused(form, self.address_string(), trusted, command_token, command_user)
            if no is None:
                return None
            code, words = no
            return door_server.Refused(code, words, announce=code in (401, 403) and bool(form.get("token")))

        def _may_arrive(self, _body):
            """The Shortcut's token. Fails closed; ANNOUNCED ONLY WHEN A TOKEN WAS PRESENTED: a tokenless probe is
            refused 401 and journalled."""
            presented = (self.headers.get("Authorization") or "").removeprefix("Bearer ").strip()
            if not token:
                return door_server.Refused(503, "ARRIVE_TOKEN is not set; this endpoint fails closed")
            if not hmac.compare_digest(token, presented):
                return door_server.Refused(401, "no", announce=bool(presented))
            return None

        def _json(self, payload):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def _command(self, body):
            """The chat server's slash command, answered in the words the person sees."""
            form = urllib.parse.parse_qs(body.decode(errors="replace"))
            self._json(json.dumps({"response_type": "ephemeral",
                                   "text": rule.command((form.get("text") or [""])[0])}).encode())

        def _arrival(self, _body):
            # ANSWER FIRST, ACT AFTER: iOS's background runner gives up before a fire ends.
            who = self.caller()
            self.send_response(202)
            self.end_headers()
            self.wfile.write(b"accepted\n")
            try:
                self.wfile.flush()
            except OSError:
                pass        # the phone hung up; it arrived all the same

            def run():
                if not firing.acquire(blocking=False):
                    rule.event("arrival-coalesced",
                               f"iPhone arrival at {HOME} ({who}) — a fire is already in "
                               f"progress, so this request was accepted and coalesced rather "
                               f"than run twice.")
                    return
                try:
                    rule.fire(source=who)
                except Exception as e:
                    logger.exception("arrive: run")
                    rule.event("arrive-raised",
                               f"iPhone arrival at {HOME} ({who}) — the rule RAISED "
                               f"{type(e).__name__}: {str(e)[:200]}")
                finally:
                    firing.release()

            threading.Thread(target=request_trace.carried(run), daemon=False).start()

        def _health(self, _body):
            self._json(liveness.body(["ARRIVE_TOKEN is not set"] if not token else []))

        # The garage's row first, and only where the garage opens once: every other POST is an arrival.
        doors = (*((door_server.Door("POST", lambda path: urllib.parse.urlsplit(path).path == COMMAND_PATH,
                                     _may_command, _command, body=COMMAND_MAX_BYTES),) if rule.once else ()),
                 door_server.Door("POST", door_server.any_path, _may_arrive, _arrival),
                 door_server.Door("GET", liveness.is_health, door_server.anyone, _health))

    rule.book.read_back(rule.subjects())
    rule.tick(at_start=True)
    if rule.once:
        rule.once.tick()
    beat = None
    try:
        beat = process.Beat(RULE.name, process.BEAT_SECONDS, process.late_seconds())
        beat.started()
    except process.NotConfigured as e:
        out(f"arrive: no last run is recorded: {e}")

    def ticker():
        while stop is None or not stop.is_set():
            time.sleep(RULE.retry_seconds)
            rc = 0
            try:
                if rule.book.read_due():
                    rule.book.read_back(rule.subjects())
                rule.tick()
            except Exception as e:
                logger.exception("arrive: ticker")
                rc = 1
                out(f"debt tick failed: {e}")
            try:
                if rule.once:
                    rule.once.tick()
            except Exception as e:
                logger.exception("arrive: ticker")
                rc = 1
                out(f"garage answer tick failed: {e}")
            if beat and (rc or beat.due()):
                beat.ran(rc)
            try:
                window.close()
            except Exception as e:
                logger.exception("arrive: ticker")
                out(f"refusal-window close failed: {e}")

    threading.Thread(target=ticker, daemon=True).start()
    out(f"arrive: listening on {bind}:{port}, landscape lights hold {HOLD_MINUTES}m")
    srv = edge.Server((bind, port), Handler)
    serving["server"] = srv
    try:
        srv.serve_forever()
    finally:
        srv.server_close()


# The running server, for the suite to stop.
serving: dict[str, edge.Server | None] = {"server": None}


class Unavailable(Exception):
    """Named failure."""


def check(out=print):
    """Read the devices by keyless `state()` at the door and nothing else; rc 1 on the ground's
    faults, rc 0 holding every cell the door serves."""
    out(RULE.line())
    # THE SOCKET ROW: one GET /actuator/health at the identity socket, graded
    # on admission alone; never an act and never a fresh read.
    sock = door.socket_row(out)
    process.last_run(RULE, out)
    bad = []
    for name, ok, hint in (
            ("ARRIVE_TOKEN", bool(os.environ.get("ARRIVE_TOKEN")),
             "the endpoint FAILS CLOSED without it"),
            ("ARRIVE_PORT", bool(os.environ.get("ARRIVE_PORT")),
             "the port the public edge calls"),
            ("RAKHWALA_EDGE_BIND", bool(os.environ.get("RAKHWALA_EDGE_BIND")),
             "the address the public edge reaches this ground on")):
        out(f"{'ok  ' if ok else 'FAIL'}  env:{name}  {'set' if ok else 'not set — ' + hint}")
        if not ok:
            bad.append(name)
    if ANSWER_MINUTES:
        # WITHOUT THESE NOBODY CAN ENABLE THE DOOR AGAIN after its one opening.
        for name, ok in (("GARAGE_COMMAND_TOKEN", bool(os.environ.get("GARAGE_COMMAND_TOKEN"))),
                         ("GARAGE_COMMAND_USER", bool(os.environ.get("GARAGE_COMMAND_USER"))),
                         ("ARRIVE_TRUSTED_PROXIES", bool(os.environ.get("ARRIVE_TRUSTED_PROXIES")))):
            out(f"{'ok  ' if ok else 'FAIL'}  env:{name}  "
                + ("set" if ok else "not set — the garage opens once, and the chat command needs this"))
            if not ok:
                bad.append(name)
        out(f"ok    the garage opens once; an opening is answered within {ANSWER_MINUTES:g} minutes")
    try:
        readings = door.state()
    except door.NotConfigured as e:
        out(f"FAIL  env:RAKHWALA_API_BIND  {e}")
        return 1
    except (door.Unreachable, door.Refused) as e:
        out(f"FAIL  door  {e}")
        return 1
    for key, field in ((LIGHTS, "level"), (GARAGE, "state"), (PARTITION, "state"),
                       (PROCESSOR, "clock"), (PROCESSOR, "sunset"), (PROCESSOR, "sunrise")):
        fields = ((readings or {}).get("readings") or {}).get(key)
        if fields is None:
            out(f"FAIL  {key}  the door's answer carries no such key")
            bad.append(key)
            continue
        c = fields.get(field) or {}
        reason = "" if c.get("as_of") else f" — no reading: {c.get('source')}"
        out(f"ok    {key}.{field}  value={c.get('value')!r} as_of={c.get('as_of')} "
            f"source={c.get('source')}{reason}")
    return 1 if bad or not sock else 0


def run(argv, out=print):
    """The subcommand: parse, run, and in its own `finally` flush the rows."""
    import argparse
    ap = argparse.ArgumentParser(prog="rakhwala.py arrive", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--serve", action="store_true")
    ap.add_argument("--fire", action="store_true")
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args(argv)
    if a.check:
        return check(out=out)
    if not (a.serve or a.fire):
        ap.print_help()
        return 2
    memory.install_sigterm()
    rule = Arrive(out=out)
    rc = 0
    try:
        if a.serve:
            serve(rule=rule, out=out)
        else:
            why = process.person_refused(RULE, rule.book, rule.subjects())
            if why:
                out(f"FAIL  refused  {why}")
                rc = 1
            else:
                out(rule.fire(source="--fire"))
    except Unavailable as e:
        out(f"not configured: {e}")
        rc = 2
    except SystemExit as e:
        # A STOP TAKES THE SAME PATH: SIGTERM raises SystemExit, and the flush below runs
        # before main's heartbeat; the exit code is the stop's unless rows were left unwritten.
        rc = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
        if e.code not in (None, 0) and not isinstance(e.code, int):
            out(str(e.code))
    except KeyboardInterrupt:
        out("interrupted — the rows decided so far are flushed before the exit")
        rc = 130
    finally:
        left = rule.book.finish()
        if left:
            rc = memory.unwritten_exit(left)
    return rc
