"""`rakhwala.py register`: the register to the store, in one save; its check, and the snapshot of the store's rows."""
import argparse
import os
import sys

import register_publish


def run(argv: list[str]) -> None:
    """The register's writer: the whole set to the store, in one save (the ONE store).

    rakhwala.py register --publish           compose the five sets and save them
    rakhwala.py register --publish --echo    ...and print the store's own rows back
    rakhwala.py register --check             prerequisites and the composed counts, no save
    rakhwala.py register --snapshot [--out DIR]  write the snapshot: the fourteen curated
                                             tables of THIS world's store and their stamp,
                                             into the tree's tests-fixtures

    ONE store; live device state alone stays composed per read.
    The five lists are saved as all there are, against the lists got before the front composed: a
    row somebody put in meanwhile makes the save be refused and the register composed again.
    """
    ap = argparse.ArgumentParser(prog="rakhwala.py register",
                                 description="publish the register to the store")
    ap.add_argument("--publish", action="store_true")
    ap.add_argument("--echo", action="store_true",
                    help="ask the door for every stored row back (?echo=rows)")
    ap.add_argument("--check", action="store_true", help="prerequisites by name, no PUT")
    ap.add_argument("--snapshot", action="store_true",
                    help="write the snapshot of this world's store into the tree")
    ap.add_argument("--out", help="where --snapshot writes (default: tests-fixtures/register-seed)")
    a = ap.parse_args(argv)
    if not (a.publish or a.check or a.snapshot):
        ap.print_help()
        sys.exit(2)
    if a.snapshot:
        snapshot(a.out)
    elif a.check:
        from commands import register_check
        register_check.run()
    else:
        from commands import register_job
        register_job.run(a.echo)


def snapshot(out: str | None) -> None:
    """THE SNAPSHOT IS A READ AND A FILE WRITE, never a store write. It is taken on a development box against the world the
    stamp names, and the developer commits what it wrote."""
    import register_snapshot
    world = os.environ.get("KHAJANA_ENVIRONMENT") or os.environ.get("RAKHWALA_ENVIRONMENT")
    if not world:
        sys.exit("register --snapshot: not configured: KHAJANA_ENVIRONMENT — the stamp "
                 "names the world it was read from, and this will not guess one")
    try:
        rows = register_snapshot.take(register_publish.read_rows)
    except register_publish.PublishError as e:
        sys.exit(f"register --snapshot: {e}")
    stamp = register_snapshot.write(rows, world, out=out)
    print(f"snapshot  world {stamp['world']}  read {stamp['read_at']}  "
          + ", ".join(f"{t} {n}" for t, n in stamp["counts"].items()))
