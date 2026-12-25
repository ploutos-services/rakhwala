#!/usr/bin/env python3
"""The sweep's name/vendor tables are optional — and their absence must not lie.

`rakhwala.py sweep --check` has a row for `path:ieee-oui-db`, and a scheduled run does not call
`--check`. It calls `load_oui()`, which returns `{}` on a missing file, so the run itself has to say
that the table was absent.

THE ONE THAT WOULD DESTROY DATA. If `merge()` recomputed

    row["vendor"] = oui.get(prefix) or "locally-administered"

for EVERY live MAC on EVERY run, then on a server with no /usr/share/ieee-data/oui.csv the table is
empty, every lookup misses, and a correct manufacturer written by a sweep from a box that HAD the
table is overwritten with a false one — silently, into an append-only feed whose whole rule is that
a MAC never loses an attribute.

Nothing here touches a network, a router or a secret store. It builds a feed in a temp directory and
runs the real merge over it.

    python3 tests-sweep-degrade.py
"""
import io
import json
import os
import pathlib
import sys
import tempfile
import types
from contextlib import redirect_stderr

REPO = pathlib.Path(__file__).resolve().parent
src = (REPO / "rakhwala.py").read_text()

# cmd_sweep builds its world in a nested scope, so the block is lifted out and given the
# names it closes over. The bounds are asserted rather than assumed: a rename upstream must
# break this file loudly instead of silently grading an older copy of the code.
def lift(first, last):
    """Lift one contiguous run of cmd_sweep's nested defs out to module level.

    The bounds are asserted rather than assumed: a rename upstream must break this file
    loudly instead of silently grading an older copy of the code.
    """
    start = src.index(first)
    end = src.index(last)
    assert start < end, f"{first!r} no longer precedes {last!r} in rakhwala.py"
    return "\n".join(l[4:] if l.startswith("    ") else l for l in src[start:end].splitlines())


# Two runs, because everything between them closes over fcntl, sockets and a thread pool
# that this file has no business exercising.
LOADERS = lift("    def _absent(canonical", "    def rdns(ip):")
MERGE = lift("    def merge(site,", "    def publish_to_store(")
assert "def load_oui(" in LOADERS and 'row["vendor"]' in MERGE, "cmd_sweep's shape moved"
block = LOADERS + "\n" + MERGE

fail = 0


def check(label, ok, detail=""):
    global fail
    print(f"{'ok  ' if ok else 'FAIL'}  {label}" + (f"\n          {detail}" if detail and not ok else ""))
    if not ok:
        fail = 1


def world(tmp, oui_csv=None, feed=None):
    """A sweep scope wired to a throwaway directory. Any path left None does not exist."""
    d = pathlib.Path(tmp)
    paths = {}
    for name, content, fn in (("OUI_CSV", oui_csv, "oui.csv"),):
        p = d / fn
        if content is not None:
            p.write_text(content)
        paths[name] = str(p)
    mod = types.ModuleType("sweep")
    mod.__dict__.update({"os": os, "json": json, "csv": __import__("csv"), "sys": sys, **paths})
    exec(compile(block, "<sweep>", "exec"), mod.__dict__)
    # The feed merge() folds into is the STORE's rows, handed in by the publisher; the fixture
    # hands them in the same way.
    mod.feed_rows = json.loads(feed) if feed is not None else None
    return mod


OUI = "Registry,Assignment,Organization Name,Organization Address\nMA-L,00005E,Example Devices,x\n"
MAC = "00:00:5E:00:53:33"


def one_row(vendor):
    return json.dumps([{"mac": MAC, "name": "kitchen pi", "vendor": vendor,
                        "first_seen": "2030-01-01T00:00:00+00:00",
                        "last_seen": "2030-02-01T00:00:00+00:00"}])


def merged(mod):
    rows = mod.merge("COTTAGE", {MAC: "192.0.2.9"}, {MAC: "192.0.2.0/24"}, {MAC: "kitchen-pi.lan"},
                     "2030-02-23T00:00:00+00:00", mod.load_oui(), feed_rows=mod.feed_rows)
    return {r["mac"]: r for r in rows}[MAC]


# ── 1 · THE DEFECT: a missing OUI table must not rewrite a vendor the feed already holds ───
with tempfile.TemporaryDirectory() as tmp:
    m = world(tmp, oui_csv=None, feed=one_row("Example Devices"))
    err = io.StringIO()
    with redirect_stderr(err):
        row = merged(m)
    check("a known vendor SURVIVES a run on a box with no oui.csv",
          row["vendor"] == "Example Devices", f'got {row["vendor"]!r}')
    check("  ...and the run SAYS the table was absent, on stderr",
          "path:ieee-oui-db" in err.getvalue() and "DEGRADED" in err.getvalue(),
          repr(err.getvalue()))

# ── 2 · AND THE TABLE STILL WINS WHEN IT IS THERE — an OUI reassignment must reach the feed
with tempfile.TemporaryDirectory() as tmp:
    m = world(tmp, oui_csv=OUI, feed=one_row("Some Older Name"))
    row = merged(m)
    check("a present oui.csv OVERWRITES a stale vendor",
          row["vendor"] == "Example Devices", f'got {row["vendor"]!r}')

# ── 3 · A MAC NOBODY CAN RESOLVE STILL GETS THE FALLBACK — the fix must not create blanks ──
with tempfile.TemporaryDirectory() as tmp:
    m = world(tmp, oui_csv="Registry,Assignment,Organization Name\nMA-L,AABBCC,Nobody,\n", feed=None)
    row = merged(m)
    check("a first sighting with no OUI match falls back, as before",
          row["vendor"] == "locally-administered", f'got {row["vendor"]!r}')

# ── 4 · THE SWEEP READS NO NAMES FILE ──────────────────────────────────────────────────────
check("merge() takes no curated input and the loaders read no names file",
      "curated" not in MERGE.split(":", 1)[0] and "load_curated" not in LOADERS
      and "device-names" not in LOADERS + MERGE, True)

# ── 5 · A PRESENT TABLE SAYS NOTHING — a degradation notice on a healthy run is noise ──────
with tempfile.TemporaryDirectory() as tmp:
    m = world(tmp, oui_csv=OUI)
    err = io.StringIO()
    with redirect_stderr(err):
        m.load_oui()
    check("a run with the OUI table present prints nothing", err.getvalue() == "",
          repr(err.getvalue()))

# ── 6 · THE HELD NAME BEATS A NEW REVERSE DNS, and the reverse DNS lands in `hostname` ─────
with tempfile.TemporaryDirectory() as tmp:
    m = world(tmp, oui_csv=OUI, feed=one_row("Example Devices"))
    row = merged(m)
    check("the name the row holds is never overwritten by a sweep",
          row["name"] == "kitchen pi", f'got {row["name"]!r}')
    check("  ...and the reverse DNS name this run saw is the row's hostname",
          row.get("hostname") == "kitchen-pi.lan", f'got {row.get("hostname")!r}')
with tempfile.TemporaryDirectory() as tmp:
    m = world(tmp, oui_csv=OUI, feed=None)
    row = merged(m)
    check("a first sighting with no held name is named by its reverse DNS",
          row["name"] == "kitchen-pi.lan", f'got {row["name"]!r}')

print("\nall checks passed" if not fail else "\nFAILURES above")
sys.exit(fail)
