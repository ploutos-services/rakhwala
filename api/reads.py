"""Whether a read that says anything of the homes is refused to a caller without a name, or only written down.

`RAKHWALA_READS` is `watch` or `closed`. `watch` answers everybody and writes one line an hour for each caller that
`closed` would refuse, so a home sees who still asks without a name before anybody is turned away. Unset, or any other
word, the program does not start; a process that got past its start all the same refuses, and never opens by mistake.
"""
import logging
import os
import time
import typing

WATCH, CLOSED = "watch", "closed"
LINE_EVERY_SECONDS = 3600

log = logging.getLogger("rakhwala.reads")

# (address, over what, door, name) -> when its line was last written
_said: dict[tuple[str, str, str, str], float] = {}


def setting(raw: str | None) -> str:
    """`watch` or `closed`; ValueError by the setting's name on anything else, nothing included."""
    word = (raw or "").strip()
    if word not in (WATCH, CLOSED):
        raise ValueError(f"RAKHWALA_READS is {word!r} — it says whether a read without a name is only written down "
                         f"({WATCH!r}) or refused ({CLOSED!r}), and has no default")
    return word


def watching() -> bool:
    return (os.environ.get("RAKHWALA_READS") or "").strip() == WATCH


def came_from(client: typing.Any, headers: typing.Any) -> tuple[str, str]:
    """(address, over what) of a request. The proxy's two headers are read on the listener that admits the proxy alone."""
    if isinstance(client, (tuple, list)) and client and client[0] == "entry":
        return headers.get("x-real-ip") or "an address the proxy did not say", headers.get("x-forwarded-proto") or "?"
    return "this machine", "its own listener"


def unnamed(came: tuple[str, str], door: str, name: str, why: str, now: float | None = None) -> bool:
    """Writes down a read that `closed` would refuse, once an hour for each caller and door. True where it wrote."""
    at = time.monotonic() if now is None else now
    for old in [k for k, t in _said.items() if at - t >= LINE_EVERY_SECONDS]:
        del _said[old]
    who = (*came, door, name)
    if who in _said:
        return False
    _said[who] = at
    log.info("reads: %s over %s asked GET %s as %s: %s", came[0], came[1], door, name or "nobody", why)
    return True
