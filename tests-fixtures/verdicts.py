"""A test's verdicts: each check is printed as it is made, and the ones that failed are kept by name."""

FAILED: list[str] = []


def check(label: str, ok: object, detail: object = "") -> None:
    """It holds or it does not; `detail` is printed only when it does not."""
    print(f"{'ok  ' if ok else 'FAIL'}  {label}" + (f"\n          {detail}" if detail and not ok else ""))
    if not ok:
        FAILED.append(label)


def same(label: str, got: object, want: object = True) -> None:
    """What was got is what was wanted; both are printed when it is not."""
    check(label, got == want, f"got  {got!r}\n          want {want!r}")
