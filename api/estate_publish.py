"""The information tables and the scans: their names, their columns, and one house's scan saved
(design rakhwala-khajana, sections 3 and 5).

The eight curated tables — the six kinds, the catalogue, the classifier — are written by declared
corrections alone. The two scan tables are written by each house's `sweep`, `sweep_identity` by
`identity`. The columns are schema.json's; the lists below are the order each set is served in.
"""

import json

import keep
import register_publish
from register_publish import PublishError  # noqa: F401 — re-exported for callers

# ── the tables, their columns, and what identifies a row ────────────────────────────────

TABLES = {
    "things":      "haEstateThing",
    "networks":    "haEstateNetwork",
    "endpoints":   "haEstateEndpoint",
    "artefacts":   "haEstateArtefact",
    "services":    "haEstateService",
    "credentials": "haEstateCredential",
    "entries":     "haEstateEntry",
    "item_types":  "haItemType",
    "sweep_macs":  "haSweepMac",
    "sweep_leases": "haSweepLease",
    # The identity job's table: written by `identity`, read by the composition.
    "sweep_identity": "haSweepIdentity",
}

COLUMNS = {
    "things": ("name", "house", "category", "status", "make", "model", "serial", "room",
               "count", "installed", "warranty", "becomes_device", "notes", "source"),
    "networks": ("name", "house", "cidr", "gateway", "role", "owner", "ssid",
                 "reachable_from", "notes", "source"),
    "endpoints": ("name", "house", "url", "auth", "auth_ref", "gives", "state",
                  "belongs_to", "notes", "source"),
    "artefacts": ("name", "subject", "shape", "store", "owner", "write_mode", "writer",
                  "cardinality", "last_written", "notes", "source"),
    "services": ("name", "house", "kind", "vendor", "reachable", "auth_ref", "account",
                 "meter", "serves", "identifiers", "notes", "source"),
    # `key`: the slug for the row and the table's _row_key, keyed by the seed
    # migration; a credential row is addressed at the row door by it.
    "credentials": ("key", "item", "org", "held", "used_by", "owned_by_item", "unlocks",
                    "notes", "source"),
    "entries": ("kind", "key", "name", "as_of", "register_ref", "relations", "attrs",
                "gaps", "source"),
    # `register_type` is the field register.py reads to decide what a device IS — _classify
    # returns spec["register_type"] — so a set without it is worth nothing.
    "item_types": ("type", "match", "note", "register_type"),
    # `hostname` and `note`: the reverse DNS name the sweep saw, a
    # discovered column the sweep writes; and a person's note, curated, which the sweep
    # carries back as it read it and never authors.
    "sweep_macs": ("mac", "name", "vendor", "ip", "network", "site", "first_seen",
                   "last_seen", "source", "hostname", "note"),
    # `undecodable` lists which of a lease's own fields came off the MikroTik as bytes that
    # would not decode as UTF-8, and it is stamped ONLY when something is damaged. A dropped
    # `undecodable` puts a damaged hostname in the store looking exactly like an ordinary one.
    "sweep_leases": ("site", "mac", "address", "hostname", "comment", "static",
                     "undecodable"),
    "sweep_identity": ("mac", "model", "serial", "identity_note", "as_of", "source"),
}

# The estate's JSON-BEARING STRING COLUMNS travel as TEXT: the store's model declares them
# `string` (its labels say so, "Reachable From (JSON)"), the same convention as the register
# five's; a column of the store's `json` kind travels as an object.
JSON_COLUMNS = {
    "networks": ("reachable_from",),
    "services": ("serves", "identifiers"),
    "credentials": ("unlocks",),
    "entries": ("register_ref", "relations", "attrs", "gaps"),
    "item_types": ("match",),
    # A LIST OF FIELD NAMES, so it travels as JSON like every other list here. The store's
    # column is a string; serialising is what makes ["hostname"] and ["hostname","comment"]
    # both readable, where a join would make a comma in a field name unrecoverable.
    "sweep_leases": ("undecodable",),
}

# What identifies a row within its set, so a sent row matches a stored one whatever the order.
# `sweep_leases` is keyed on the address too: a machine holds a static lease on its wired address
# and a dynamic one from the same interface, so (site, mac) names two real rows.
IDENTITY = {
    "things": ("house", "name"),
    "networks": ("house", "name"),
    "endpoints": ("house", "name"),
    "artefacts": ("name",),
    "services": ("house", "name"),
    "credentials": ("key",),
    "entries": ("kind", "key"),
    "item_types": ("type",),
    "sweep_macs": ("mac",),
    "sweep_leases": ("site", "mac", "address"),
    "sweep_identity": ("mac",),
}

# EVERY COLUMN IS CURATED HERE, and that is the difference from the register five. There,
# a device's ip and firmware are DISCOVERED — the sweep owns them and they legitimately
# move between one publish and the next, so a difference is drift and not a defect. These
# ten are written from files a person maintains, so a column that differs is a real
# disagreement and nothing about them is allowed to drift silently.
#
# The exception proves it: sweep_macs and sweep_leases are discovered end to end, but they
# are also rewritten wholesale by the job that discovers them — so at the moment of the
# read-back the store must equal what was just sent, column for column, or something is
# wrong with the write and not with the world.
CURATED = {name: cols for name, cols in COLUMNS.items()}



# ── flattening ─────────────────────────────────────────────────────────────────────────

def _dumps(v):
    return None if v is None else json.dumps(v, ensure_ascii=False)


def flatten(set_name, obj, dropped):
    """One source row -> one store row, over the set's FULL declared column list.

    Over the full list deliberately: a row emitted as only the keys it happens to carry
    turns a declared-and-empty column into a missing one, and the read side then cannot
    tell "the store holds null here" from "this column was never written". That is the
    same null-is-an-answer lesson the register five learned against a live door.
    """
    cols = COLUMNS[set_name]
    jsons = JSON_COLUMNS.get(set_name, ())
    row = {}
    for c in cols:
        v = obj.get(c)
        row[c] = _dumps(v) if c in jsons else v
    for k in obj:
        if k not in cols and not k.startswith("$"):
            dropped.setdefault(set_name, set()).add(k)
    return row


# The catalog's declared kinds and its as_of are DOC-level facts with no column of their
# own, and dropping them would be a real loss: estate.py shows a declared kind holding zero
# entries as zero rather than dropping it, which is the difference between "nothing of this
# kind exists" and "nobody has looked". So they travel as ONE sentinel row, the same
# convention the store uses for the classifier's `$excluded` block — a row whose
# key says it is not an entry, filtered back out on the read side.
KINDS_ROW_KEY = "$kinds"

# The classifier's exclusion list, same sentinel convention as $kinds above.
ITEM_TYPES_EXCLUDED_KEY = "$excluded"



def _norm(k):
    """gatewayId and gateway_id are one column named two ways — the door serves camelCase."""
    return register_publish._norm_key(k)


def read_rows(timeout=60, sets=None, budget=None, on_table=None, copy_ok=False, ages=None):
    """Every row the store holds, per set. The register's own reader, passed its arguments."""
    return register_publish.read_rows(
        timeout=timeout, tables={k: v for k, v in TABLES.items() if sets is None or k in sets},
        budget=budget, on_table=on_table, copy_ok=copy_ok, ages=ages)


def scanned():
    """The scanned MACs of every home as the scans have them, without a person's words."""
    return register_publish._asked(keep.scanned)


def save_scan(house, macs, leases=None):
    """One house's scan, saved without reading or changing the other's (design rakhwala-khajana,
    section 5). `macs` are the MACs this scan saw; `leases` are all this house's leases, or None
    where the router was not read. A scan that saw nothing names nothing and removes no lease."""
    got = register_publish._asked(keep.save_scan, house, macs, leases)
    return {name: got[keep.table_of(TABLES[name])] for name in ("sweep_macs", "sweep_leases")
            if keep.table_of(TABLES[name]) in got}
