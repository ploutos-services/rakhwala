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
import collections.abc
import datetime
import os
import time
import typing

import fault_log
from logic import alert, door, memory, once, process, running, settings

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


def _hms(s: str) -> int:
    h, m, sec = (int(x) for x in str(s).split(":"))
    return h * 3600 + m * 60 + sec


def _fmt(n: int) -> str:
    n %= 86400
    return f"{n // 3600:02d}:{n % 3600 // 60:02d}:{n % 60:02d}"


def darkness(readings: dict[str, typing.Any], now: typing.Any = None) -> tuple[bool | None, typing.Any, dict[str, typing.Any]]:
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

    def __init__(self, book: 'memory.Book | None' = None, act: collections.abc.Callable[..., typing.Any] | None = None,
                 post: collections.abc.Callable[..., typing.Any] | None = None, notify: typing.Any = None,
                 out: collections.abc.Callable[..., typing.Any] = print, clock: collections.abc.Callable[..., typing.Any] = time.time,
                 alarm: collections.abc.Callable[..., typing.Any] | None = None, answer_minutes: int | None = ANSWER_MINUTES) -> None:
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

    def event(self, check: str, summary: str) -> tuple[bool, str]:
        """One event or notice, `memory unreadable` in its description while that holds."""
        send = self.notify if check in NOTICES else self.post
        return send(check, f"{check} {summary}",
                         memory.UNREADABLE if self.book.blind else "")

    def subjects(self) -> list[str]:
        return [LIGHTS, GARAGE] + ([USE] if self.once else [])

    # -- the fire ---------------------------------------------------------------------------
    def fire(self, source: str = "unknown", on: typing.Any = None) -> str:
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

    def _lights(self, readings: typing.Any, door_error: str, on: dict[str, str], source: str) -> tuple[str, dict[str, typing.Any]]:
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

    def _garage(self, readings: typing.Any, door_error: str, on: dict[str, str]) -> tuple[str, dict[str, typing.Any]]:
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
    def _unanswered(self, use: dict[str, typing.Any]) -> tuple[bool, str]:
        """The alarm: nobody said within the time that the opening was theirs."""
        return self.alarm("garage-unanswered",
                          f"garage-unanswered {GARAGE} was opened by an arrival at {HOME} at {use['at']} and "
                          f"nobody answered in time. If it was not you, close "
                          f"the door and change the Shortcut's token.")

    def command(self, text: str) -> str:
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
    def _owed_now(self) -> bool:
        """Whether the lights' newest row owes a switch-off that is due."""
        newest = self.book.newest.get(LIGHTS)
        if not memory.is_owed_unpaid(newest):
            return False
        due = memory.parse_at(newest["owed"].get("due"))
        return due is None or due.timestamp() <= self.clock()

    def tick(self, at_start: bool = False) -> dict[str, typing.Any] | None:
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


def check(out: collections.abc.Callable[..., typing.Any] = print) -> int:
    """Read the devices by keyless `state()` at the door and nothing else; rc 1 on the ground's
    faults, rc 0 holding every cell the door serves."""
    out(RULE.line())
    green = running.ground(RULE, out)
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
    readings = running.readings(out)
    if readings is None:
        return 1
    bad += running.cells(readings, [(LIGHTS, ("level",)), (GARAGE, ("state",)), (PARTITION, ("state",)),
                                    (PROCESSOR, ("clock", "sunset", "sunrise"))], out)
    return 1 if bad or not green else 0


def run(argv: list[str], out: collections.abc.Callable[..., typing.Any] = print) -> int:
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

    def work() -> int:
        if a.serve:
            from logic import arrive_door
            try:
                arrive_door.serve(rule=rule, out=out)
            except arrive_door.Unavailable as e:
                out(f"not configured: {e}")
                return 2
            return 0
        why = process.person_refused(RULE, rule.book, rule.subjects())
        if why:
            out(f"FAIL  refused  {why}")
            return 1
        out(rule.fire(source="--fire"))
        return 0
    return running.ended(rule.book, work, out)
