"""The rows `api --check` prints, and the exit they come to."""
import sys
import typing


class Rows:
    """The rows of the check: name, whether it is good, and what was seen. A name in `inconclusive` is a vendor, a device
    or the store that did not answer: rc 3, never a rollback."""

    def __init__(self) -> None:
        self.rows: list[tuple[str, bool, str]] = []
        self.inconclusive: list[str] = []

    def row(self, name: str, ok: bool, detail: str) -> None:
        self.rows.append((name, ok, detail))

    def finish(self) -> typing.NoReturn:
        """Print them and exit: 1 a red one, 3 an inconclusive one, 0 all good."""
        # THE VERDICT FIRST. A deploy may quote this stdout into one journal line and cut it after
        # ~600 characters, so a FAIL row below the first few is invisible to everyone reading the
        # deploy.
        failing = [name for name, ok, _ in self.rows if not ok]
        if failing:
            print("FAIL rows: " + ", ".join(failing))
        bad = 0
        for name, ok, detail in self.rows:
            mark = "ok  " if ok and name not in self.inconclusive else ("INC " if ok else "FAIL")
            print(f"{mark}  {name!s:<32} {detail}")
            bad += 0 if ok else 1
        if bad:
            print(f"\n{int(bad)} prerequisite(s) unmet — this ground cannot serve the API half yet.")
        elif self.inconclusive:
            # THE CAUSE IS NAMED, the store beside a vendor or a device: a row the
            # validator refuses is the store behind the register job's corrections, not a subject
            # that did not answer.
            print("\nINCONCLUSIVE: " + ", ".join(self.inconclusive) + " — the ground and the code are "
                  "fine; a vendor or a device did not answer, a kept certificate ends within 60 days, or the store holds a row the "
                  "validator refuses until the register job's corrections land (rc 3, never a "
                  "rollback)")
        else:
            print("\nthis ground can serve the API half: python3 rakhwala.py api")
        sys.exit(1 if bad else 3 if self.inconclusive else 0)
