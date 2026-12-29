"""An act a rule may do once, and then not again until a person enables it.

THE STATE IS THE SUBJECT'S NEWEST ROW in the decision ledger, `decision.enabled`; no row reads as
disabled. Nothing but a person's answer enables: no clock, no restart, no second trigger.

STORED BEFORE THE ACT. `take` reads the last state from the store, writes the use, and only then
lets the caller act; a state that cannot be read or a use that cannot be stored is a refusal. So a
crash between the two leaves it disabled. `give_back` undoes a use whose act was never sent.

A USE OWES AN ANSWER. The use's row carries `owed`, due a set number of minutes on. A person's
answer pays it; past due, `tick` raises the alarm, and that pays it. An alarm that did not post stays
owed and is tried at the next tick.
"""
import collections.abc
import datetime
import threading
import typing

from logic import memory

# THE REFUSALS THAT COME BEFORE ANYTHING IS SENT: the use is given back. Every other outcome, an act
# with no answer above all, counts as used, because the thing may have moved.
NEVER_SENT = frozenset({
    "precondition-unmet", "unknown-precondition", "stale-precondition", "not-owner", "wrong-world",
    "not-admitted", "busy", "warming", "no-such-device", "not-controllable", "owner-not-connected"})


class Once:
    """One act's use, answer and alarm. `subjects` are every subject of the book, read together: a
    read of one alone would let a blind process forget what another owes."""

    def __init__(self, book: 'memory.Book', subject: str, subjects: collections.abc.Callable[..., typing.Any], minutes: int,
                 alarm: collections.abc.Callable[..., typing.Any], clock: collections.abc.Callable[..., typing.Any]) -> None:
        self.book = book
        self.subject = subject
        self.subjects = subjects
        self.minutes = minutes
        self.alarm = alarm
        self.clock = clock
        self.lock = threading.Lock()

    def newest(self) -> dict[str, typing.Any] | None:
        return self.book.newest.get(self.subject)

    def enabled(self) -> bool:
        return bool(((self.newest() or {}).get("decision") or {}).get("enabled"))

    def _due(self, row: dict[str, typing.Any]) -> datetime.datetime | None:
        return memory.parse_at(((row or {}).get("owed") or {}).get("due"))

    def take(self, on: dict[str, str]) -> tuple[dict[str, typing.Any] | None, str | None]:
        """(the use's row, None) once the use is stored, or (None, why not)."""
        with self.lock:
            if not self.book.read_back(self.subjects()):
                return None, "whether it is enabled could not be read"
            if not self.enabled():
                return None, "it is not enabled: it opens once, until a person enables it again"
            due = datetime.datetime.fromtimestamp(self.clock() + self.minutes * 60,
                                                  datetime.UTC)
            r = self.book.row(self.subject, on, decision={"enabled": False, "used": True},
                              owed={"answer": self.subject, "due": due.isoformat(timespec="seconds")})
            why = self.book.write_now(r)
            return (None, f"its use could not be stored: {why}") if why else (r, None)

    def give_back(self, use: dict[str, typing.Any], reason: str | None) -> None:
        """The act was never sent, so the use is undone, unless something was said since."""
        with self.lock:
            if self.newest() is not use:
                return
            self.book.write(self.book.row(
                self.subject, use["on"], decision={"enabled": True, "returned": reason},
                pays=memory.key_of_row(use)))

    def answer(self, enable: bool) -> tuple[bool, str]:
        """A person's answer: (done, what to tell them)."""
        with self.lock:
            if not self.book.read_back(self.subjects()):
                return False, "Not done: the last state could not be read. Try again."
            last = self.newest()
            owed = memory.is_owed_unpaid(last)
            if not enable and not owed:
                return True, ("Nothing is waiting for an answer. The next opening is "
                              + ("enabled." if self.enabled() else "not enabled."))
            if enable and self.enabled():
                return True, "It is enabled already."
            why = self.book.write_now(self.book.row(
                self.subject, memory.on("request"), decision={"enabled": enable, "answered": owed},
                pays=memory.key_of_row(last) if owed else None))
            if why:
                return False, f"Not done: it could not be stored ({why}). Try again."
            return True, ("Enabled: the next arrival opens it, once." if enable else
                          "Answered. It stays disabled until you enable it.")

    def tick(self) -> dict[str, typing.Any] | None:
        """Raise the alarm of a use nobody answered in time. Returns the row written, or None."""
        with self.lock:
            if not self._late() or not self.book.read_back(self.subjects()) or not self._late():
                return None
            use = self.newest()
            ok, _why = self.alarm(use)
            if not ok:
                return None
            return self.book.write(self.book.row(
                self.subject, memory.on("due"), decision={"enabled": False, "alarmed": True},
                alerted=True, pays=memory.key_of_row(use)))

    def _late(self) -> bool:
        use = self.newest()
        if not memory.is_owed_unpaid(use):
            return False
        due = self._due(use)
        return due is None or due.timestamp() <= self.clock()
