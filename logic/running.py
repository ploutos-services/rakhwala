"""What every rule's command shares: the readings its --check prints, and how a run ends."""
import collections.abc
import typing

from logic import door, memory, process

Out = collections.abc.Callable[[str], typing.Any]


def ground(rule: memory.Rule, out: Out) -> bool:
    """The first rows of a check: the identity socket's health, graded on admission alone — never an act and never a fresh read — and the
    rule's last run. Whether the socket admits this process."""
    green = door.socket_row(out)
    process.last_run(rule, out)
    return green


def readings(out: Out, ask: collections.abc.Callable[[], dict] | None = None) -> dict | None:
    """The door's held readings, or None after the line that says why there are none."""
    try:
        return (ask or door.state)()
    except door.NotConfigured as e:
        out(f"FAIL  env:RAKHWALA_API_SOCKET  {e}")
    except door.Unreachable as e:
        out(f"FAIL  door  {e}")
    except door.Refused as e:
        out(f"FAIL  door  refused state(): {e}")
    return None


def cells(got: dict, asked: collections.abc.Iterable[tuple[str, collections.abc.Iterable[str]]], out: Out) -> list[str]:
    """A line for each cell of `asked`, (key, its fields); returns the keys that the door does not carry."""
    absent = []
    for key, fields in asked:
        held = (got.get("readings") or {}).get(key)
        if held is None:
            out(f"FAIL  {key}  the door's answer carries no such key")
            absent.append(key)
            continue
        for f in fields:
            c = held.get(f) or {}
            why = "" if c.get("as_of") else f" — no reading: {c.get('source')}"
            out(f"ok    {key}.{f}  value={c.get('value')!r} as_of={c.get('as_of')} source={c.get('source')}{why}")
    return absent


def ended(book: memory.Book, work: collections.abc.Callable[[], int], out: Out,
          away: collections.abc.Callable[[Exception], typing.Any] | None = None) -> int:
    """`work()`'s exit code, its rows flushed whatever ended it. A row left unwritten is what the code then says.
    `away` is told of a door that gave nothing."""
    rc = 0
    try:
        rc = work()
    except (door.NotConfigured, door.Unreachable, door.Refused) as e:
        out(f"FAIL  door  {e}")
        if away:
            away(e)
        rc = 1
    except SystemExit as e:
        # A STOP TAKES THE SAME PATH: SIGTERM raises SystemExit, and the flush below runs before main's heartbeat.
        rc = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
        if e.code is not None and not isinstance(e.code, int):
            out(str(e.code))
    except KeyboardInterrupt:   # a person stopped it
        out("interrupted — the rows decided so far are flushed before the exit")
        rc = 130
    finally:
        left = book.finish()
        if left:
            rc = memory.unwritten_exit(left)
    return rc
