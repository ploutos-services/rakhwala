"""Every command that was sent stamps the ledger; one that was refused before does not.

Every act is the owner's, at its door, and its row is a command-ledger row in the store, queued on
the owner's writer with the `ledger_ref` and `at` the door minted.

What each kind of answer leaves is tests-unanswered-acts.py's. This grades the REAL act module: _act_core is
replaced with a canned result so no register, gateway or device is involved, and the wrapper under
test is the shipped one.

    python3 tests-command-ledger.py
"""
import importlib.util
import os
import sys

REPO = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(REPO, "api"))

fail = 0


def check(label, ok, detail=""):
    global fail
    print(f"{'ok  ' if ok else 'FAIL'}  {label}" + (f"\n          {detail}" if detail and not ok
                                                    else ""))
    if not ok:
        fail = 1


spec = importlib.util.spec_from_file_location("act", os.path.join(REPO, "api", "act.py"))
act = importlib.util.module_from_spec(spec)
spec.loader.exec_module(act)
import refusals


def canned(accepted, verified):
    return {"device": "Canned Lamp", "verb": "on", "accepted": accepted,
            "verified": verified, "verify_error": None, "ledger_ref": None, "state": None,
            "route": {"kind": "direct", "address": "10.0.0.9"}}


def run(accepted, verified, raises=None):
    """Call the real act() with _act_core canned; return the rows it queued."""
    queued = []
    saved = act.ledger.WRITER
    act.ledger.WRITER = act.ledger.Writer(put=lambda row: None)
    act.ledger.WRITER._start = lambda: None
    act.ledger.WRITER.enqueue = queued.append
    old = act._act_core
    try:
        if raises:
            def _core(*a, **k):
                raise raises
            act._act_core = _core
            try:
                act.act("Canned Lamp", "on")
            except type(raises):
                pass
        else:
            def _sent(*_a, command, **_k):
                result = canned(accepted, verified)
                command.leaves("ledger", result["device"], result["verb"], {}, result["route"])
                command.answered(result)
                return result
            act._act_core = _sent
            act.act("Canned Lamp", "on", by="drill")
    finally:
        act._act_core = old
        act.ledger.WRITER = saved
    return queued


rows = run(accepted=True, verified=True)
check("an accepted, verified command queues ONE command-ledger row", len(rows) == 1, str(rows))
if rows:
    r = rows[0]
    check("  ...carrying device, verb, by and the act's own `at`",
          r.get("device") == "Canned Lamp" and r.get("verb") == "on" and r.get("by") == "drill"
          and r.get("at"), str(r))
    check("  ...and the `ledger_ref` the door minted, and every column of the row",
          bool(r.get("ledger_ref")) and set(r) == set(act.ledger.COLUMNS), str(r))
rows = run(accepted=True, verified=None)
check("a one-way accept (verified null) is a row whose outcome says unverified",
      len(rows) == 1 and rows[0]["outcome"].get("verified") is None, str(rows))
rows = run(accepted=False, verified=None)
check("a command the device did not take is a row that says so",
      len(rows) == 1 and rows[0]["outcome"]["accepted"] is False, str(rows))
check("a command refused before it is sent writes NOTHING",
      run(None, None, raises=refusals.Refused("no-such-device", "drill")) == [])

# ONE SENDER AT A TIME: the writer's thread is sending the head row, slowly, when an exit's
# flush() drains the same queue. The row is sent once, and flush() returns only after it landed.
import threading

sent, in_put, release = [], threading.Event(), threading.Event()


def slow_put(row):
    sent.append(row["n"])
    in_put.set()
    release.wait(5)


w = act.ledger.Writer(put=slow_put)
w._start = lambda: None            # the case drives both senders itself
w.enqueue({"n": 1})
thread = threading.Thread(target=w.flush_once)
thread.start()
in_put.wait(5)
done = []
exit_flush = threading.Thread(target=lambda: done.append(w.flush(budget=5, pause=0.05)))
exit_flush.start()
exit_flush.join(0.3)
check("an exit's flush waits while the thread is sending the head row", done == [], str(done))
release.set()
thread.join(5)
exit_flush.join(5)
check("  ...and the row is sent once, not by both senders", sent == [1], str(sent))
check("  ...and flush returns with nothing left once it landed", done == [[]], str(done))
print("\nstatus:", "ok" if not fail else "FAILED")
sys.exit(fail)
