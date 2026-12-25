"""A lease field the router did not encode as UTF-8 is KEPT and MARKED, never left looking like
a name somebody chose.

A DHCP client can put a byte in some other encoding into its hostname or its comment, and the
router stores and returns it verbatim, so the lease table comes back HTTP 200 and undecodable.

The table is decoded with errors="replace" and the row is KEPT. The MAC and the address are ASCII
and are the two fields every consumer joins on, so refusing the row would cost a whole site's sweep
for one device's cosmetic name.

`replace` substitutes U+FFFD and says nothing. A hostname that comes back "TV-��" reads as a name,
and no reader can tell it from a device genuinely called that; the feed is append-only, so a name
that lands wrong stays wrong. The row therefore carries `undecodable`, listing which fields were
damaged, in the same act that decodes them.

Nothing here touches a router, a network or a secret store: the wire is faked, and the bytes are
the shape of the failure — a Latin-1 0xe5 inside an otherwise clean JSON document.

    python3 tests-lease-undecodable.py
"""
import io
import json
import os
import pathlib
import sys
import types

REPO = pathlib.Path(__file__).resolve().parent
src = (REPO / "rakhwala.py").read_text()

start = src.index("    LEASES_KEYS = (")
end = src.index("    def site():")
assert start < end, "cmd_sweep's shape moved"
block = "\n".join(l[4:] if l.startswith("    ") else l for l in src[start:end].splitlines())
assert "def fetch_leases(" in block, "cmd_sweep's shape moved"

fail = 0


def check(label, ok, detail=""):
    global fail
    print(f"{'ok  ' if ok else 'FAIL'}  {label}" + (f"\n          {detail}" if detail else ""))
    if not ok:
        fail = 1


class FakeResp:
    """What urlopen gives back: a context manager whose read() returns BYTES."""

    def __init__(self, payload):
        self._payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return self._payload


def sweep_with(payload):
    """A fetch_leases whose wire returns exactly these bytes."""
    mod = types.ModuleType("sweep")
    fake_os = types.SimpleNamespace(
        environ={"MIKROTIK_COTTAGE_URL": "http://router.example/", "MIKROTIK_COTTAGE_USER": "u",
                 "MIKROTIK_COTTAGE_PASSWORD": "p"},
        path=os.path)
    mod.__dict__.update({"os": fake_os, "sys": sys, "json": json})
    exec(compile(block, "<sweep>", "exec"), mod.__dict__)
    real_urlopen = None

    class FakeUrllib:
        class request:
            Request = staticmethod(lambda url: types.SimpleNamespace(add_header=lambda *a: None))
            urlopen = staticmethod(lambda req, timeout=None: FakeResp(payload))

    mod.__dict__["urllib"] = FakeUrllib
    # fetch_leases imports urllib.request INSIDE the function, so the module-level name above is
    # not what it binds. Patch the real module for the duration instead — narrow and restored.
    import urllib.request as ur
    real_urlopen, ur.urlopen = ur.urlopen, lambda req, timeout=None: FakeResp(payload)
    try:
        return mod.fetch_leases("COTTAGE")
    finally:
        ur.urlopen = real_urlopen


# ── THE SHAPE OF THE FAILURE ──────────────────────────────────────────────────────────────────
# A clean JSON document with ONE byte the router did not encode as UTF-8: 0xe5, which in Latin-1 is
# "å", as a Danish or Swedish hostname carries it. Built as bytes deliberately: a str fixture could
# not carry an undecodable byte at all, and a test that cannot reproduce the failure proves nothing.
DIRTY = (b'[{"address":"192.0.2.31","mac-address":"00:00:5E:00:53:31",'
         b'"host-name":"Sm\xe5-TV","dynamic":"true","comment":""},'
         b'{"address":"192.0.2.20","mac-address":"00:00:5E:00:53:32",'
         b'"host-name":"Hub","dynamic":"false","comment":"k\xe5llare"}]')
CLEAN = (b'[{"address":"192.0.2.7","mac-address":"00:00:5E:00:53:33",'
         b'"host-name":"pool","dynamic":"true","comment":"screenlogic"}]')

rows, why = sweep_with(DIRTY)
check("an undecodable byte does not cost the snapshot", why is None and rows is not None,
      f"why={why!r}")
check("every row survives — the table is not truncated at the bad byte",
      rows is not None and len(rows) == 2, f"{len(rows) if rows else 0} row(s)")

by_mac = {r["mac"]: r for r in (rows or [])}
a = by_mac.get("00:00:5E:00:53:31", {})
b = by_mac.get("00:00:5E:00:53:32", {})

check("the two fields every consumer joins on are undamaged",
      a.get("address") == "192.0.2.31" and b.get("mac") == "00:00:5E:00:53:32",
      f"{a.get('address')!r} {b.get('mac')!r}")
check("a damaged HOSTNAME is marked, and says which field",
      a.get("undecodable") == ["hostname"], f"{a.get('undecodable')!r} on {a.get('hostname')!r}")
check("a damaged COMMENT is marked too — it is the other free-text field the router stores",
      b.get("undecodable") == ["comment"], f"{b.get('undecodable')!r} on {b.get('comment')!r}")
check("  ...and the replacement character is what actually landed in the value",
      "�" in a.get("hostname", ""), repr(a.get("hostname")))

# ── THE CONTROL: this check must be able to FAIL ───────────────────────────────────────────────
# A marker that appears on every row is not a marker. The clean table proves the flag is absent
# when nothing is damaged — without this, a bug that stamped `undecodable` unconditionally would
# pass every assertion above.
clean_rows, clean_why = sweep_with(CLEAN)
check("a CLEAN table carries no marker at all", clean_why is None and clean_rows is not None
      and all("undecodable" not in r for r in clean_rows),
      f"why={clean_why!r} rows={clean_rows!r}")

# And the mirror: the marker is driven by the DATA, so a row that is clean in a dirty table must
# also be unmarked. Both fixtures above have one of each, which is why the fixture holds two rows
# rather than one.
check("in a dirty table, an undamaged FIELD on a damaged row is not swept up",
      a.get("undecodable") == ["hostname"] and "comment" not in (a.get("undecodable") or []),
      f"{a.get('undecodable')!r}")

print("\nstatus:", "ok" if not fail else "FAILED")
sys.exit(fail)
