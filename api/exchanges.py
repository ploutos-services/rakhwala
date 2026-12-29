"""One exchange on a reach's lock, over its held session, and what an error costs: the session, the rest of the cycle, or neither."""
import collections.abc
import typing

import fault_log

if typing.TYPE_CHECKING:
    import acts
    import reaches


logger = fault_log.logger


class BadAnswer(RuntimeError):
    """A vendor answered, and not with what was asked."""


class DeadlinePassed(Exception):
    """An act's entry reached the lock past its deadline, at a take before the write."""


def _on_reach(reach: 'reaches.Reach', fn: collections.abc.Callable[..., typing.Any], *args: typing.Any,
              deadline: 'acts.Deadline | None' = None) -> typing.Any:
    """Run one wire exchange on the reach's lock, handing its held session and its recorder to the
    wire. A `deadline` is tested at the take — once the lock is held, before the exchange."""
    import seam

    def provider(sign_in: collections.abc.Callable[..., typing.Any], values: dict[str, typing.Any]) -> typing.Any:
        return reach.held_session(sign_in, dict(values, mint=mint_inputs()))

    def run() -> dict[str, typing.Any] | tuple[typing.Any, dict[str, typing.Any] | None] | None:
        if deadline is not None and deadline.passed():
            raise DeadlinePassed()
        seam._SESSION.provider = provider
        seam._SESSION.recorder = reach.recorder
        try:
            got = fn(*args)
        except Exception as e:
            # THE WIRE DECIDES WHAT AN ERROR COSTS THE SESSION: the held session is dropped
            # on a lost session and on a lockout, its cause carried to the reach; an unanswered
            # exchange keeps it. No arm drops a session on an error it was not told is a lost one.
            logger.exception("exchanges: run")
            cost = getattr(e, "cost", None)
            if cost in ("session-lost", "locked-out"):
                reach.drop_session(cost)
            reach.note_until(e)
            raise
        finally:
            seam._SESSION.provider = None
            seam._SESSION.recorder = None
        answered = getattr(reach.session, "answered", None)
        if callable(answered):
            answered()
        return got
    return reach.exchange(run)


def _last_error(failures: list[typing.Any], key: str) -> str:
    """THE REACH'S LAST ERROR IS THE CYCLE'S: the bare word `sign-in-floor` only when every
    failing read of the cycle met the floor, else the first failure, named."""
    if all(getattr(e, "cost", None) == "sign-in-floor" for e in failures):
        return "sign-in-floor"
    e = next(f for f in failures if getattr(f, "cost", None) != "sign-in-floor")
    return f"{key}: {type(e).__name__}: {e}"


def _stops_cycle(e: typing.Any) -> bool:
    """A lockout or a refused token ends the cycle: nothing more is sent on the reach in it."""
    return getattr(e, "cost", None) in ("locked-out", "token-refused", "token-wait")


def mint_inputs() -> tuple[collections.abc.Callable[..., typing.Any], str]:
    """THE MINT'S TWO INPUTS, READ BY THE OWNER: the OTP mailbox's read — a non-driver
    client in a module of its own — and the host's own name, the device name the mint enrols
    under. The alarm.com wire reads neither."""
    import socket

    import otp_mailbox
    return otp_mailbox.read_code, socket.gethostname()
