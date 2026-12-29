"""What a watcher found, said to Alertmanager on every run (`verdict`), and the names of what it could not
say (`UNARMED`)."""
from logic import alert

UNARMED: list = []   # keys whose verdict could not be armed this run — see verdict


def verdict(key: str, said: str, detail: str = "") -> None:
    """Report a SUBJECT's condition to Alertmanager on every run.

    THE FAILURE THIS EXISTS FOR, which is not the one the EXIT trap catches. A scheduler's trap
    alerts when the PROGRAM dies. This alerts when the program is perfectly healthy and the
    THING IT WATCHES is not — a UPS on battery, a cookie that stopped re-minting, a
    thermostat that stopped answering. Those are two different failures and the trap covers
    only the first.

    SENT EVERY RUN, SAID ON CHANGE. The subject is sent each run — BAD held, OK ended — and
    Alertmanager says a BAD once and its resolution once. Its `reason` label is a short hash of
    the verdict file's line; when the line changes the run first sends the standing key ended,
    in this run's words, which is the resolution the alert channel says.

    THE VERDICT FILE IS THE STANDING KEY'S ONE READER, AND IT ADVANCES ONLY ON A LANDED POST. If
    the door is unreachable the file is NOT advanced, so the next run sends the standing key
    ended again — the failure mode of alerting must not be silence about the thing it watched.
    """
    import hashlib
    import os
    import pathlib

    d = os.environ.get("RAKHWALA_VERDICT_DIR")
    if not d or not os.path.isdir(d):
        # AN UNARMED ALERTING LAYER IS A RUN-TIME FAILURE, not a parenthesis. If the watcher
        # exits 0 with one variable unset, ups/shades/doors/drift all report green while nothing
        # they find can reach anybody: an unwatched estate reporting healthy. The verdict itself
        # is still printed (the reading is the deliverable), and then the run REDDENS:
        # UNARMED flips the process exit in main(), so the dispatcher's own FAILED path
        # says so.
        why = "RAKHWALA_VERDICT_DIR unset" if not d else f"verdict dir {d} missing"
        print(f"        [{key}] {said} {detail}  (FAIL: {why} — this watcher cannot "
              f"alert, and a watcher that cannot alert is itself a failure)")
        UNARMED.append(key)
        return
    path = os.path.join(d, key + ".verdict")
    prev = ""
    if os.path.exists(path):
        prev = pathlib.Path(path).read_text().strip()
    now = said if said == "OK" else f"BAD: {detail}"

    def hashed(line: str) -> str:
        return hashlib.sha256(line.encode()).hexdigest()[:12]

    ok, why, _ended = alert.send_subject(key, said, hashed(now), f"{key} {now}",
                                         standing=hashed(prev) if prev else None)
    if not ok:
        print(f"        [{key}] ALERT-DELIVERY-FAILED: {why} — verdict file NOT advanced, "
              f"the next run sends it again")
        return
    if now == prev:
        print(f"        [{key}] {said} (unchanged — sent, not said again)")
        return
    tmp = path + ".tmp"
    with open(tmp, "w") as fh:
        fh.write(now + "\n")
    os.replace(tmp, path)
    print(f"        [{key}] {now} — alerted")
