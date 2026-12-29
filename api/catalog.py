"""Build the device table: one row per item type, one column per house.

The rule the page exists to enforce: a device the estate can drive is DRIVEN and says
what drives it; a device it cannot is marked undriven and says so out loud. An absent
row and an unreachable device must never look the same -- so nothing is ever dropped. A
device matching no type comes back under `unclassified`, and the devices deliberately
left out come back as a count with the reason attached.

Three states, not two, and the third is the one that keeps this honest:

    driven = true    the register carries a usable route, and it names the driver
    driven = false   nothing drives it
    driven = null    the register could not be read, so we do not know

Collapsing null into false is how a page starts lying quietly the first time a
source is down.

A GATEWAY IS NOT DRIVEN — THE DEVICES BEHIND IT ARE, and the page says which. A Hue
bridge, the PowerView gateway and the TaHoma gateway are never the thing anyone commands,
so asking whether one is `driven` gets the noun wrong: for the day this page first read
the register it answered driven:false for them while the lights and shades
were being driven through them. Each row therefore carries `serves` — how many register
devices reach the world through THAT box — and a row is honest in one of two ways rather
than false in one.

    driven = true    something commands this device directly
    serves = N       N devices are commanded THROUGH it
    both zero        nothing reaches it and nothing goes through it

The join is DNS: routes name a gateway by hostname, inventory rows carry a
MAC, and the register carries the address for that MAC. Resolving the handful of distinct
route names is not a new dependency — the resolver became a dependency of every device
call when the estate stopped addressing devices by IP, and that trade was taken
deliberately with its cost written down.

The question this page asks is the register's: it claims only a route that has been
proven, so "reachable" here means the estate can drive the device.
"""

import concurrent.futures
import logging
import pathlib
import socket
import threading
import time
import typing

import compose
import register

import fault_log
import homes

logger = fault_log.logger
went_on_logger = fault_log.went_on_logger

HERE = pathlib.Path(__file__).parent

DRIVEN_KINDS = ("direct",)   # a route the estate can actually take
SITES = list(homes.NAMES)


log = logging.getLogger("rakhwala")

# THE RESOLVER IS NOT ALLOWED TO HOLD THE DOOR. This page's join is DNS (see the
# header), and `socket.gethostbyname` takes no timeout: resolved inline, one after
# another, with no cache and no bound, a resolver that stalls holds /health, /v1/devices and
# every caller of them for as long as it stalls. Measured: a `GET /health` took 86.4s while the
# register composition inside it took 7.3s; the missing eighty seconds were here.
#
# So: asked CONCURRENTLY, with a budget for the lot, and remembered. A name that does not
# answer inside the budget is skipped exactly as an unresolvable one already was — the row
# then carries serves=0, which is the same thing this page has always said when it cannot
# credit a box, and the skip is journalled by name rather than silent.
RESOLVE_TTL_SECONDS = 600
RESOLVE_BUDGET_SECONDS = 5.0
_RESOLVED: dict = {}


# THE BOUND ABOVE MAKES THIS SAFE, NOT FREE. Waiting on the call that crosses the TTL makes
# that caller pay a resolve round (measured: /health 0.015s warm, 0.907s on that call).
#
# So an EXPIRED name is served from hand and re-resolved behind the caller; only a name never
# seen before is waited for, and that wait is still bounded by RESOLVE_BUDGET_SECONDS. A
# refresh already in flight is not started twice.
_REFRESHING: set = set()
_REFRESH_LOCK = threading.Lock()


def _refresh_behind(names: list[str]) -> None:
    """Re-resolve expired names on a background thread. Never raises into the caller."""
    with _REFRESH_LOCK:
        todo = [n for n in names if n not in _REFRESHING]
        _REFRESHING.update(todo)
    if not todo:
        return

    def run() -> None:
        try:
            _ask(todo)
        finally:
            with _REFRESH_LOCK:
                _REFRESHING.difference_update(todo)

    threading.Thread(target=run, daemon=True, name="resolve-refresh").start()


def _resolve(addresses: list[str]) -> dict[str, str]:
    """address -> ip, for the addresses that answer within the budget. Never raises."""
    now = time.time()
    out, ask, stale = {}, [], []
    for a in addresses:
        held = _RESOLVED.get(a)
        if held and now - held[0] < RESOLVE_TTL_SECONDS:
            if held[1]:
                out[a] = held[1]
        elif held:
            # HELD BUT EXPIRED: answer with what is in hand, re-resolve behind. An address
            # whose IP moved is served one page stale at most; a caller who waits for DNS is
            # the defect.
            if held[1]:
                out[a] = held[1]
            stale.append(a)
        else:
            ask.append(a)
    if stale:
        _refresh_behind(stale)
    if not ask:
        return out
    return {**out, **_ask(ask)}


def _ask(ask: list[str]) -> dict[str, str]:
    """Resolve these names now, concurrently, inside the budget. Fills the cache; never raises."""
    out = {}
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(ask)),
                                                 thread_name_prefix="resolve")
    try:
        futures = {pool.submit(socket.gethostbyname, a): a for a in ask}
        done, pending = concurrent.futures.wait(futures, timeout=RESOLVE_BUDGET_SECONDS)
        for f in done:
            a = futures[f]
            try:
                ip = f.result()
            except (OSError, UnicodeError):
                # UnicodeError: a cloud route's address is a path, and a path segment over 63
                # characters (a ThinQ device id) is refused by the idna codec, not DNS.
                ip = None
            _RESOLVED[a] = (time.time(), ip)
            if ip:
                out[a] = ip
        if pending:
            # NOT CACHED AS A FAILURE: it did not answer in time, which is not the same as
            # not existing, and remembering it as dead for ten minutes would turn one slow
            # moment into ten minutes of a wrong page.
            log.warning("catalog: %d name(s) did not resolve within %.1fs — %s; "
                        "their boxes are credited with nothing this build",
                        len(pending), RESOLVE_BUDGET_SECONDS,
                        ", ".join(sorted(futures[f] for f in pending))[:200])
    finally:
        # wait=False on purpose: a thread still inside the resolver must not hold this
        # caller, which is the entire defect being fixed. It lands into the cache or is
        # dropped when it finally returns.
        pool.shutdown(wait=False)
    return out


def _rules() -> dict[str, typing.Any]:
    """The classifier's rules — the register's own, read from the store."""
    import estate_store
    rules = register._classifier()
    try:
        note = (estate_store.item_types_excluded() or {}).get("note")
    except estate_store.StoreUnavailable:
        went_on_logger.exception("catalog: classifier note")
        note = None
    rules["excluded"]["$comment"] = note or "deliberately not home automation"
    return rules


class NotConfigured(Exception):
    """A prerequisite is missing, named. Never a bare failure."""


def _inventory() -> list[dict[str, typing.Any]]:
    """The named MAC rows of this world's store — the sweep's table, a person's name a PATCH
    on its row. Read here, never copied; the names file is gone."""
    return [
        {"mac": v.get("mac"), "name": v.get("name"), "site": v.get("site"), "note": v.get("note")}
        for v in register._sweep_rows().values()
        if v.get("name")
    ]


def _claims(name: str, patterns: list[str]) -> bool:
    low = (name or "").lower()
    return any(p.lower() in low for p in patterns)


class Reached(typing.NamedTuple):
    """What the register says is driven, by MAC: the driver of a device, and the devices each gateway answers for."""
    by_mac: dict[str, dict]
    serves_by_mac: dict[str, list]
    error: str | None


def _reached() -> Reached:
    """THE REGISTER IS THE SOURCE NOW, not a running third-party service. Keyed by MAC because that is what the inventory
    rows carry and what survives a lease change."""
    try:
        registered = compose.devices()
        by_mac: dict = {}
        through: dict = {}
        for dev in registered:
            mac = ((dev.get("ids") or {}).get("mac") or "").upper()
            usable = [r for r in (dev.get("routes") or []) if r.get("kind") in DRIVEN_KINDS]
            if mac and usable:
                pref = [r for r in usable if r.get("preferred")] or usable
                by_mac[mac] = {"driver": pref[0].get("driver"), "device": dev.get("name")}
            for r in usable:
                if r.get("address"):
                    through.setdefault(r["address"], []).append(dev.get("name"))

        # Resolve each DISTINCT route address once, then key the answer by the gateway's
        # own MAC. A name that does not resolve is skipped rather than guessed at: the
        # cloud addresses (www.alarm.com, api.mcs3.miele.com) resolve to somebody else's
        # infrastructure and there is no box of ours behind them to credit.
        ip_serves: dict = {}
        for address, ip in _resolve(list(through)).items():
            ip_serves.setdefault(ip, []).extend(through[address])
        serves_by_mac = {}
        for dev in registered:
            mac = ((dev.get("ids") or {}).get("mac") or "").upper()
            held = (dev.get("network") or {}).get("ip")
            if mac and held and held in ip_serves:
                served = [n for n in ip_serves[held] if n != dev.get("name")]
                if served:
                    serves_by_mac[mac] = served
        return Reached(by_mac, serves_by_mac, None)
    except Exception as e:   # reported, never swallowed
        logger.exception("catalog: _reached")
        return Reached({}, {}, f"{type(e).__name__}: {e}")


def _items_of(spec: dict, site: str, devices: list, claimed: set) -> list[dict]:
    """The devices of one home that one type claims, each claimed once."""
    items = []
    for d in devices:
        if d["site"] == site and d["mac"] not in claimed and _claims(d["name"], spec["match"]):
            claimed.add(d["mac"])
            items.append({"name": d["name"], "mac": d["mac"], "note": d.get("note")})
    return items


def _rows_of(spec: dict, devices: list, claimed: set, reached: Reached) -> list[dict]:
    """One type's rows: per ITEM, not per type, for four mini-splits are four answers, and three of them being driven says
    nothing about the fourth."""
    items = {site: _items_of(spec, site, devices, claimed) for site in SITES}
    rows = []
    # Multiple items make multiple rows.
    # So a type with four mini-splits is four rows, not one cell holding four
    # names. The two columns are paired positionally and the shorter one runs
    # out into blanks -- one home having several wine coolers does not invent one in another.
    depth = max(len(items[s]) for s in SITES)
    for n in range(depth):
        cells = {}
        for site in SITES:
            item = items[site][n] if n < len(items[site]) else None
            mac = (item["mac"] or "").upper() if item else None
            by = reached.by_mac.get(mac) if mac else None
            serves = reached.serves_by_mac.get(mac) or [] if mac else []
            cells[site] = {
                "item": item,
                # A gateway counts as reached: the estate commands things through it,
                # which is what a reader of this page wants to know.
                "driven": bool(by or serves) if (item and not reached.error) else None,
                "driver": (by or {}).get("driver"),
                "serves": len(serves),
                "serves_examples": sorted(serves)[:3],
            }
        rows.append({
            "item_type": spec["type"],
            "first_of_type": n == 0,
            "note": spec.get("note") if n == 0 else None,
            "sites": cells,
        })
    return rows


def build() -> dict[str, typing.Any]:
    rules = _rules()
    devices = _inventory()
    excluded_pat = rules["excluded"]["match"]
    reached = _reached()
    claimed: set = set()
    rows = [row for spec in rules["types"] for row in _rows_of(spec, devices, claimed, reached)]

    rest = [d for d in devices if d["mac"] not in claimed]
    excluded = [d for d in rest if _claims(d["name"], excluded_pat)]
    unclassified = [d for d in rest if not _claims(d["name"], excluded_pat)]

    def tally(value: bool | None) -> int:
        return sum(
            1 for r in rows for s in SITES
            if r["sites"][s]["item"] and r["sites"][s]["driven"] is value
        )

    return {
        "rows": sorted(rows, key=lambda r: (r["item_type"], not r["first_of_type"])),
        "sites": SITES,
        "register_error": reached.error,
        "unclassified": sorted(unclassified, key=lambda d: (d["site"] or "", d["name"] or "")),
        "excluded_count": len(excluded),
        "excluded_reason": rules["excluded"]["$comment"],
        "counts": {
            "driven": tally(True), "undriven": tally(False), "unknown": tally(None),
            # Counted separately because "the estate reaches 7 things" and "the estate
            # reaches 7 things directly and 100 more through 5 gateways" are different
            # sentences, and only the second one is true.
            "served_through_gateways": sum(
                r["sites"][s]["serves"] for r in rows for s in SITES if r["sites"][s]["item"]),
        },
    }
