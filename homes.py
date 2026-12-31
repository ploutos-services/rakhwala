"""The homes this rakhwala keeps, their gateways, and the credentials their routes name: one file of
settings, `homes.json`, and no home's name in the source.

    homes         each home's name, its time zone and the estate entry that stands for it, in the
                  order pages show them; and, where they are set, `spoken`, what a person calls it, and
                  `position`, its latitude and longitude
    gateways      each gateway whose members are devices: its family of driver, the home it serves, the
                  template its rows are built from, and the space its devices' keys lie in
    templates     what every member of a gateway is given: its type, the gateway it is reached through,
                  and its route
    credentials   for each kind of login, {the label a route names: the variables that carry it}
    readers       the programs that may read what the homes hold, by the name in their certificate, each
                  from this server's own world; without it, rakhwala's own programs and its people alone
    vendor_apps   the keys of a vendor's own app, which its cloud asks for and this source does not
                  carry; a vendor that is not here is one this home does not reach

A file that is absent, or that lacks one of these, stops the program at its start and says which.
"""
import collections.abc
import json
import os
import pathlib
import typing

from settings_folder import FOLDER

PATH = FOLDER / "homes.json"
PARTS = ("homes", "gateways", "templates", "credentials")
GATEWAY_CELLS = ("family", "home", "template", "key_prefix")


class BadSettings(Exception):
    """homes.json does not say what the program needs."""


def _is_position(said: typing.Any) -> bool:
    """{"latitude": -90 to 90, "longitude": -180 to 180}, and nothing else."""
    return (isinstance(said, dict) and set(said) == {"latitude", "longitude"}
            and all(type(v) in (int, float) for v in said.values())
            and abs(said["latitude"]) <= 90 and abs(said["longitude"]) <= 180)


def load(path: typing.Any = PATH) -> dict[str, typing.Any]:
    """The settings, checked."""
    try:
        said = json.loads(pathlib.Path(path).read_text())
    except (OSError, ValueError) as e:
        raise BadSettings(f"{path}: {e}") from e
    missing = [p for p in PARTS if p not in said]
    if missing:
        raise BadSettings(f"{path} does not carry " + ", ".join(missing))
    if not isinstance(said.get("readers", []), list) or not all(isinstance(r, str) and r for r in said.get("readers", [])):
        raise BadSettings(f"{path}: `readers` is a list of programs' names")
    names = [h.get("name") for h in said["homes"]]
    for h in said["homes"]:
        if not h.get("zone"):
            raise BadSettings(f"{path}: the home {h.get('name')!r} does not say its time zone")
        if h.get("position") is not None and not _is_position(h["position"]):
            raise BadSettings(f"{path}: the position of the home {h.get('name')!r} is not a latitude and a "
                              f"longitude in degrees")
    if not names or not all(names) or len(set(names)) != len(names):
        raise BadSettings(f"{path}: every home has a name of its own, and there is at least one: {names}")
    for g in said["gateways"]:
        lacks = [c for c in GATEWAY_CELLS if not g.get(c)]
        if lacks:
            raise BadSettings(f"{path}: the gateway {g} does not carry " + ", ".join(lacks))
        if g["home"] not in names:
            raise BadSettings(f"{path}: the gateway {g['template']} serves {g['home']!r}, which is no home here")
        t = said["templates"].get(g["template"])
        if t is None:
            raise BadSettings(f"{path}: the gateway of {g['home']} names the template {g['template']}, which is "
                              f"not here")
        if t.get("house", g["home"]) != g["home"]:
            raise BadSettings(f"{path}: the template {g['template']} is of {t['house']!r}, its gateway of "
                              f"{g['home']!r}")
    for cell in ("template", "key_prefix"):
        seen = [g[cell] for g in said["gateways"]]
        if len(set(seen)) != len(seen):
            raise BadSettings(f"{path}: two gateways share one {cell}: {sorted(seen)}")
    for kind, labels in said["credentials"].items():
        for label, variables in labels.items():
            if not variables or not all(isinstance(v, str) and v for v in variables):
                raise BadSettings(f"{path}: the {kind} credential {label} names no variable")
    return said


SETTINGS = load()
NAMES = tuple(h["name"] for h in SETTINGS["homes"])
GATEWAYS = tuple(SETTINGS["gateways"])
TEMPLATES = SETTINGS["templates"]


def listed(path: typing.Any = None) -> dict[str, dict[str, dict[str, typing.Any]]]:
    """The devices and reaches a home writes down in `devices.json`, for a home whose router is not read: {"devices": {key: its cells and routes}, "reaches": {key: its row}}. Without
    the file there are none.

        reaches   what a server speaks to on one line at a time: its key, its kind (lan or cloud), and
                  the seconds that must pass between two reads
        devices   each device's key, name, house and type, whatever else is known of it, and its routes:
                  the driver, the reach, the address, and the credential's label"""
    path = pathlib.Path(path or PATH.with_name("devices.json"))
    if not path.exists():
        return {"devices": {}, "reaches": {}}
    try:
        said = json.loads(path.read_text())
    except (OSError, ValueError) as e:
        raise BadSettings(f"{path}: {e}") from e
    out = {}
    for part, needs in (("reaches", ("key", "kind")), ("devices", ("key", "name", "house", "type"))):
        rows = said.get(part) or []
        for row in rows:
            lacks = [c for c in needs if not row.get(c)]
            if lacks:
                raise BadSettings(f"{path}: {part} {row.get('key') or row} does not carry " + ", ".join(lacks))
        out[part] = {row["key"]: row for row in rows}
        if len(out[part]) != len(rows):
            raise BadSettings(f"{path}: two of its {part} share a key")
    for key, d in out["devices"].items():
        if d["house"] not in NAMES:
            raise BadSettings(f"{path}: {key} is in {d['house']!r}, which is no home here")
        for r in d.get("routes") or []:
            lacks = [c for c in ("kind", "driver", "reach") if not r.get(c)]
            if lacks:
                raise BadSettings(f"{path}: a route of {key} does not carry " + ", ".join(lacks))
    return out


def own(name: str) -> typing.Any:
    """A module of this household's own, from the folder `ours`, or None where there is none."""
    if not PATH.with_name("ours").joinpath(name + ".py").exists():
        return None
    import importlib
    return importlib.import_module("ours." + name)


def entry_of(home: typing.Any) -> typing.Any:
    """The estate entry that stands for a home, or None for a home this file does not name."""
    return next((h.get("entry") for h in SETTINGS["homes"] if h["name"] == (home or "").upper()), None)


def houses(homes: list[dict[str, typing.Any]] | None = None) -> list[dict[str, typing.Any]]:
    """Each home as a reader outside is told of it: the code a device's `house` holds, what a person
    calls it (its code where nothing is set), and its position, or None."""
    return [{"code": h["name"], "spoken": h.get("spoken") or h["name"], "position": h.get("position")}
            for h in (SETTINGS["homes"] if homes is None else homes)]


def zone_of(home: str) -> str:
    """The time zone a home lives by, as the zone data names it."""
    return next(h["zone"] for h in SETTINGS["homes"] if h["name"] == home)


def readers(kind: str) -> dict[str, collections.abc.Callable[..., typing.Any]]:
    """{label: a reader of its value} for one kind of login: one string where one variable carries it,
    else a tuple in the file's order. An unset variable reads as an empty string; the caller names it."""
    def reader(variables: list[str]) -> collections.abc.Callable[..., typing.Any]:
        def read() -> str | tuple[typing.Any, ...]:
            values = tuple(os.environ.get(v, "") for v in variables)
            return values[0] if len(values) == 1 else values
        return read
    return {label: reader(v) for label, v in SETTINGS["credentials"].get(kind, {}).items()}


def names(kind: str, label: str) -> list[str]:
    """The variables that carry one login, in the file's order."""
    return SETTINGS["credentials"][kind][label]


# The keys each vendor's cloud asks for.
APP_KEYS = {"rinnai": ("pool_id", "client_id", "api_key"), "thinq": ("api_key",),
            "smarthq": ("client_id", "client_secret", "redirect_uri")}


def app(vendor: str, key: str) -> str:
    """One key of a vendor's app, or an empty string where the settings do not carry it."""
    return SETTINGS.get("vendor_apps", {}).get(vendor, {}).get(key, "")


def app_lacks(vendor: str) -> list[str]:
    """What the settings lack of a vendor's app keys, each as its place in the file."""
    return [f"homes.json vendor_apps.{vendor}.{k}" for k in APP_KEYS[vendor] if not app(vendor, k)]


def variables(path: typing.Any = PATH) -> list[tuple[str, int]]:
    """[(variable, its line in the file)] for every variable a credential names: what `rakhwala.py env`
    and check-manifest.py read, since no read of them is a literal in the source."""
    lines = pathlib.Path(path).read_text().splitlines()
    out = []
    for labels in load(path)["credentials"].values():
        for names in labels.values():
            for v in names:
                line = next(n for n, text in enumerate(lines, 1) if f'"{v}"' in text.split(":", 1)[-1])
                out.append((v, line))
    return sorted(set(out))
