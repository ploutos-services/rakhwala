"""What a run of `register` has read, and the types its parts hand each other."""
import typing

Row = dict[str, typing.Any]
Refusal = tuple[str, str]


class CheckTape:
    """A check's stdout, written through and kept, so its red lines can be said again last.

    THE RUN DOOR SERVES A CHECK'S LAST 8000 BYTES. Red reasons printed above many advice lines
    never reach the reply. A red block is a line starting
    `FAIL` and the indented lines under it; `red_blocks()` returns them in order, so the check
    repeats them directly above its verdict, where the tail keeps them.
    """

    def __init__(self, out: typing.TextIO) -> None:
        self.out, self._text = out, list[str]()

    def write(self, s: str) -> int:
        self._text.append(s)
        return self.out.write(s)

    def flush(self) -> None:
        self.out.flush()

    def red_blocks(self) -> list[str]:
        red: list[str] = []
        inside = False
        for line in "".join(self._text).splitlines():
            if line.startswith("FAIL"):
                inside = True
            elif not line.startswith(" "):
                inside = False
            if inside:
                red.append(line)
        return red


class Found:
    """What the check has read so far, and the names of what is red."""

    def __init__(self) -> None:
        self.bad: list[str] = []
        self.stored: dict[str, list[Row]] | None = None          # the store's rows by table, from one read
        self.sets: Row | None = None            # the five sets a publish would save
        self.devices: list[Row] = []
        self.unreachable: list[Row] = []       # the gateway families that did not answer
