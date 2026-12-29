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
import inspect
import io
import json
import pathlib
import sys
import tempfile
from contextlib import redirect_stderr

import sweep_feed

fail = 0


def check(label, ok, detail=""):
    global fail
    print(f"{'ok  ' if ok else 'FAIL'}  {label}" + (f"\n          {detail}" if detail and not ok else ""))
    if not ok:
        fail = 1


def world(tmp, oui_csv=None, feed=None):
    """The maker's table in a throwaway folder (None: it does not exist), and the rows the store holds."""
    path = pathlib.Path(tmp) / "oui.csv"
    if oui_csv is not None:
        path.write_text(oui_csv)
    return str(path), json.loads(feed) if feed is not None else None


OUI = "Registry,Assignment,Organization Name,Organization Address\nMA-L,00005E,Example Devices,x\n"
MAC = "00:00:5E:00:53:33"


def one_row(vendor):
    return json.dumps([{"mac": MAC, "name": "kitchen pi", "vendor": vendor,
                        "first_seen": "2030-01-01T00:00:00+00:00",
                        "last_seen": "2030-02-01T00:00:00+00:00"}])


def merged(m):
    path, feed_rows = m
    rows = sweep_feed.merge("COTTAGE", {MAC: "192.0.2.9"}, {MAC: "192.0.2.0/24"}, {MAC: "kitchen-pi.lan"},
                     "2030-02-23T00:00:00+00:00", sweep_feed.load_oui(path), feed_rows=feed_rows)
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
      "curated" not in inspect.signature(sweep_feed.merge).parameters
      and not hasattr(sweep_feed, "load_curated") and "device-names" not in inspect.getsource(sweep_feed))

# ── 5 · A PRESENT TABLE SAYS NOTHING — a degradation notice on a healthy run is noise ──────
with tempfile.TemporaryDirectory() as tmp:
    m = world(tmp, oui_csv=OUI)
    err = io.StringIO()
    with redirect_stderr(err):
        sweep_feed.load_oui(m[0])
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
