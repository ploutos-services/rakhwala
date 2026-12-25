#!/usr/bin/env python3
"""`solar-day`'s derivation.

With a counting stub at the read client — an in-memory store serving the filtered read door's
spelling (equality, `to.<column>`, `order`, `limit`) — and the CT's newest history row as the
fixture's clock:

  * a run reads that row once per CT, the previous day row once per CT and one end row per CT per
    day, one more on a transition night — never a page walk
  * the first derived day starts at the last stored day's `read_end_at`, and consecutive day rows
    share that instant
  * the day holding the newest history row is not derived
  * a CT with no day row starts at its oldest history row
  * a day whose start row is absent from history is still derived
  * a CT whose end read is empty, or whose end row is at or before the start, gets no row, and the
    next day's `read_start_at` is two days back
  * a second run writes nothing
  * on a transition night the day row carries the end row's `tz`
"""
import datetime
import pathlib
import sys
import urllib.parse

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent / "api"))
import solar_day  # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print(f"{'ok  ' if ok else 'FAIL'}  {label}" + (f"\n          {detail}" if detail and not ok
                                                    else ""))
    if not ok:
        FAILED.append(label)


def inst(v):
    return solar_day.instant(v)


class Table:
    """One table at the filtered read door: equality, `to.`/`from.` bounds, `order`, `limit`."""

    def __init__(self, rows, key=None):
        self.rows = list(rows)
        self.key = key
        self.reads = []
        self.writes = []

    def _cmp(self, col, v):
        return inst(v) if col in ("as_of", "read_end_at", "read_start_at") else str(v)

    def get(self, query):
        q = urllib.parse.parse_qs(query)
        self.reads.append(q)
        rows = self.rows
        for k, vs in q.items():
            if k in ("order", "limit", "offset"):
                continue
            bound, _, col = k.partition(".")
            if col and bound == "to":
                rows = [r for r in rows if self._cmp(col, r[col]) <= self._cmp(col, vs[0])]
            elif col and bound == "from":
                rows = [r for r in rows if self._cmp(col, r[col]) >= self._cmp(col, vs[0])]
            else:
                rows = [r for r in rows if str(r.get(k)) in vs]
        if "order" in q:
            o = q["order"][0]
            col = o.lstrip("-")
            rows = sorted(rows, key=lambda r: self._cmp(col, r[col]), reverse=o.startswith("-"))
        if "limit" in q:
            rows = rows[:int(q["limit"][0])]
        return {"data": rows, "total": len(rows)}

    def put_day(self, day):
        for r in [day]:
            self.writes.append(r)
            self.rows = [x for x in self.rows if not (x["day"] == r["day"] and x["ct"] == r["ct"])]
            self.rows.append(dict(r))
        return "inserted"


KEY = "enphase:100000001:1"
CT = "100000001:1"


def hist(at, dlvd, tz="-0400"):
    return {"key": KEY, "as_of": at, "tz": tz, "values": {"W": 1.0, "V": 120.0, "pf": 1.0,
                                                          "whDlvd": dlvd, "whRcvd": 0.0}}


def stores(history, days):
    return solar_day.Stores(history=Table(history), days=Table(days),
                            register=Table([{"key": KEY, "type": "solar-ct"}]))


def no_page_walk(t):
    return all(q.get("limit") == ["1"] for q in t.reads)


# ── the ordinary run ─────────────────────────────────────────────────────────────────────────
print("an ordinary run")
H = [hist("2026-10-01T23:58:00-04:00", 1000.0),          # day 1's last row
     hist("2026-10-02T12:00:00-04:00", 1500.0),
     hist("2026-10-02T23:59:00-04:00", 1800.0),          # day 2's end row
     # day 3 has no row at all
     hist("2026-10-04T10:00:00-04:00", 2600.0),
     hist("2026-10-04T23:59:30-04:00", 2900.0),          # day 4's end row
     hist("2026-10-05T09:00:00-04:00", 3000.0)]          # the newest: now is 2026-10-05
PREV = {"day": "2026-10-01", "ct": CT, "read_end_at": "2026-10-01T23:58:00-04:00", "tz": "-0400",
        "delivered_counter_end": "1000.000000", "received_counter_end": "0.000000"}
s = stores(H, [PREV])
written, said = solar_day.derive_ct(s, KEY)
days = [r["day"] for r in written]
check("the day holding the newest history row is not derived, and day 3 gets no row",
      days == ["2026-10-02", "2026-10-04"], str(days))
check("the run reads the newest history row and the previous day row once each",
      sum(1 for q in s.history.reads if q.get("order") == ["-as_of"] and "to.as_of" not in q) == 1
      and len(s.days.reads) == 1, f"{s.history.reads} {s.days.reads}")
check("and one end row per day derived or tried — three days, three end reads",
      sum(1 for q in s.history.reads if "to.as_of" in q) == 3, str(s.history.reads))
check("never a page walk: every read asks for one row", no_page_walk(s.history)
      and no_page_walk(s.days))
d2, d4 = written
check("the first derived day starts at the last stored day's read_end_at",
      inst(d2["read_start_at"]) == inst(PREV["read_end_at"]), d2["read_start_at"])
check("its counters start at the stored day's counter ends",
      d2["delivered_counter_start"] == 1000.0 and d2["delivered_wh"] == 800.0, str(d2))
check("a CT whose end read is at or before the start gets no row; the next day's read_start_at "
      "is two days back", inst(d4["read_start_at"]) == inst(d2["read_end_at"])
      and d4["day"] == "2026-10-04" and d4["delivered_wh"] == 1100.0, str(d4))
check("every row carries the derivation's source and the end row's tz",
      all(r["source"] == "rakhwala solar-day" and r["tz"] == "-0400" for r in written))

print("\na second run")
before = len(s.days.writes)
s.history.reads.clear()
s.days.reads.clear()
again, _ = solar_day.derive_ct(s, KEY)
check("a second run writes nothing", again == [] and len(s.days.writes) == before, str(again))

# ── a day whose start row is absent from history ─────────────────────────────────────────────
print("\na start row history no longer holds")
H2 = [r for r in H if r["as_of"] != "2026-10-01T23:58:00-04:00"]      # pruned
s = stores(H2, [PREV])
written, _ = solar_day.derive_ct(s, KEY)
check("a day whose start row is absent from history is still derived",
      [r["day"] for r in written][:1] == ["2026-10-02"]
      and inst(written[0]["read_start_at"]) == inst(PREV["read_end_at"]), str(written[:1]))

# ── a CT with no day row ─────────────────────────────────────────────────────────────────────
print("\na CT with no day row")
s = stores(H, [])
written, _ = solar_day.derive_ct(s, KEY)
first = written[0] if written else {}
check("a CT with no day row starts at its oldest history row: its as_of the first span's "
      "read_start_at, its counters the start counters",
      first.get("day") == "2026-10-02" and inst(first["read_start_at"])
      == inst("2026-10-01T23:58:00-04:00") and first["delivered_counter_start"] == 1000.0,
      str(first))
check("the oldest row's own day, whose end row is its start, gets no row",
      "2026-10-01" not in [r["day"] for r in written], str([r["day"] for r in written]))

# ── a transition night ───────────────────────────────────────────────────────────────────────
print("\na transition night")
T = [hist("2026-11-01T00:30:00-04:00", 5000.0, "-0400"),
     hist("2026-11-01T12:00:00-05:00", 5200.0, "-0500"),   # after 02:00 the gateway says -0500
     hist("2026-11-01T23:50:00-05:00", 5400.0, "-0500"),   # the end row, under the new offset
     hist("2026-11-02T08:00:00-05:00", 5600.0, "-0500")]
TPREV = {"day": "2026-10-31", "ct": CT, "read_end_at": "2026-11-01T00:30:00-04:00", "tz": "-0400",
         "delivered_counter_end": 5000.0, "received_counter_end": 0.0}
s = stores(T, [TPREV])
written, _ = solar_day.derive_ct(s, KEY)
ends = [q for q in s.history.reads if "to.as_of" in q]
check("on a transition night the day row carries the end row's tz",
      len(written) == 1 and written[0]["tz"] == "-0500", str(written))
check("and the end row is read once more, under the end row's tz", len(ends) == 2
      and ends[0]["to.as_of"] != ends[1]["to.as_of"], str(ends))
check("the second bound is midnight under the new offset",
      ends and inst(ends[-1]["to.as_of"][0]) == datetime.datetime(
          2026, 11, 2, tzinfo=datetime.timezone(datetime.timedelta(hours=-5))), str(ends))

# ── the CT list ──────────────────────────────────────────────────────────────────────────────
print("\nthe CTs")
s = solar_day.Stores(history=Table([]), days=Table([]), register=Table([]))
try:
    solar_day.cts(s)
    check("a register with no solar-ct row is refused by name", False)
except solar_day.NoCT as e:
    check("a register with no solar-ct row is refused by name", "solar-ct" in str(e))
s = stores([], [])
check("the CTs are the register's solar-ct rows", solar_day.cts(s) == [KEY])
written, said = solar_day.derive_ct(s, KEY)
check("a CT with no history row derives nothing, and says so",
      written == [] and "no history row" in said, said)

print()
if FAILED:
    print(f"FAILED: {len(FAILED)}")
    sys.exit(1)
print("all checks passed")
