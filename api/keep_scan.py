"""One home's scan of its networks, kept: the devices it saw and its leases, and no row of another home's."""
import typing

import keep
import keep_wire


def scanned(role: str = "jobs", timeout: int = 60) -> list[dict[str, typing.Any]]:
    """The one list of scanned MACs as the programs have it, without a person's words: what a
    scan starts a new row from, so a name or a first sighting is carried into the other house."""
    things, _mark, _age = keep.whole("sweep_mac", role=role, timeout=timeout)
    return [keep.row_of("sweep_mac", t) for t in keep.one_list([t["thing"] for t in things])]


def save_scan(house: str, macs: list[dict[str, typing.Any]], leases: list[dict[str, typing.Any]] | None = None,
              role: str = "jobs", timeout: int = 60) -> str | dict[str, typing.Any]:
    """One house's scan: the MACs it saw, and its leases as all there are. No other house's row is
    read for it or changed by it. Returns {table: {written, retired}}."""
    if not house:
        raise keep_wire.Malformed("a scan is one house's, and no house is named")

    def act() -> dict[str, dict[str, int]]:
        had, _m, _a = keep.whole("sweep_mac", role=role, where=[["house", "=", house]], timeout=timeout)
        marks = {t["thing"]["mac"]: t["mark"] for t in had}
        things = [keep._put("sweep_mac", {**keep.thing_of("sweep_mac", r, whole=True), "house": house},
                       marks.get(r["mac"])) for r in macs]
        alls, out = [], {"ha_sweep_mac": {"written": len(things), "retired": 0}}
        if leases is not None:
            theirs, mark, _a = keep.whole("sweep_lease", role=role, where=[["site", "=", house]],
                                     timeout=timeout)
            new = [keep.thing_of("sweep_lease", {**r, "site": house}, whole=True) for r in leases]
            named = {keep._text(keep._id("sweep_lease", t)) for t in new}
            gone = [t for t in theirs if keep._text(keep._id("sweep_lease", t["thing"])) not in named]
            things += [keep._put("sweep_lease", t) for t in new]
            alls = [{"kind": "sweep_lease", "where": {"site": house}, "mark": mark}]
            out["ha_sweep_lease"] = {"written": len(new), "retired": len(gone)}
        if things or alls:
            keep.save(things, alls, role=role, timeout=timeout)
        return out
    return keep.deciding(act)
