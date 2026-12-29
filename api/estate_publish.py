"""The information tables and the scans: their names, their columns, and one house's scan saved
(design rakhwala-khajana, sections 3 and 5).

The eight curated tables — the six kinds, the catalogue, the classifier — are written by declared
corrections alone. The two scan tables are written by each house's `sweep`, `sweep_identity` by
`identity`. The columns are schema.json's; the lists below are the order each set is served in.
"""

import collections.abc
import json
import typing

import keep
import keep_scan
import register_publish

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
    # `register_type` is the field the register reads to decide what a device IS — _classify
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


# ── flattening ─────────────────────────────────────────────────────────────────────────

def _dumps(v: list[str] | None) -> str | None:
    return None if v is None else json.dumps(v, ensure_ascii=False)


def flatten(set_name: str, obj: dict[str, typing.Any], dropped: dict[str, typing.Any]) -> dict[str, typing.Any]:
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



def _norm(k: dict[str, typing.Any]) -> typing.Any:
    """gatewayId and gateway_id are one column named two ways — the door serves camelCase."""
    return register_publish._norm_key(k)


def read_rows(timeout: int = 60, sets: list[str] | None = None, budget: int | None = None,
              on_table: collections.abc.Callable[..., typing.Any] | None = None, copy_ok: bool = False,
              ages: dict[str, typing.Any] | None = None) -> dict[str, list[dict[str, typing.Any]]]:
    """Every row the store holds, per set. The register's own reader, passed its arguments."""
    return register_publish.read_rows(
        timeout=timeout, tables={k: v for k, v in TABLES.items() if sets is None or k in sets},
        budget=budget, on_table=on_table, copy_ok=copy_ok, ages=ages)


def scanned() -> list[dict[str, typing.Any]]:
    """The scanned MACs of every home as the scans have them, without a person's words."""
    return register_publish._asked(keep_scan.scanned)


def save_scan(house: str, macs: list[dict[str, typing.Any]], leases: list[dict[str, typing.Any]] | None = None) -> dict[str,
              dict[str, int]]:
    """One house's scan, saved without reading or changing the other's (design rakhwala-khajana,
    section 5). `macs` are the MACs this scan saw; `leases` are all this house's leases, or None
    where the router was not read. A scan that saw nothing names nothing and removes no lease."""
    got = register_publish._asked(keep_scan.save_scan, house, macs, leases)
    return {name: got[keep.table_of(TABLES[name])] for name in ("sweep_macs", "sweep_leases")
            if keep.table_of(TABLES[name]) in got}
