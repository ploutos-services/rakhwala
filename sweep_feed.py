"""What the sweep folds into the store: the router's leases, the makers' names, and the merge of one run's sightings."""
import base64
import csv
import json
import os
import sys
import typing
import urllib.request

import fault_log

logger = fault_log.logger

OUI_CSV = "/usr/share/ieee-data/oui.csv"

# PER SITE, SUFFIXED. One environment can span several homes, so an unsuffixed name has exactly
# one slot for a value that must differ per home. Binding one router to it points every other
# home's sweep at the wrong house, silently, into an append-only feed.
LEASES_KEYS = ("URL", "USER", "PASSWORD")


def leases_env_names(site_label: str) -> tuple[str, str, str] | tuple[str, ...]:
    """The three env names for THIS site. A new site needs no code change, only its job's
    SWEEP_SITE and six bound values."""
    return tuple(f"MIKROTIK_{site_label.upper()}_{k}" for k in LEASES_KEYS)


# NAMED IN homes.json, under `router`: every real read goes through leases_env_names(), which
# no scanner of literals sees, so the settings file is where env.json learns the six names.


# Two shapes of environment are read. The suffixed names bind centrally and carry the site in the
# name, so SUFFIXED WINS when present. The unsuffixed names serve an environment rendered for one
# host, which has one slot per host and so gets its own home's router by construction.

def mikrotik_env(site_label: str) -> tuple[dict[str, str], list[str], str]:
    """The site router's REST door — handed in, never worked out.

    Which router serves this site, and as whom, are deployment facts: each home's door differs
    and its credential lives in the secret store, so whatever schedules this run renders them.
    No default and no INFERENCE, for the same reason as SWEEP_SITE: a guess keeps working after
    a change and writes wrong rows.

    Returns (values-by-canonical-key, missing, via) where `via` names which renderer
    supplied them, because a value whose source is ambiguous is one nobody can check later.
    """
    names = leases_env_names(site_label)
    vals = {k: (os.environ.get(k) or "").strip() for k in names}
    if all(vals.values()):
        return vals, [], "suffixed"
    bare = {f"MIKROTIK_{k}": (os.environ.get(f"MIKROTIK_{k}") or "").strip()
            for k in LEASES_KEYS}
    if all(bare.values()):
        # Mapped onto the suffixed keys so every caller downstream sees one shape.
        return ({n: bare[f"MIKROTIK_{k}"] for n, k in zip(names, LEASES_KEYS)}, [],
                "unsuffixed")
    # NEITHER IS WHOLE. Report the SUFFIXED names as missing — they are the ones an
    # operator can bind centrally, and naming the fallback here would send somebody to
    # place a value in the renderer that is already correct wherever it runs.
    return vals, [k for k in names if not vals[k]], "neither"


def fetch_leases(site_label: str) -> typing.Any:
    """GET the DHCP lease table from the site router; rows in the snapshot's shape.

    Returns (rows, None) or (None, why) — the caller decides whether a failure is fatal
    (config missing: yes, before any work) or degrades loudly (wire failure: the devices already seen are
    still saved, and that site's leases stay as they are, visibly old).
    """
    u_name, user_name, pass_name = leases_env_names(site_label)
    vals, missing, _via = mikrotik_env(site_label)
    if missing:
        return None, "unset: " + ", ".join(missing)
    url = vals[u_name].rstrip("/") + "/rest/ip/dhcp-server/lease"
    req = urllib.request.Request(url)
    cred = base64.b64encode(
        f"{vals[user_name]}:{vals[pass_name]}".encode()).decode()
    req.add_header("Authorization", "Basic " + cred)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            # A DHCP hostname is arbitrary bytes — a router can serve one that is not UTF-8.
            # Replace, never crash: a mangled
            # character in one name must not cost the whole snapshot.
            raw = json.loads(resp.read().decode("utf-8", "replace"))
    except Exception as exc:
        logger.exception("sweep_feed: fetch_leases")
        return None, f"{url}: {exc}"
    # A REPLACED BYTE IS MARKED, NOT LEFT TO LOOK LIKE A NAME. `replace`
    # above keeps the snapshot whole and substitutes U+FFFD for whatever the router
    # actually holds — which is right, because the MAC and the address are ASCII and are
    # what every consumer of this file uses. What is NOT right is letting the result sit
    # in the feed looking like a hostname somebody chose: "TV-\ufffd\ufffd" reads as a
    # name, and a reader cannot tell it from a device genuinely called that.
    #
    # So the row says so, by name, in the same act that decodes it. The alternative —
    # refusing the row — would cost the whole
    # site's sweep for one device's hostname, and the two fields anybody joins on are
    # undamaged.
    rows = []
    for entry in raw:
        host = entry.get("host-name", "")
        comment = entry.get("comment", "")
        row = {
            "address": entry.get("address", ""),
            "mac": entry.get("mac-address", ""),
            "hostname": host,
            "static": entry.get("dynamic", "true") != "true",
            "comment": comment,
        }
        damaged = [f for f, v in (("hostname", host), ("comment", comment))
                   if "\ufffd" in v]
        if damaged:
            row["undecodable"] = damaged
        rows.append(row)
    rows.sort(key=lambda r: tuple(int(o) for o in r["address"].split("."))
              if r["address"].count(".") == 3 else (999, 0, 0, 0))
    return rows, None

# AN ABSENT TABLE IS SAID, on stderr with its consequence, and the sweep goes on: its ARP half is good.
def _absent(canonical: str, path: str, consequence: str) -> None:
    print(f"DEGRADED — {canonical}: {path} is not on this box. {consequence} "
          f"(`rakhwala.py sweep --check` has a row for it.)", file=sys.stderr)


def load_oui(path: str = OUI_CSV) -> dict[str, str]:
    if not os.path.exists(path):
        _absent("path:ieee-oui-db", path,
                "No MAC prefix can be resolved to a manufacturer on this run; every "
                "vendor this run would have written is left as whatever the feed "
                "already holds.")
        return {}
    with open(path) as f:
        return {r["Assignment"].upper(): r["Organization Name"] for r in csv.DictReader(f)}


def merge(site: str, live: dict[str, str], seen_on: dict[str, str], hostnames: typing.Any, now: str, oui: dict[str, str],
          feed_rows: list[dict[str, typing.Any]] | None = None) -> list[dict[str, typing.Any]]:
    """Fold this sweep's sightings into `feed_rows` — the MAC feed as the store holds it — and return the rows.

    `publish_sweep_to_store` hands in the one list of all homes. The merge only adds.

    `feed_rows=None` is the dry run, which reads no store: it merges onto nothing, so what
    it prints is this run's sightings and nothing older.
    """
    feed = {r["mac"]: dict(r) for r in (feed_rows or []) if r.get("mac")}

    for mac, ip in live.items():
        row = feed.setdefault(mac, {"mac": mac, "first_seen": now, "name": None})
        row["site"] = site
        row["ip"] = ip
        row["network"] = seen_on.get(mac)
        row["last_seen"] = now
        # A curated row carries first_seen=null and a `source` note saying it has
        # never been seen. The first sweep that finds it must retire both, or the row
        # contradicts itself forever.
        if not row.get("first_seen"):
            row["first_seen"] = now
        row.pop("source", None)
        # THE FALLBACK MUST NOT BE ABLE TO ERASE A FACT. This line read
        # `oui.get(...) or "locally-administered"`, so on a box with no /usr/share/
        # ieee-data/oui.csv the lookup table is empty, EVERY live row's vendor resolves
        # to the fallback, and a correct manufacturer written by a sweep from a box that
        # HAD the table is overwritten with a false one — silently, into a feed whose
        # whole rule is that a MAC never loses an attribute. A value invented from a
        # missing input is written where nobody looks again.
        #
        # Order: a live lookup wins (an OUI reassignment must reach the feed), then
        # whatever the row already carried, then the fallback. A genuinely
        # locally-administered MAC lands on the fallback on its first sweep and stays
        # there, which is the same answer as before.
        row["vendor"] = (oui.get(mac.replace(":", "")[:6])
                         or row.get("vendor")
                         or "locally-administered")
        host = hostnames.get(mac)
        if host:
            # The reverse DNS name this run saw: discovered, the sweep's, and not the
            # classifier's input.
            row["hostname"] = host
        # THE HELD NAME BEATS A NEW REVERSE DNS. A person's name is a PATCH on
        # this row; otherwise the name is the reverse DNS of the first sighting, carried
        # forward. A sweep never overwrites a name the row already holds.
        row["name"] = row.get("name") or host

    # Repair rows that were seen by an EARLIER sweep and still carry the curated row's
    # "never seen on a sweep" note. The note is provably false once last_seen exists, so it
    # goes. first_seen is left null rather than back-filled from last_seen: we know it has
    # been seen, we do not know when it was first seen, and inventing the earlier date
    # would be an inference stated as a fact.
    for row in feed.values():
        if row.get("last_seen") and "never seen" in (row.get("source") or ""):
            row.pop("source", None)

    return sorted(feed.values(), key=lambda r: (r.get("last_seen") or "", r["mac"]), reverse=True)
