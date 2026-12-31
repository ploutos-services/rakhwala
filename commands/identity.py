"""`rakhwala.py identity`: what each device is, read at the front and written to its own table."""
import argparse
import datetime
import sys
import typing

import estate_publish
import front
import identity
import register_publish

from commands.found import Row

DOC = """What each device IS -- read at the front, written to its own table.

    rakhwala.py identity           read every MAC device's state() at the front; write nothing
    rakhwala.py identity --write   ...and write each device's row to ha_sweep_identity
    rakhwala.py identity --check   prerequisites, and the sweep's newest sighting against the
                                   identity table's newest row

TOUCHES NO DEVICE. The owner reads each device's identity on its own
session and serves it in state() as a `meta` field; this reads state() at the front's door
(RAKHWALA_FRONT_URL), by its own certificate, for every MAC device the front's partial pair composes —
running to the end with a gateway family dark, and naming it — and writes the identity job's
own table through the row door: mac, model, serial, identity_note, as_of (when the front served
this read), source `front`. A device whose reach another server owns is that server's to write,
and is passed over; one with no route is written by every server, from the same stored rows.
A cell the front did not serve is carried from the row it read, so a
device that stops answering keeps the identity it last gave.

WHERE NOTHING ANSWERS THE RECORD IS THE DELIVERABLE. identity_note says what is missing and
why, from the driver's own account. A blank says nothing; a sentence says what to look for.

WHEN IT RUNS. On the front's ground, from one schedule after the last of the homes' sweeps; `--check` is red when a sweep ran after it."""


def newest(rows: list[Row], col: str) -> datetime.datetime | None:
    """The newest instant in a column — parsed, never compared as text: the store serves
    `as_of` in its own offset and the sweep writes `last_seen` in UTC."""
    vals = []
    for r in rows:
        v = r.get(col)
        if not v:
            continue
        try:
            vals.append(datetime.datetime.fromisoformat(str(v)))
        except ValueError:
            continue   # a cell that is no time is not the newest one
    return max(vals) if vals else None


def check() -> typing.NoReturn:
    """The need, and the order of the two jobs."""
    rc = 0
    try:
        front_url = front.url()
        row = ("ok   ", "env:RAKHWALA_FRONT_URL", front_url)
    except front.NotConfigured as e:
        row = ("FAIL ", "env:RAKHWALA_FRONT_URL", str(e))
        rc = 1
    print(f"{row[0]}{row[1]:24s} {row[2]}")
    # THE ORDER OF THE TWO JOBS: identity runs after the later sweep, so the
    # sweep rows' newest last_seen is older than the identity rows' newest as_of. A sweep
    # that ran after it is red — never graded on `created`.
    try:
        held = estate_publish.read_rows(sets=["sweep_macs", "sweep_identity"])
        seen = newest(held.get("sweep_macs") or [], "last_seen")
        asof = newest(held.get("sweep_identity") or [], "as_of")
        ok = bool(seen and asof and asof >= seen)
        print(f"{'ok   ' if ok else 'FAIL '}{'order:sweep-then-identity':24s} "
              f"newest sweep last_seen {seen}, newest identity as_of {asof}"
              + ("" if ok else " — a sweep ran after the last identity run"))
        rc = rc or (0 if ok else 1)
    except register_publish.PublishError as e:
        print(f"FAIL {'store:read':24s} {e}")
        rc = 1
    print(f"\nstatus: {'ok' if rc == 0 else 'failed'}")
    sys.exit(rc)


def read_front() -> tuple[list[Row], dict[str, Row]]:
    """(devices, the rows the table holds, by MAC). A front or a store that does not answer ends the run."""
    try:
        devices, lost = front.partial()
    except (front.NotConfigured, front.Unreachable, front.Refused) as e:
        print(f"identity: {e}", file=sys.stderr)
        sys.exit(1)
    for u in lost:
        print(f"lost  {u.get('family')}: {u.get('reason')} (fills {', '.join(u.get('types') or [])})")
    try:
        held_rows = estate_publish.read_rows(sets=["sweep_identity"]).get("sweep_identity") or []
    except register_publish.PublishError as e:
        print(f"identity: the identity table did not answer: {e}", file=sys.stderr)
        sys.exit(1)
    held = {}
    for r in held_rows:
        n = {register_publish._norm_key(k): v for k, v in r.items()}
        held[(n.get("mac") or "").upper()] = {
            "model": n.get("model"), "serial": n.get("serial"),
            "identity_note": n.get(register_publish._norm_key("identity_note"))}
    return devices, held


def served(d: Row) -> tuple[Row | None, bool]:
    """What the front serves of a device; None where it has no route or is another server's, and is it another's."""
    if not d.get("routes"):
        return None, False
    try:
        return front.state(d["key"]), False
    except front.Refused as e:
        if isinstance(e.detail, dict) and e.detail.get("reason") == "not-owner":
            return None, True
        return {"meta_error": f"the front refused the read: {e}"}, False
    except front.Unreachable as e:
        return {"meta_error": str(e)}, False


def say(rows: list[tuple[Row, Row]], theirs: list[Row]) -> None:
    """What each device said of itself, for a person."""
    if theirs:
        print(f"{len(theirs)} device(s) are another server's, and are written there: "
              + ", ".join(str(d.get("name")) for d in theirs))
    known = [r for _d, r in rows if r["model"] or r["serial"]]
    print(f"\n{len(rows)} MAC device(s); {len(known)} carry a model or a serial; "
          f"{len(rows) - len(known)} carry a reason\n")
    for d, r in sorted(rows, key=lambda x: ((x[0].get("house") or ""), x[0].get("name") or "")):
        print(f"{(d.get('house') or '--'):3s} {(d.get('name') or '')[:30]:30s} "
              f"{(r['model'] or '-')[:34]:34s} {(r['serial'] or '-')[:20]:20s}")
        if r["identity_note"]:
            print(f"       {r['identity_note'][:150]}")


def write(rows: list[tuple[Row, Row]]) -> typing.NoReturn:
    """Save each row. Exits 1 when one was refused."""
    failed = 0
    for _d, r in rows:
        try:
            register_publish.upsert_row(estate_publish.TABLES["sweep_identity"], r)
        except register_publish.PublishError as e:
            failed += 1
            print(f"FAIL {r['mac']}: {e}", file=sys.stderr)
    print(f"\n{len(rows) - failed} row(s) written to ha_sweep_identity, {failed} refused")
    sys.exit(1 if failed else 0)


def run(argv: list[str]) -> None:
    ap = argparse.ArgumentParser(prog="rakhwala.py identity",
                                 description=DOC,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--write", action="store_true",
                    help="write each device's row to ha_sweep_identity")
    ap.add_argument("--check", action="store_true", help="prerequisites by name")
    a = ap.parse_args(argv)
    if a.check:
        check()
    devices, held = read_front()
    rows, theirs = [], []
    for d in devices:
        mac = ((d.get("ids") or {}).get("mac") or "")
        if not mac or not str(d.get("key") or "").startswith("mac:"):
            continue
        got, another = served(d)
        if another:
            theirs.append(d)
            continue
        at = datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds")
        r = identity.row(d, got, held.get(mac.upper(), {}), at)
        if r:
            rows.append((d, r))
    say(rows, theirs)
    if a.write:
        write(rows)
    else:
        print("\nnothing written — pass --write to write each row to ha_sweep_identity")
