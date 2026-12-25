#!/usr/bin/env python3
"""The resolver must not hold the door, and a name that does not answer is skipped.

/v1/devices and /health build this page, and the page's join is DNS. `socket.gethostbyname` takes
no timeout at all, so resolving each distinct route address inline, with no cache and no bound,
would hold every caller for as long as the resolver stalls.

Graded here, with the negative each time:

    bounded     a name that never answers costs the BUDGET, not its own patience
    cached      the second build asks the resolver nothing
    skipped     a name that fails and a name that times out both come back absent — which is
                what the page already did with an unresolvable name, and is why `serves` is 0
                rather than wrong
    remembered  a failure is cached (it answered: no such name), a TIMEOUT is not (it did not
                answer, and ten minutes of a wrong page is worse than one slow build)

No network: `socket.gethostbyname` is replaced.

    python3 tests-catalog-resolve.py
"""

import sys
import threading
import time

sys.path.insert(0, "api")

import catalog  # noqa: E402

FAILURES = []


def check(label, got, want):
    if got == want:
        print(f"  ok    {label}")
    else:
        print(f"  FAIL  {label}\n          got  {got!r}\n          want {want!r}")
        FAILURES.append(label)


REAL = catalog.socket.gethostbyname
asked = []
release = threading.Event()


def fake(address):
    asked.append(address)
    if address == "stalls.example":
        release.wait(30)                      # the resolver that does not come back
        return "10.0.0.9"
    if address == "nosuch.example":
        raise OSError("name or service not known")
    return "10.0.0.1"


catalog.socket.gethostbyname = fake
catalog.RESOLVE_BUDGET_SECONDS = 0.5
catalog._RESOLVED.clear()

print("a stalled name costs the budget and nothing more")
started = time.time()
out = catalog._resolve(["good.example", "stalls.example", "nosuch.example"])
took = time.time() - started
check("the good name resolved", out.get("good.example"), "10.0.0.1")
check("the stalled name is absent", "stalls.example" in out, False)
check("the failing name is absent", "nosuch.example" in out, False)
check("and the call returned inside the budget, not the stall",
      took < 5, True)

print("the answers are remembered; the stall is not")
asked.clear()
out2 = catalog._resolve(["good.example", "nosuch.example"])
check("a resolved name is not asked twice", asked, [])
check("and it still answers from the cache", out2.get("good.example"), "10.0.0.1")
asked.clear()
catalog._resolve(["stalls.example"])
check("a name that timed out IS asked again", asked, ["stalls.example"])

print("a cold cache and a fresh name still reach the resolver")
catalog._RESOLVED.clear()
asked.clear()
catalog._resolve(["good.example"])
check("cleared cache, one question", asked, ["good.example"])

release.set()
catalog.socket.gethostbyname = REAL
catalog._RESOLVED.clear()

if FAILURES:
    print(f"\n{len(FAILURES)} FAILED: " + ", ".join(FAILURES))
    sys.exit(1)
print("\nall checks passed")
