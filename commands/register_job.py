"""`rakhwala.py register --publish`: the corrections, the front's composition saved in one save, and its grade."""
import sys
import traceback
import typing
from collections.abc import Sequence

import corrections
import corrections_declared
import front
import register
import register_publish
import register_store
import register_validate

import fault_log
from commands.found import Refusal, Row

logger = fault_log.logger


def run(echo: bool) -> None:
    # THE JOB'S OUTPUT IS IN ORDER, AND ITS LAST LINE SAYS WHICH ARM IT IS.
    # The run door merges stdout and stderr into one pipe (`2>&1 | sed | logger`), and a pipe
    # block-buffers stdout while stderr is not — so a verdict written to stderr overtook the lines
    # above it and the job's last line was not the line it wrote last. Every line goes to stdout,
    # line-buffered from here, and the final write on every exit is the arm line: `nothing
    # published`, `published; the validator refuses nothing`, `published; the validator refuses N
    # row(s): ...`, or `published; the grade did not run: ...` — each within one journal message.
    try:
        reconfigure = getattr(sys.stdout, "reconfigure", None)
        if reconfigure is not None:      # a stream that is not text stays as it is
            reconfigure(line_buffering=True)
    except ValueError:
        pass   # and so does one that will not change
    # AN EXIT NOBODY WROTE STILL ENDS ON THE ARM LINE: an exception the job did not expect is
    # printed on the same stream, and the arm line says whether the publish had landed.
    published = {"done": False}
    try:
        publish(echo, published)
    except SystemExit:
        raise
    except Exception as e:   # the arm line is the final write on every exit
        logger.exception("register_job: run")
        traceback.print_exc(file=sys.stdout)
        print(f"register: {type(e).__name__}: {e}")
        arm(published["done"], grade_error=(f"the job failed before its grade: {type(e).__name__}"
                                             if published["done"] else None))
        sys.exit(1)


def arm(published: bool, refusals: Sequence[Refusal] = (), grade_error: str | None = None) -> None:
    """The last line of every exit: which arm it is."""
    for line in register_validate.row_lines(refusals):
        print(line)
    print(register_validate.arm_line(
        published, register_validate.refused_names(refusals), grade_error))
    sys.stdout.flush()


def stop(said: object, code: int) -> typing.NoReturn:
    """Nothing is published, and why."""
    print(f"register: {said}")
    arm(False)
    sys.exit(code)


def publish(echo: bool, published: dict[str, bool], tries: int = 3) -> None:
    # THE CORRECTIONS LAND BEFORE THE COMPOSITION, AND AGAIN AFTER THE PUBLISH.
    # Before: a store that has never held a reach row, or a curated
    # route that names none, is a composition the reach rule refuses — and the declared
    # corrections are the only writer that can give it them, so applying them only after a
    # publish that cannot happen would never let a world arrive. After: the whole-set PUT
    # writes back what the composition read, so a correction the composition read stale is
    # reverted by it, and the second pass lands it again. Both passes are idempotent: a
    # correction already landed is read as landed and never written twice.
    # KHAJANA IS TOLD THE KINDS FIRST. Told again it changes nothing; a build that adds a column
    # is the build that describes it.
    try:
        register_publish.describe_kinds()
    except register_publish.PublishError as e:
        stop(f"the kinds were not described: {e}", 1)

    # This process's own hold is not filled yet, so its reads below see what the first pass
    # wrote; the FRONT's hold is older than this pass, so the front is asked for a fresh
    # composition below — or the publish retires the row the pass just posted.
    before_ok = corrections_pass("before")
    held_composition()
    # WHAT IS HELD IS GOT BEFORE THE FRONT COMPOSES, so a row a person puts in meanwhile makes the
    # publish be refused as a whole; it is then composed again, and the row is never removed.
    try:
        held_lists = register_publish.held_lists()
        devices = front.devices(fresh=True)
    except register_publish.PublishError as e:
        stop(e, 1)
    except front.Refused as e:
        stop(f"owner-not-composed — the front held its composition and then refused "
             f"it: {e}. Nothing is published.", 3)
    except front.Unreachable as e:
        stop(f"owner-unreachable — {e}", 1)
    say_kept(devices)
    sets = sets_of(devices)
    try:
        receipt = register_publish.publish(sets, devices, held_lists, echo_rows=echo)
    except register_publish.ListChanged as e:
        if tries > 1:
            print(f"register: {e} — composing again")
            return publish(echo, published, tries - 1)
        stop(e, 1)
    except register_publish.PublishError as e:
        stop(e, 1)
    published["done"] = True
    say_written(sets, receipt, echo)
    finish(devices, left_out(receipt), register_publish.check_receipt(sets, receipt), before_ok)


def finish(devices: list[Row], left: list[Refusal], problems: list[str], before_ok: bool) -> typing.NoReturn:
    """The corrections again, the grade, and the exit."""
    if problems:
        for p in problems:
            print(f"FAIL {p}")
        refusals, grade_error = grade(devices, left)
        arm(True, refusals, grade_error)
        sys.exit(1)
    print("receipt whole: every set's written count matches what was sent")

    # A FAILURE HERE DOES NOT UNDO THE PUBLISH and must not be reported as though it did.
    # The publish is already committed and whole; this exits non-zero naming what did not
    # land, which is a different sentence from "the register did not publish".
    after_ok = corrections_pass("after")
    if not after_ok:
        print("THE PUBLISH ABOVE LANDED AND IS WHOLE")
    refusals, grade_error = grade(devices, left)
    arm(True, refusals, grade_error)
    if not (before_ok and after_ok) or grade_error is not None:
        sys.exit(1)
    if refusals:
        sys.exit(3)
    sys.exit(0)


def corrections_pass(when: str) -> bool:
    """Land what is declared and is not in the store. True when nothing was refused or unmatched."""
    try:
        outstanding, resolved, unmatched = corrections.outstanding_corrections()
    except register_publish.PublishError as e:
        print(f"FAIL corrections ({when}): {e}")
        return False
    if not (outstanding or resolved or unmatched):
        print(f"corrections   ({when}) none declared — the file is empty or gone, which is "
              f"the finished state")
        return True
    if when == "after":
        for c in resolved:
            print(f"corrections   {corrections_declared.correction_name(c)} {corrections_declared.correction_address(c)} "
                  f"already correct in the store ({c.get('ticket', 'no ticket')}) — delete "
                  f"this entry")
    applied: list = []
    ok = True
    try:
        corrections.apply_corrections(outstanding, done=applied)
    except register_publish.PublishError as e:
        print(f"FAIL corrections ({when}): {e}")
        ok = False
    finally:
        for c, reply in applied:
            if c.get("door") == "retire":
                print(f"corrections   ({when}) RETIRED {c['table']} "
                      f"[{corrections_declared.correction_address(c)}] outcome "
                      f"{reply.get('outcome')!r} ({c.get('ticket', 'no ticket')})")
                continue
            print(f"corrections   ({when}) wrote {reply.get('table')} {reply.get('id')} "
                  f"<- {', '.join(reply.get('changed') or [])} "
                  f"[{corrections_declared.correction_address(c)}] ({c.get('ticket', 'no ticket')})")
    for c, why in unmatched:
        print(f"FAIL corrections ({when}): {corrections_declared.correction_name(c)} "
              f"{corrections_declared.correction_address(c)} — {why}")
    return ok and not unmatched


def held_composition() -> None:
    # THE COMPOSITION IS THE OWNER'S. Composing asks each gateway what it
    # holds, a read on that reach's one session, so this job composes nothing: it reads the
    # production front's verdict ONCE, and publishes the front's composition only when it is
    # held. Not held: `owner-not-composed`, rc 3 — the inconclusive class, never a failed
    # deploy — and nothing is published. The front down: `owner-unreachable`, rc 1. It opens no
    # gateway, whoever runs it and wherever.
    try:
        verdict = front.health()
    except front.NotConfigured as e:
        stop(e, 1)
    except (front.Unreachable, front.Refused) as e:
        stop(f"owner-unreachable — {e}", 1)
    comp = verdict.get("composition")
    if comp != "held":
        stop(f"owner-not-composed — the front's composition is {comp!r}"
             + (f", failed on {verdict.get('composition_failed')}: "
                f"{verdict.get('composition_detail')}" if comp == "failed" else "")
             + ". Nothing is published; the store keeps its rows.", 3)


def say_kept(devices: list[Row]) -> None:
    """The devices that are written back as they are stored, and whose they are."""
    # A DARK GATEWAY'S FAMILY IS ITS STORED ROWS, PUBLISHED BACK AS THEY WERE.
    families = sorted({str((d.get("$held") or {}).get("family")) for d in devices
                         if d.get("$held")})
    if families:
        print(f"register: {sum(1 for d in devices if d.get('$held'))} device(s) of "
              f"{', '.join(families)} are the store's last publish — the gateway did not "
              f"answer; they are written back unchanged")
    theirs = [d for d in devices if d.get("$another_server")]
    if theirs:
        print(f"register: {len(theirs)} device(s) of "
              + ", ".join(sorted({d["$another_server"]["reach"] for d in theirs}))
              + " are another server's; they are written back as they are stored")


def sets_of(devices: list[Row]) -> Row:
    """The five sets a publish saves, each route with a reach that has a row."""
    # THE TYPES, DRIVERS AND FACTS ARE SAVED TOO, so they are read from the store's writer and
    # never from a copy, refused by name past the hold's budget.
    try:
        register_store.reread()
    except register_store.StoreUnavailable as e:
        stop(f"the register hold {e}", 1)
    sets, dropped = register_publish.compose_sets(
        devices, register.device_types(), register.drivers(), register.knowledge())
    for name, keys in dropped.items():
        print(f"warn: '{name}' carries key(s) the store has no column for: {keys}")
    # A ROUTE WITH NO REACH, OR A REACH WITH NO ROW, IS A PUBLISH REFUSAL.
    refused = register_publish.reach_refusals(sets["routes"], set(register_store.reaches()))
    if refused:
        for r in refused:
            print(f"REFUSED {r}")
        stop("the publish is refused — every route names a reach that has a row", 1)
    return sets


def left_out(receipt: Row) -> list[Refusal]:
    # WHAT THE PUBLISH LEFT OUT, by the names the validator gives. The grade below names a
    # device again, from the same composition; each is said once.
    return [(register_validate.KINDS[k][1](
                    {"subject": key[0], "fact": key[1]} if k == "knowledge" else
                    {"key": key, "type": key, "driver": key}), f"not saved: {why}")
                for k in register_validate.KINDS
                for key, why in ((receipt.get(k) or {}).get("left") or {}).items()]


def say_written(sets: Row, receipt: Row, echo: bool) -> None:
    for name in ("devices", "routes", "device_types", "drivers", "knowledge"):
        entry = receipt.get(name) or {}
        print(f"{name:14} written {entry.get('written')} retired {entry.get('retired')} "
              f"-> {entry.get('table')}")
    if echo:
        for name in sets:
            rows = (receipt.get(name) or {}).get("rows")
            if rows is not None:
                print(f"{name:14} store holds {len(rows)} live row(s)")


def grade(devices: list[Row], left: list[Refusal]) -> tuple[list[Refusal], str | None]:
    # THE GRADE, AFTER THE PUBLISH: the store's rows read DIRECTLY —
    # `register_publish.read_rows`, the read the corrections pass uses — never through a hold
    # filled before the after-pass, and the front's composition in its served form. A read
    # that fails is rc 1 naming the store, never a grade of held rows. A refused row is rc 3 —
    # the inconclusive class the run door reads by `rc_inconclusive` — only where the job would
    # otherwise exit 0: a receipt mismatch or a correction that did not land stays rc 1, and
    # its output names the refused rows too.
    try:
        graded = register_validate.from_store(register_publish.read_rows)
        graded["devices"] = devices
        said = {name for name, _why in left}
        return left + [r for r in register_validate.grade(graded)
                           if r[0] not in said], None
    except Exception as e:   # the store's refusal, named on the arm line
        logger.exception("register_job: grade")
        return left, f"{type(e).__name__}: {e}"
