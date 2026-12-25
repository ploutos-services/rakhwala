"""The store holds: warmed by their own threads, four numbers each, one flight at a time.

  * with the store stubbed down at start, the hold's thread makes one attempt per period and
    health lists the hold `warming` with `attempt N` until the stub answers, then it holds
  * with the stub failing once after a hold, the loop's next attempt lands, and no caller started
    a read
  * `wait_until_held` waits its budget once and is refused by name past it
  * a hold whose reader never returns is failed at its own deadline; a flight abandoned there that
    lands later changes no held row and is counted
  * every hold's numbers — ttl, budget, floor, period, requests per period and a day — and its
    reds: a budget over the ttl, a period at or under the floor, requests over the ceiling
  * a hold seeded at `inf` starts no thread
  * the estate hold's table list is the `rakhwala` client's tables less the register hold's six
    and the lease table, `ha_sweep_identity` in it; `register --check` seeds the same list
  * `api --check` makes no lease read: it reads the lease note off the health body

    python3 tests-holds.py
"""
import json
import pathlib
import sys
import time

REPO = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(REPO / "api"))

import estate_publish  # noqa: E402
import estate_store    # noqa: E402
import register_store  # noqa: E402
import store_cache     # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print(f"{'ok  ' if ok else 'FAIL'}  {label}" + (f"\n          {detail}" if detail and not ok
                                                    else ""))
    if not ok:
        FAILED.append(label)


class _Log:
    def warning(self, *a):
        pass


class Stub:
    def __init__(self):
        self.down = True
        self.calls = 0
        self.hang = False

    def __call__(self, budget, on_table):
        self.calls += 1
        if self.hang:
            time.sleep(budget + 0.6)
            return ["late"]
        if self.down:
            raise RuntimeError("the store did not answer")
        return ["row"]


def hold(stub, ttl=0.6, budget=0.2, timeout=0.1, name="suite-hold"):
    return store_cache.Held(name=name, read=stub, unavailable=lambda w: RuntimeError(w),
                            log=_Log(), ttl=ttl, budget=budget, floor=0.01, ceiling=10 ** 9,
                            request_timeout=timeout)


store_cache.SERVING["on"] = True

# ── a store down at start: one attempt per period, warming with attempt N, then held ─────────
stub = Stub()
h = hold(stub)                                   # period 0.3s
h.start()
time.sleep(1.05)
st = h.state()
check("with the store down, the hold's thread makes one attempt per period",
      3 <= stub.calls <= 5, f"{stub.calls} attempt(s) in ~1s at a 0.3s period")
check("  ...and states `attempt N`, nothing held", (st["held"], st["attempt"] >= 3), (False, True))
check("  ...its warming object carries the attempt and the error",
      h.warming_object()["attempt"] == st["attempt"]
      and "did not answer" in (h.warming_object()["last_error"] or ""), str(h.warming_object()))
try:
    h.get()
    refused = None
except RuntimeError as e:
    refused = str(e)
check("a caller with nothing held is refused at once, `nothing held, attempt N`",
      bool(refused) and "nothing held, attempt" in refused, str(refused))
stub.down = False
time.sleep(0.5)
check("when the stub answers, the hold holds", h.get() == ["row"], str(h.state()))

# ── a failure after a hold: the next attempt lands, and no caller started a read ──────────────
stub.down = True
time.sleep(0.4)
calls_before = stub.calls
for _ in range(20):
    h.get()
check("callers served from hand start no read of their own", stub.calls - calls_before <= 1,
      f"{stub.calls - calls_before} read(s) during 20 calls")
check("  ...and the held rows survive a failed attempt", h.get() == ["row"]
      and h.last_error is not None, str(h.state()))
stub.down = False
time.sleep(0.5)
check("the loop's next attempt lands", h.last_error is None and h.get() == ["row"],
      str(h.state()))
h.stop()

# ── wait_until_held: one flight, refused by name past its budget ───────────────────────────────
store_cache.SERVING["on"] = False
stub2 = Stub()
h2 = hold(stub2, name="suite-oneshot")
try:
    h2.wait_until_held(0.2)
    got = None
except RuntimeError as e:
    got = str(e)
check("wait_until_held against a store that does not answer is refused by name",
      bool(got) and "was not held within" in got and stub2.calls == 1, f"{got} / {stub2.calls}")

# ── a hold whose reader never returns is failed at its own deadline; the late landing ────────
stub3 = Stub()
stub3.hang = True
h3 = hold(stub3, name="suite-hang")
t0 = time.monotonic()
ok, err = h3._fly()
took = time.monotonic() - t0
check("a reader that never returns is failed at the hold's own deadline",
      (ok, took < 0.5, "budget" in str(err)) == (False, True, True), f"{took:.2f}s {err}")
time.sleep(0.8)
check("  ...and its late landing changes no held row, and is counted",
      (h3.rows, h3.abandoned_landings) == (None, 1), str(h3.state()))

# ── a hold seeded at inf starts no thread ─────────────────────────────────────────────────────
h4 = hold(Stub(), name="suite-seeded")
h4.hold(["seeded"], at=float("inf"))
check("a hold seeded at inf starts no thread", h4.start() is False and not h4.started)

# ── the four numbers, and their reds ──────────────────────────────────────────────────────────
for real in (register_store._held, estate_store._held, estate_store._leases_held):
    n = real.numbers()
    check(f"{real.name}: period = ttl − budget − request timeout, and green",
          n["period"] == real.ttl - real.budget - real.request_timeout and not real.problems(),
          f"{n} {real.problems()}")
bad = hold(Stub(), ttl=1.0, budget=2.0, name="suite-red")
check("a budget over its ttl is red by name", any("budget" in p and "suite-red" in p
                                                   for p in bad.problems()), str(bad.problems()))
floor = store_cache.Held(name="suite-floor", read=Stub(), unavailable=RuntimeError, log=_Log(),
                         ttl=1.0, budget=0.5, floor=0.6, ceiling=10, request_timeout=0.1)
check("a period at or under its floor is red by name",
      any("floor" in p for p in floor.problems()), str(floor.problems()))
check("requests a day over the ceiling are red by name",
      any("requests a day" in p for p in floor.problems()), str(floor.problems()))

# ── the estate hold's table list ──────────────────────────────────────────────────────────────
# The estate's eight, the scanned MACs and the identities: what the jobs alone use — the solar days,
# the bills, the ledgers, the history — is not the api's to get.
expected = {"haEstateThing", "haEstateNetwork", "haEstateEndpoint", "haEstateArtefact",
            "haEstateService", "haEstateCredential", "haEstateEntry", "haItemType", "haSweepMac",
            "haSweepIdentity"}
got = set(estate_store.hold_tables().values())
check("the estate hold reads the estate's eight tables, the scanned MACs and the identities",
      got == expected, f"extra {sorted(got - expected)} missing {sorted(expected - got)}")
check("  ...`ha_sweep_identity` among them", "haSweepIdentity" in got)
check("  ...and not the lease table, which is the lease hold's alone",
      "haSweepLease" not in got)
check("the estate hold's requests per attempt are its table count and one for what a person said",
      estate_store._held.requests_per_attempt == len(got) + 1)
check("the register hold's are too",
      register_store._held.requests_per_attempt == len(register_store.HOLD_TABLES) + 1)
rk_src = (REPO / "rakhwala.py").read_text()
reg_check = rk_src[rk_src.index("def cmd_register("):]
check("`register --check` seeds the estate hold from the same list",
      "estate_store.hold_tables()" in reg_check, "register --check does not read hold_tables()")

# ── api --check makes no lease read ────────────────────────────────────────────────────────────
api_check = rk_src[rk_src.index("def cmd_api("):rk_src.index("def cmd_shades(")]
check("`api --check` makes no lease read of its own", "lease_addresses(" not in api_check)
check("  ...it reads the lease note off the health body", "THE LEASE NOTE IS THE HEALTH BODY'S"
      in api_check)

store_cache.SERVING["on"] = False
print("\nstatus:", "ok" if not FAILED else "FAILED")
sys.exit(1 if FAILED else 0)
