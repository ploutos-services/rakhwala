"""The device register.

    device        one row per physical item, in every home
    device_type   one row per kind; the ACTIONS live here
    driver        one row per protocol; verb -> wire call
    knowledge     one row per measured fact, with its probe and date


WHAT THIS FILE IS AND IS NOT

It is the register's reader and its resolver. It is NOT a second copy of the home's
data: every fact it serves is read from whoever owns it, and the composition is done
here at read time rather than written into a file that would then age.

    names, sites, notes                   the sweep's MAC rows in the store (ha_sweep_mac); a
                                          person's name or note is a PATCH on that row
    models, serials                       the identity job's table (ha_sweep_identity)
    the classification (what type a thing is)   the store's ha_item_type rules, register_type
    every shade fact                       the PowerView gateway, asked live
    type / controllable / routes / NAME    the store's ha_device and ha_device_route — the register's
                                           OWN judgements, edited in the store

The overlay's `name` OVERRIDES the sweep's for every family. The sweep names a device by
what the network calls it, which for a cloud device is often a placeholder; the overlay is
where somebody decides what the thing IS, and that is what a person addresses on /v1/state.
Classification still runs on the OBSERVED name — see the composition loop for why.

A device the overlay says nothing about is still registered: typed by the classifier,
controllable false, routes empty — inventory-only. Absent from the overlay means
"nothing proven about how to reach it", never "not there". Silence about a device is
the one outcome this must not have.

"""

import collections.abc
import json
import pathlib
import typing

import refusals
import register_store

import fault_log

went_on_logger = fault_log.went_on_logger

HERE = pathlib.Path(__file__).parent
DATA = HERE / "data" / "register"


def _load(name: str) -> typing.Any:
    return json.loads((DATA / name).read_text())


def schema() -> typing.Any:
    return _load("schema.json")


# THE SIX INFORMATION KINDS ARE SERVED FROM THE STORE. A row is edited in the development
# store and carried to every other by a declared correction, and the snapshot is the suite's
# stamped copy. A store that does not answer is a refusal by name, never a file read instead.
def _info(reader: collections.abc.Callable[..., typing.Any]) -> list[dict[str, typing.Any]]:
    import estate_store
    try:
        return reader()
    except estate_store.StoreUnavailable as e:
        raise refusals.Unreachable(str(e)) from e


def things() -> list[dict[str, typing.Any]]:
    import estate_store
    return _info(estate_store.things)


def networks() -> list[dict[str, typing.Any]]:
    import estate_store
    return _info(estate_store.networks)


def credentials() -> list[dict[str, typing.Any]]:
    import estate_store
    return _info(estate_store.credentials)


def endpoints() -> list[dict[str, typing.Any]]:
    import estate_store
    return _info(estate_store.endpoints)


def artefacts() -> list[dict[str, typing.Any]]:
    import estate_store
    return _info(estate_store.artefacts)


def services() -> list[dict[str, typing.Any]]:
    import estate_store
    return _info(estate_store.services)


# THE CURATED REGISTER COMES FROM THE STORE AND FROM NOWHERE ELSE. There is no fallback and
# there must not be one: a compose that silently finds nothing is worse than the refusal
# register_store raises by name.

def _curated(reader: collections.abc.Callable[..., typing.Any]) -> typing.Any:
    """A hold with nothing in it yet is a refusal every door answers 503 to, never a crash."""
    try:
        return reader()
    except register_store.StoreUnavailable as e:
        raise refusals.Unreachable(str(e)) from e


def device_types() -> list[dict[str, typing.Any]]:
    return _curated(register_store.device_types)


def drivers() -> list[dict[str, typing.Any]]:
    return _curated(register_store.drivers)


def knowledge() -> list[dict[str, typing.Any]]:
    return _curated(register_store.knowledge)


def _overlay() -> typing.Any:
    return _curated(register_store.overlay)


def _classifier() -> dict[str, typing.Any]:
    """The classifier's rules, from the store's ha_item_type rows:
    `{"types": [...], "excluded": {"match": [...]}}`. item-types.json is gone; a store that
    does not answer is a composition that cannot classify, refused by name."""
    import estate_store
    try:
        return {"types": estate_store.item_types(),
                "excluded": {"match": list((estate_store.item_types_excluded() or {})
                                           .get("match") or [])}}
    except estate_store.StoreUnavailable as e:
        raise refusals.Unreachable(f"the classifier's rules: {e}") from e


def _sweep_rows() -> dict[str, dict[str, typing.Any]]:
    """{MAC: row} — the sweep's MAC rows in this world's store, every one, including rows no
    sweep has seen. The MAC inventory is a store row; the names file is gone."""
    import estate_store
    try:
        rows = estate_store.sweep_macs()
    except estate_store.StoreUnavailable as e:
        raise refusals.Unreachable(f"the sweep's MAC rows: {e}") from e
    return {(r.get("mac") or "").upper(): r for r in rows if r.get("mac")}


def _identity_rows() -> dict[str, dict[str, typing.Any]]:
    """{MAC: row} — `ha_sweep_identity`, the identity job's table, joined to a MAC device by
    `mac`. A table that does not answer costs the model and the serial, never the
    register: identity is a fact about a device, not a condition of its existence."""
    import estate_store
    try:
        rows = estate_store.sweep_identity()
    except estate_store.StoreUnavailable:
        went_on_logger.exception("register: identity rows")
        return {}
    return {(r.get("mac") or "").upper(): r for r in rows if r.get("mac")}


def _lease_rows() -> dict[str, list[dict[str, typing.Any]]]:
    """{MAC: [lease rows]} in the lease table's order (site, then address), from the lease hold.

    A LEASE READ THAT FAILS COSTS ADDRESSES, NEVER THE REGISTER. It is not silent: the lease
    note on the health body reads the lease hold's own state (`leases_state`), so a hold with
    nothing held or whose last attempt failed is named while the status stays UP."""
    import estate_store
    try:
        return estate_store.lease_rows_by_mac()
    except estate_store.StoreUnavailable:
        went_on_logger.exception("register: lease rows")
        return {}


def leases_state() -> dict[str, typing.Any]:
    """The lease note's input, read off the lease hold itself: what the
    hold holds and what its last attempt did, and how many addresses the held rows give. The
    module global that recorded the last composition's read is gone."""
    import estate_store
    st = estate_store._leases_held.state()
    out = {"held": st["held"], "error": st["last_error"], "addresses": 0}
    if st["held"]:
        try:
            out["addresses"] = len(estate_store.lease_addresses())
        except estate_store.StoreUnavailable as e:
            out["error"] = str(e)
    return out


def _claims(name: str, patterns: list[str]) -> bool:
    low = (name or "").lower()
    return any(pat.lower() in low for pat in patterns)


# The register_type of a device the classifier EXCLUDES — network gear, computers, the plumbing
# the houses run on. Served, never dropped; see the MAC loop in _compose.
INFRASTRUCTURE_TYPE = "infrastructure"
INFRASTRUCTURE_REASON = ("Not home automation: the classifier excludes it as network gear or a "
                         "computer, so nothing in rakhwala drives it. Registered so the population "
                         "reconciles against the wire.")


def _classify(name: str) -> str | None:
    """One classification, two renderings. The page's item-types file is the single
    owner of 'what kind of thing is this'; the register reads its register_type."""
    rules = _classifier()
    for spec in rules["types"]:
        if _claims(name, spec["match"]):
            return spec["register_type"]
    if _claims(name, rules["excluded"]["match"]):
        return None  # deliberately not home automation
    return "unclassified"


# ------------------------------------------------------------ the overlay, by its list

# THE KEY SPACES THE COMPOSERS CLAIM. A person-inserted row whose key lies in none
# of them composes whole from its listed cells; one whose key a composer owns overlays that
# composer's row and is never a second row. A dark bridge changes nothing about which is which.
MAC_PREFIX = "mac:"


# --------------------------------------------------------------------------- shades


# ---------------------------------------------------------------------- hue lights


# ---------------------------------------------------------------------- the register


# The four families whose EXISTENCE is discovered by ASKING A GATEWAY -- named here because
# their composers are named here, and nowhere else. The CATEGORY each one fills is NOT typed:
# it is read from the overlay's own `$defaults` block at composition time, so a family that is
# re-categorised in data carries its new category into every reader with no edit to this file.
# ---------------------------------------------------------------------- solar CTs


# ---------------------------------------------------------------------- resolution
