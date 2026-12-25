#!/usr/bin/env python3
"""A slow store must not take the doors down with it.

Every one of /v1/register, /health and /actuator/info needs the curated rows, so the read that
fetches them must be:

    bounded as a whole     read_rows() reads many tables at `timeout` seconds EACH, so a per-table
                           timeout alone is a door that can be held for the better part of an hour
                           and still be "working"
    shared                 one flight at a time: N concurrent misses opening N reads of the same
                           store would make a slow store slower
    not all-or-nothing     a read that fails leaves the rows already held being served

Each of the three is graded below, and each grades the NEGATIVE too: a budget that never
fires, a flight that serialises nothing and a hold that is served when there is nothing held
would all pass a test that only checks the happy path.

Nothing here touches the network: the store reader is replaced by a function that sleeps,
fails, or counts.

    python3 tests-store-serve.py
"""

import sys
import threading
import time

sys.path.insert(0, "api")

import register_publish  # noqa: E402
import register_store  # noqa: E402

FAILURES = []


def check(label, got, want):
    if got == want:
        print(f"  ok    {label}")
    else:
        print(f"  FAIL  {label}\n          got  {got!r}\n          want {want!r}")
        FAILURES.append(label)


def reset():
    register_store._held.clear()


def with_reader(fn):
    """Swap the paging read for `fn` — the only thing these cases need to control."""
    real = register_publish.read_rows
    register_publish.read_rows = fn
    try:
        return fn
    finally:
        pass


def restore(real):
    register_publish.read_rows = real


REAL = register_publish.read_rows


print("the serving read is BOUNDED as a whole, not per page")
reset()
seen = {}


def slow_reader(timeout=60, page=500, tables=None, budget=None, on_table=None,
                copy_ok=False, ages=None):
    seen.update(timeout=timeout, budget=budget)
    return {"devices": [{"key": "mac:1"}]}


register_publish.read_rows = slow_reader
register_store._rows(fresh=True)
check("a serving read passes its per-page timeout", seen["timeout"],
      register_store.SERVE_TIMEOUT_SECONDS)
check("a read's budget is the hold's own deadline", seen["budget"],
      register_store.BUDGET_SECONDS)
# THE BUDGET IS NOT A GUESS: one under the store's slowest honest read would refuse a read that is
# merely slow.
check("and it is longer than the slowest read measured on a server (35.1s)",
      register_store.BUDGET_SECONDS > 35.1, True)

print("read_rows STOPS at its budget and names where it stopped")
register_publish.read_rows = REAL


def crawling(asked, **k):
    """The store's one-table get, each taking 0.2s."""
    time.sleep(0.2)
    return [], None, 0


real_whole = register_publish.keep.whole
register_publish.keep.whole = crawling
try:
    got = None
    try:
        register_publish.read_rows(timeout=1, budget=0.5,
                                   tables={f"t{i}": t for i, t in enumerate(register_publish.keep.tables())})
    except register_publish.PublishError as e:
        got = str(e)
    check("a read past its budget refuses, naming the budget and the table",
          bool(got) and "did not finish within" in got and "stopped before" in got, True)
    # THE NEGATIVE: the same read with no budget must finish. A refusal that fires whatever
    # the budget says would fail every publish and --check in the estate.
    out = register_publish.read_rows(timeout=1, tables={"t0": "ha_reach"})
    check("and with no budget it completes", out, {"t0": []})
finally:
    register_publish.keep.whole = real_whole

print("concurrent fresh reads join ONE flight of the store")
reset()
calls = []


def counting_reader(timeout=60, page=500, tables=None, budget=None, on_table=None,
                    copy_ok=False, ages=None):
    calls.append(time.time())
    time.sleep(0.4)
    return {"devices": [{"key": "mac:1"}]}


register_publish.read_rows = counting_reader
threads = [threading.Thread(target=register_store._rows, kwargs={"fresh": True})
           for _ in range(4)]
for t in threads:
    t.start()
for t in threads:
    t.join()
check("four fresh readers, one paging read", len(calls), 1)

print("aged rows answer at once, and no caller starts a read")
register_store._held.at = time.time() - register_store.TTL_SECONDS - 1
behind = []


def slow_refresh(timeout=60, page=500, tables=None, budget=None, on_table=None,
                    copy_ok=False, ages=None):
    behind.append(budget)
    time.sleep(0.5)
    return {"devices": [{"key": "mac:2"}]}


register_publish.read_rows = slow_refresh
started = time.time()
answered = register_store._rows()
check("the caller is answered immediately with the held rows",
      (answered["devices"], time.time() - started < 0.2), ([{"key": "mac:1"}], True))
time.sleep(0.6)
check("and no caller-armed refresh ran: the hold's own thread is the only reader", behind, [])

print("a FRESH read against a store that stops answering is refused, never the held rows")


def refusing_reader(timeout=60, page=500, tables=None, budget=None, on_table=None,
                    copy_ok=False, ages=None):
    raise register_publish.PublishError("the read door did not finish within 25s")


register_publish.read_rows = refusing_reader
raised = None
try:
    register_store._rows(fresh=True)
except register_store.StoreUnavailable as e:
    raised = str(e)
check("a failed fresh read is refused by name", bool(raised) and "fresh read" in raised, True)
check("and the held rows are still what a held read serves", register_store._rows()["devices"],
      [{"key": "mac:1"}])

print("...and with NOTHING held it still refuses — nothing is invented")
reset()
raised = None
try:
    register_store._rows(fresh=True)
except register_store.StoreUnavailable as e:
    raised = str(e)
check("a first read with nothing held raises, named",
      bool(raised) and "did not answer" in raised, True)
check("and the refusal names the hold's own sentence", "register store" in (raised or ""), True)

register_publish.read_rows = REAL
reset()

if FAILURES:
    print(f"\n{len(FAILURES)} FAILED: " + ", ".join(FAILURES))
    sys.exit(1)
print("\nall checks passed")
