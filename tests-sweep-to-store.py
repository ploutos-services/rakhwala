"""The sweep publishes rows to the store, never files.

WHAT MUST SURVIVE is the MERGE. One home's box sees its own network alone, so every home contributes
to ONE mac feed, and the merge is additive per MAC: a MAC never loses an attribute it has. Each home
keeps its own row of a MAC and the one list is made when it is got, so no home can write over another.

SO THE CASES BELOW ARE ABOUT LOSS: a row the other home wrote must survive this home's publish, a
row's earlier attributes must survive, and two scans at one moment must both land whole.
"""
import importlib.util
import json
import os
import pathlib
import sys
import types

ROOT = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "api"))

FAILED = []


def check(what, got, want=True):
    ok = got == want
    print(("ok   " if ok else "FAIL ") + what + ("" if ok else f"   got {got!r}, want {want!r}"))
    if not ok:
        FAILED.append(what)


import estate_publish as ep          # noqa: E402
import register_publish as rp        # noqa: E402


# ── THE MERGE, WITH THE STORE AS ITS SOURCE ───────────────────────────────────────────
# merge() lives inside cmd_sweep, so it is exercised through the module the way the sweep
# builds it: a store row goes in, a merged row comes out, and nothing is lost.
def load():
    spec = importlib.util.spec_from_file_location("rk", str(ROOT / "rakhwala.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


rk = load()
check("the sweep publishes through the store, not through git",
      hasattr(rk, "cmd_sweep"), True)
src = (ROOT / "rakhwala.py").read_text()
check("the store is what the sweep calls",
      "publish_to_store(label," in src, True)
check("...and the git publish is GONE, not merely unreferenced",
      "    def publish(site," not in src and "def write_feed(" not in src
      and "def write_leases(" not in src and "--no-sync" not in src
      and "def git_pull(" not in src and "def git_preflight(" not in src, True)
check("...and merge() takes its rows from the caller, reading no file",
      "def merge(site, live, seen_on, hostnames, now, oui, feed_rows=None)"
      in src and "json.load(open(FEED))" not in src and "FEED = " not in src, True)
check("...and data/sweep/ holds no file at all",
      sorted(p.name for p in (ROOT / "data" / "sweep").glob("*")) if (ROOT / "data" / "sweep").exists()
      else [], [])

# ── DRIVEN: THE SWEEP'S OWN MERGE AND WRITER, OVER A STORE STUB ─────────────────
# Discovery needs the router's doors, so the sightings are handed in; everything after them is
# the code the sweep runs.
sys.path.insert(0, str(ROOT / "tests-fixtures"))
import khajana_stub   # noqa: E402

store = khajana_stub.Khajana().env()
_m = src[src.index("    def merge(site, live, seen_on"):src.index("    def publish_to_store(site")]
_ns = {}
exec(compile("\n".join(l[4:] for l in _m.splitlines()), "<merge>", "exec"), _ns)  # noqa: S102
merge, OUI = _ns["merge"], {"00005E": "Acme"}
M1, M2, M3 = "00:00:5E:00:53:01", "00:00:5E:00:53:02", "02:00:5E:00:53:03"
lease = lambda mac, addr, **k: {"mac": mac, "address": addr, "hostname": None, "comment": "",      # noqa: E731
                                "static": False, **k}


def sweep(site, macs, at, leases=None, names=None, said=None, oui=OUI):
    live = {m: f"192.0.2.{n}" for n, m in enumerate(macs, 1)}
    return rk.publish_sweep_to_store(
        site, live, lambda cur: merge(site, live, {m: "house" for m in live}, names or {}, at, oui, cur),
        leases=leases, echo=(said if said is not None else []).append)


feed = lambda: {r["mac"]: r for r in ep.read_rows(sets=["sweep_macs"])["sweep_macs"]}           # noqa: E731
leases_of = lambda s: sorted(r["address"] for r in ep.read_rows(sets=["sweep_leases"])["sweep_leases"]    # noqa: E731
                             if r["site"] == s)
said = []
sweep("COTTAGE", [M1, M2], "2026-12-01T04:00:00+00:00", [lease(M1, "192.0.2.1"), lease(M2, "192.0.2.2")],
      {M1: "phone.lan"}, said)
check("it says what it wrote, per set", [m.split(" ->")[0] for m in said],
      ["sweep_macs: COTTAGE written 2 retired 0", "sweep_leases: COTTAGE written 2 retired 0"])
sweep("CABIN", [M1, M3], "2026-12-02T04:00:00+00:00", [lease(M3, "198.51.100.3", static=True)], oui={})
f = feed()
check("both houses' MACs are in the one list", sorted(f), sorted([M1, M2, M3]))
check("a MAC seen in both is where it was seen last, with its first sighting, name and maker",
      (f[M1]["site"], f[M1]["first_seen"][:10], f[M1]["name"], f[M1]["vendor"]),
      ("CABIN", "2026-12-01", "phone.lan", "Acme"))
check("a MAC no list names is locally administered", f[M3]["vendor"], "locally-administered")
check("a house's leases leave the other's alone", (leases_of("COTTAGE"), leases_of("CABIN")),
      (["192.0.2.1", "192.0.2.2"], ["198.51.100.3"]))
sweep("COTTAGE", [M2], "2026-12-03T04:00:00+00:00", [lease(M2, "192.0.2.2")])
check("a lease gone from this house's router is gone, and the other house's stay",
      (leases_of("COTTAGE"), leases_of("CABIN")), (["192.0.2.2"], ["198.51.100.3"]))
check("a MAC this run did not see is kept as it was", feed()[M1], f[M1])
check("a scan with nothing on it removes no MAC", (sweep("COTTAGE", [], "2026-12-04T04:00:00+00:00",
      [lease(M2, "192.0.2.2")]), sorted(feed())), ([], sorted([M1, M2, M3])))

# A PERSON'S NAME, AND THE CURATED NOTE OF A MAC NEVER SEEN.
rp.patch_row(ep.TABLES["sweep_macs"], {"mac": M1}, {"name": "Blue phone", "note": "a guest"})
store.put(ep.TABLES["sweep_macs"], {"house": "COTTAGE", "mac": "00:00:5E:00:53:09", "source": "never seen on a sweep"})
sweep("CABIN", [M1], "2026-12-05T04:00:00+00:00", names={M1: "other.lan"})
f = feed()
check("a person's name and note stay, whatever the DNS says now",
      (f[M1]["name"], f[M1]["note"], f[M1]["hostname"]), ("Blue phone", "a guest", "other.lan"))
sweep("CABIN", ["00:00:5E:00:53:09"], "2026-12-06T04:00:00+00:00")
f = feed()["00:00:5E:00:53:09"]
check("the first sighting retires the 'never seen' note", (f["source"], f["first_seen"][:10]),
      (None, "2026-12-06"))

# THE OTHER HOUSE SCANS IN BETWEEN: this run got the list, and the other saved before it did.
store.before_save = lambda _b: sweep("CABIN", [M2], "2026-12-07T04:00:00+00:00", [lease(M2, "198.51.100.9")])
sweep("COTTAGE", [M2], "2026-12-07T04:00:01+00:00", [lease(M2, "192.0.2.7")])
check("two houses at one moment: neither loses a sighting or a lease",
      (feed()[M2]["site"], leases_of("COTTAGE"), leases_of("CABIN")), ("COTTAGE", ["192.0.2.7"], ["198.51.100.9"]))
before = (feed(), leases_of("COTTAGE"))
store.down = True
try:
    sweep("COTTAGE", [M1], "2026-12-08T04:00:00+00:00")
    check("a store that is away is an error", False)
except rp.PublishError:
    check("a store that is away is an error, never a scan of nothing", True)
store.down = False
check("...and changes nothing", (feed(), leases_of("COTTAGE")), before)

# ── `site` IS DISCOVERED by the sweep, so nothing fills it in through the patch door.
check("the site fill and its patch-door write are gone",
      "sweep_site_fills" not in src and 'patch_row(estate_publish.TABLES["sweep_macs"]' not in src,
      True)

# ── A TOTAL CANNOT ANSWER THE QUESTION THESE SETS ARE ASKED ───────────────────────────
#
# A whole-set write by one home can retire the other's rows, and a total does not show it: only a
# count PER SITE says both homes are in the set. So the check prints the split, and one site alone
# is called out.
_src = (ROOT / "rakhwala.py").read_text()
check("register --check reports the sweep sets split by site",
      "store:by-site" in _src, True)
check("...for both sweep sets", '("sweep_macs", "sweep_leases")' in _src, True)
check("...and one site alone is called out, naming the bug it would be",
      "ONE SITE ONLY" in _src and "whole-set write" in _src, True)
check("...as a warn rather than a FAIL, because the other site may genuinely have nothing",
      'mark = "ok  " if len(per) > 1 else "warn"' in _src, True)
check("...and the site is read through the door's own key normalisation",
      "register_publish._norm_key(k)" in _src.split("store:by-site")[0][-600:], True)


print()
if FAILED:
    print(f"{len(FAILED)} FAILED: {FAILED}")
    sys.exit(1)
print("all sweep-to-store checks pass")
