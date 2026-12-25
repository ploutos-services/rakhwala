"""`shades` — a home's window shades, WATCHED, and jogged when a person asks.

    rakhwala.py shades --no-jog   the watcher: held readings, no act
    rakhwala.py shades --no-jog --watch   the watcher as a process of its own, every hour
    rakhwala.py shades            the jog, a person's run: each shade one step away and back
    rakhwala.py shades --check    read the shades at the door; print cells and both rules' sets

TWO CONDITIONS, NOT ONE. A low battery is a shade that will stop working. A shade with NULL battery
AND NULL signal is a shade the gateway cannot hear at all — the absence is the alert, not
missing data. One subject per shade: a rolled-up verdict would go BAD once and stay silent while a
second shade failed behind it.

WHY A JOG. The gateway serves a shade's LAST report, and a shade reports when it STOPS MOVING, so
moving it one step away and back makes it report. The jog is one `set_position` per shade at the
door. The step must exceed the door's numeric verify tolerance, 0.02, so `verified: false` on the
away act is the unmoved shade. The step is a setting; what a moved shade reads back decides how wide
it has to be. The type's `duration_seconds` is the one settle.

THE RESTORE IS ISSUED WHATEVER THE AWAY ACT ANSWERED — a body that says err after the shades started
travelling leaves them off — and a restore refused, unverified or unanswered gets exactly one second
act. A second such answer is the shade's LEFT OFF verdict.
"""
import threading

from logic import alert
from logic import door
from logic import memory
from logic import process
from logic import settings

# TWO RULES, ONE LEDGER NAME: the jog's rows are the scheduled watcher's memory too, so a verdict
# the jog found keeps its key and is not said again an hour later.
SAID = settings.of("shades", "home", "reaches", "low_battery", "jog_step")
WATCH = memory.Rule("shades", converges=True, label="shades --no-jog", every_seconds=3600,
                    offset_seconds=54 * 60, reaches=SAID["reaches"])
JOG_RULE = memory.Rule("shades", converges=False, label="shades (the jog)", reaches=SAID["reaches"])

# The jog's step: it must be above the door's 0.02 verify tolerance.
STEP = SAID["jog_step"]
LOW = tuple(SAID["low_battery"])
BAT = {0: "dead", 1: "low", 2: "medium", 3: "good", 4: "plugged-in"}


def shade_keys(readings):
    """Every key whose fields are a shade's — position, battery, signal — the lost family's
    keys included."""
    return sorted(k for k, f in ((readings or {}).get("readings") or {}).items()
                  if f and {"position", "battery", "signal"} <= set(f))


def classify(cells):
    """(word, class, sentence) from a shade's cells, or (None, (non_act, reason), None)."""
    pos = cells.get("position")
    non_act, why = memory.grade(pos)
    if non_act:
        return None, (non_act, why), None
    bat = (cells.get("battery") or {}).get("value")
    sig = (cells.get("signal") or {}).get("value")
    if bat is None and sig is None:
        return "BAD", "no-contact", ("the gateway cannot reach it on any channel — battery and "
                                     "signal both absent. NOT a flat battery")
    if bat in LOW:
        return "BAD", "low-battery", f"battery {BAT.get(bat)} (signal {sig} dBm)"
    return "OK", None, f"battery {BAT.get(bat, bat)}, signal {sig} dBm"


class Shades:
    def __init__(self, book=None, act=None, out=print, rule=WATCH):
        self.book = book or memory.Book(rule)
        self.act = act or door.act
        self.out = out

    # -- the scheduled watcher ----------------------------------------------------------------
    def watch(self, readings):
        """`--no-jog`: held readings, no act. Every shade is sent; an unchanged one gets no row."""
        for key in shade_keys(readings):
            fields = readings["readings"][key]
            cells = {f: fields.get(f) for f in ("position", "battery", "signal")}
            seen = [memory.reading(key, f, c) for f, c in cells.items()]
            word, cls, said = classify(cells)
            if word is None:
                non_act, why = cls
                self.out(f"  {key:<16} {non_act}: {why}")
                self._unjudged(key, seen, memory.on("schedule"), non_act, why)
                continue
            self.out(f"  {key:<16} {word} {cls or ''} — {said}")
            self._record(key, word, cls, said, seen, memory.on("schedule"), person=False)

    def _unjudged(self, key, seen, on, non_act, why):
        """A shade not judged this run: its newest verdict re-sent, `not read this run`, and a
        row carrying the standing key."""
        copied, landed = memory.resend_subject(self.book, key, key, f"{non_act}: {why}",
                                               out=self.out)
        self.book.write(self.book.row(key, on, seen, dict({"verdict": None}, **(copied or {})),
                                      non_act=non_act, reason=why, complete=False,
                                      retry=memory.CLOCK, alerted=landed))

    def _record(self, key, word, cls, said, seen, on, person, extra=None):
        decision = dict({"verdict": word, "class": cls, "detail": said}, **(extra or {}))
        summary = f"{key} {word}" + (f" ({cls})" if cls else "") + f": {said}"
        return memory.send_subject(self.book, key, key, word,
                                   alert.subject_key(word, [cls] if cls else []), summary,
                                   decision, seen, on, out=self.out, person=person,
                                   ledger_ref=(extra or {}).get("ledger_ref"))

    # -- the jog ------------------------------------------------------------------------------
    def jog(self, readings):
        """A person's run: one away act per shade, together; then each restore, whatever the away
        act answered; one second act for a restore not verified; the verdict from the restore's
        `state` where it verified, else the held reading."""
        plan, skipped = {}, []
        for key in shade_keys(readings):
            f = readings["readings"][key]
            pos = (f.get("position") or {}).get("value")
            bat, sig = (f.get("battery") or {}).get("value"), (f.get("signal") or {}).get("value")
            if bat is None and sig is None:
                skipped.append((key, "no contact"))
            elif not isinstance(pos, (int, float)):
                skipped.append((key, "no position to restore"))
            else:
                plan[key] = (float(pos), round(pos - STEP, 4) if pos >= STEP else
                             round(pos + STEP, 4))
        for key, why in skipped:
            self.out(f"  not jogged  {key} ({why}) — its verdict is the held reading")
        self.out(f"  jogging {len(plan)} shade(s), step {STEP}, the away acts together")
        away = {}

        def go(key, target):
            away[key] = self.act(key, "set_position", {"primary": target}, by="shades")

        threads = [threading.Thread(target=go, args=(k, t[1]), name=f"jog-away:{k}")
                   for k, t in plan.items()]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        for key, (pos, target) in sorted(plan.items()):
            restore = self.act(key, "set_position", {"primary": pos}, by="shades")
            second = None
            if not (restore.get("accepted") and restore.get("verified") is True):
                second = self.act(key, "set_position", {"primary": pos}, by="shades")
            final = second if second is not None else restore
            verified = bool(final.get("accepted")) and final.get("verified") is True
            held = readings["readings"][key]
            if verified and isinstance(final.get("state"), dict):
                cells, source = final["state"], "the restore's verify read"
            else:
                cells, source = held, "the held reading"
            cells = {f: cells.get(f) for f in ("position", "battery", "signal")}
            word, cls, said = classify(cells)
            if not verified:
                word, cls = "BAD", "left-off"
                said = (f"LEFT OFF — did not go back to {pos}; it is {STEP} away from where this "
                        f"found it (away accepted={away.get(key, {}).get('accepted')}, restore "
                        f"{_say(restore)}" + (f", second {_say(second)}" if second else "") + ")")
            elif word is None:
                word, cls, said = "OK", None, "restored; " + str(cls[1])
            said = f"{said} — from {source}"
            self.out(f"  {key:<16} {word} {cls or ''} — {said}")
            seen = [memory.reading(key, f, c) for f, c in cells.items()]
            self._record(key, word, cls, said, seen, memory.on("request"), person=True,
                         extra={"away": _brief(away.get(key)), "restore": _brief(restore),
                                "second": _brief(second), "from": source,
                                "ledger_ref": final.get("ledger_ref")})
        for key, why in skipped:
            cells = {f: readings["readings"][key].get(f) for f in ("position", "battery",
                                                                   "signal")}
            word, cls, said = classify(cells)
            seen = [memory.reading(key, f, c) for f, c in cells.items()]
            if word is None:
                self._unjudged(key, seen, memory.on("request"), cls[0], cls[1])
                continue
            self._record(key, word, cls, f"{said} — not jogged ({why}), from the held reading",
                         seen, memory.on("request"), person=True)


def _brief(out):
    if out is None:
        return None
    return {k: out.get(k) for k in ("accepted", "verified", "reason", "ledger_ref")}


def _say(out):
    if out is None:
        return "none"
    if not out.get("accepted"):
        return f"refused {out.get('reason')}"
    return f"verified={out.get('verified')}"


def check(out=print):
    """Read the shades by keyless `state()` at the door and nothing else; rc 1 on the ground's
    faults, rc 0 holding every cell the door serves. Prints both its rules' sets."""
    out(WATCH.line())
    out(JOG_RULE.line())
    # THE SOCKET ROW: one GET /actuator/health at the identity socket, graded
    # on admission alone; never an act and never a fresh read.
    sock = door.socket_row(out)
    process.last_run(WATCH, out)
    try:
        readings = door.state()
    except door.NotConfigured as e:
        out(f"FAIL  env:RAKHWALA_API_BIND  {e}")
        return 1
    except (door.Unreachable, door.Refused) as e:
        out(f"FAIL  door  {e}")
        return 1
    keys = shade_keys(readings)
    out(f"ok    door  {len(keys)} shade(s) served")
    for key in keys:
        for f in ("position", "battery", "signal"):
            c = readings["readings"][key].get(f) or {}
            reason = "" if c.get("as_of") else f" — no reading: {c.get('source')}"
            out(f"ok    {key}.{f}  value={c.get('value')!r} as_of={c.get('as_of')} "
                f"source={c.get('source')}{reason}")
    return 0 if sock else 1


def cycle(rule, out=print):
    """One run of the watcher inside the process."""
    try:
        readings = door.state()
    except (door.NotConfigured, door.Unreachable, door.Refused) as e:
        out(f"FAIL  door  {e}")
        return 1
    rule.book.read_back(shade_keys(readings))
    rule.watch(readings)
    return 0


def run(argv, out=print):
    import argparse
    ap = argparse.ArgumentParser(prog="rakhwala.py shades", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true", help="read the shades at the door")
    ap.add_argument("--no-jog", action="store_true", help="move nothing: the held readings")
    ap.add_argument("--watch", action="store_true",
                    help="with --no-jog: the process, a run at each of its times")
    a = ap.parse_args(argv)
    if a.check:
        return check(out=out)
    if a.watch and not a.no_jog:
        ap.error("--watch is the watcher's, with --no-jog: the jog is a person's run")
    rule = Shades(out=out, rule=WATCH if a.no_jog else JOG_RULE)
    if a.watch:
        return process.forever(WATCH, lambda: cycle(rule, out), rule.book, out=out)
    rc = 0
    try:
        readings = door.state()
        if a.no_jog:
            rule.book.read_back(shade_keys(readings))
            rule.watch(readings)
        else:
            why = process.person_refused(JOG_RULE, rule.book, shade_keys(readings))
            if why:
                out(f"FAIL  refused  {why}")
                rc = 1
            else:
                rule.jog(readings)
    except (door.NotConfigured, door.Unreachable, door.Refused) as e:
        out(f"FAIL  door  {e}")
        rc = 1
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
