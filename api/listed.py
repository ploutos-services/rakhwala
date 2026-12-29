"""The devices a gateway lists, as rows of the register: one composer for each family, and the cells a person wrote laid over them."""
import functools
import json
import typing

import gateway_members
import lutron
import register

import homes

FAMILY_PREFIXES = ("powerview:", "hue:", "lutron:", "somfy:", "enphase:")

# The device cells a listed row overlays onto a composed one. The address cells are not
# among them: a device's network name is its preferred route's `address`, and its ip is the
# router's lease or its own observed ip.
_TOP_CELLS = ("name", "house", "room", "type", "vendor", "model", "firmware", "via",
              "controllable", "gateway", "notes")

_ID_CELLS = ("mac", "serial", "gateway_id", "dhcp_hostname", "vendor_id")

NO_ROUTE_IDENTITY = (
    "no route: nothing in this estate speaks to this device, so its model and serial can "
    "only come from the unit itself, its packaging or its invoice.")


def _merge_routes(template: list[dict[str, typing.Any]] | tuple[typing.Any, ...],
                  own: dict[str, typing.Any]) -> list[dict[str, typing.Any]]:
    """The routes a composed row carries: the template's, each overlaid by the listed cells of
    the store's route with the same kind and driver, then every listed route the template does
    not carry, composed whole from its listed cells."""
    out = json.loads(json.dumps(template or []))
    for r in own.get("routes") or []:
        hit = next((t for t in out
                    if t.get("kind") == r.get("kind") and t.get("driver") == r.get("driver")),
                   None)
        if hit is None:
            out.append(dict(r))
        else:
            hit.update(r)
    return out


def _apply_listed(row: dict[str, typing.Any], own: dict[str, typing.Any],
                  template: list[dict[str, typing.Any]] | tuple[typing.Any, ...] = ()) -> dict[str, typing.Any]:
    """`row` with every listed cell of `own` over it, and its routes merged."""
    for c in _TOP_CELLS:
        if c in own:
            row[c] = bool(own[c]) if c in ("controllable", "gateway") else own[c]
    ids = row.setdefault("ids", {})
    for c in _ID_CELLS:
        if c in own:
            ids[c] = own[c]
    row["routes"] = _merge_routes(template, own)
    return row


def _blank(key: str) -> dict[str, typing.Any]:
    return {"key": key, "name": None, "house": None, "room": None, "type": None,
            "vendor": None, "model": None, "firmware": None,
            "ids": {c: None for c in _ID_CELLS},
            "network": {"segment": None, "ip": None, "ip_kind": None, "name": None,
                        "reachable_from": []},
            "via": None, "controllable": False, "gateway": False, "routes": [], "notes": None}


def _listed_devices(overlay: dict[str, dict[str, dict[str, typing.Any]]],
                    swept: dict[str, dict[str, typing.Any]]) -> list[dict[str, typing.Any]]:
    """THE WALK OF PERSON-INSERTED ROWS. Every listed row whose key no other
    composer claims, composed whole from its listed cells; a `mac:` row composes whole until a
    sweep row carries its MAC, and overlays the sweep's row from then on. An unlisted row is
    not in the overlay and composes as nothing. No composer reads any prefix of its own here:
    the alarm panel's garage doors are such rows, and another is an insert in the store."""
    out = []
    for key, own in sorted(overlay["devices"].items()):
        if not own:
            continue                     # unlisted: the publish wrote it, a person did not
        if key.startswith(register.MAC_PREFIX):
            if key[len(register.MAC_PREFIX):].upper() in swept:
                continue
        elif key.startswith(FAMILY_PREFIXES):
            continue
        row = _apply_listed(_blank(key), own)
        if key.startswith(register.MAC_PREFIX) and not row["ids"].get("mac"):
            row["ids"]["mac"] = key[len(register.MAC_PREFIX):]
        row["network"]["name"] = _preferred_address(row["routes"])
        out.append(row)
    return out


def _preferred_address(routes: list[dict[str, typing.Any]]) -> str | None:
    """A device's network name: its preferred route's `address`."""
    for r in routes or []:
        if r.get("preferred") and r.get("address"):
            return r["address"]
    return None


def _somfy_devices(overlay: dict[str, dict[str, dict[str, typing.Any]]], gateway: dict[str, str]) -> list[dict[str, typing.Any]]:
    """One device row per RTS drape the TaHoma gateway reports, from its held members reading.

    The gateway ITSELF, its wifi interface and an empty ZigBee controller come back in the
    same reading and are dropped here — they are the plumbing that reaches the drapes.
    """
    defaults = overlay["defaults"].get(gateway["template"])
    if not defaults:
        return []
    per_device = overlay["devices"]
    found = gateway_members._members(gateway["template"], overlay)["devices"]
    out = []
    for dev in found:
        url = dev.get("deviceURL") or ""
        if not url.startswith("rts://"):
            continue
        key = gateway["key_prefix"] + url.rsplit("/", 1)[-1]
        own = per_device.get(key, {})
        out.append({
            "key": key,
            "name": own.get("name") or dev.get("label"),
            "house": gateway["home"],
            "room": own.get("room"),
            "type": own.get("type", defaults["type"]),
            "vendor": "Somfy",
            "model": (dev.get("definition") or {}).get("widgetName"),
            "firmware": None,
            "ids": {"mac": None, "serial": None, "gateway_id": url,
                    "dhcp_hostname": None, "vendor_id": None},
            "network": {"segment": None, "ip": None, "ip_kind": None, "reachable_from": []},
            "via": defaults["via"],
            "controllable": own.get("controllable", defaults["controllable"]),
            # Every row carries the key so a consumer never has to ask whether it
            # is absent or false. A device in these families is not a gateway.
            "gateway": False,
            "routes": _merge_routes(defaults["routes"], own),
            "notes": own.get("notes") or (
                "Somfy RTS — ONE-WAY. Commands transmit; nothing reports back, so this device "
                "can never confirm what it did."),
        })
    return out


def _lutron_devices(overlay: dict[str, dict[str, dict[str, typing.Any]]], gateway: dict[str, str]) -> list[dict[str, typing.Any]]:
    """One device row per Lutron OUTPUT the processor's program declares, from its held members
    reading. Keypads are inputs and are not rows."""
    defaults = overlay["defaults"].get(gateway["template"])
    if not defaults:
        return []
    per_device = overlay["devices"]
    outputs = gateway_members._members(gateway["template"], overlay)["outputs"]
    out = []
    for o in outputs:
        key = f"{gateway['key_prefix']}{o['id']}"
        own = per_device.get(key, {})
        out.append({
            "key": key,
            "name": own.get("name") or o["name"],
            "house": gateway["home"],
            "room": own.get("room") or o["area"],
            "type": own.get("type", defaults["type"]),
            "vendor": "Lutron",
            "model": o["output_type"],
            "firmware": None,
            "ids": {"mac": None, "serial": None, "gateway_id": o["id"],
                    "dhcp_hostname": None, "vendor_id": None},
            "network": {"segment": None, "ip": None, "ip_kind": None, "reachable_from": []},
            "via": defaults["via"],
            "controllable": own.get("controllable", defaults["controllable"]),
            # Every row carries the key so a consumer never has to ask whether it
            # is absent or false. A device in these families is not a gateway.
            "gateway": False,
            "routes": _merge_routes(defaults["routes"], own),
            # The vendor's own class, carried because it decides whether a level between
            # the ends means anything: a NON_DIM output lands at an end and reports it,
            # which reads as a failed write to anyone who does not know.
            "notes": own.get("notes") or (
                f"Lutron output {o['id']}, {o['output_type']}."
                + ("" if o["output_type"] not in lutron.NON_DIMMING else
                   " NOT DIMMABLE — it holds 0 or 100 and a value between them lands at an end.")),
        })
    return out


def _shade_devices(overlay: dict[str, dict[str, dict[str, typing.Any]]], gateway: dict[str, str]) -> list[dict[str, typing.Any]]:
    """One device row per shade the gateway knows, from its held members reading.

    positions/battery/signal are STATE, not register fields, so they are not written here.
    """
    defaults = overlay["defaults"][gateway["template"]]
    per_device = overlay["devices"]
    got = gateway_members._members(gateway["template"], overlay)
    shades = got["shades"]
    rooms = {int(k) if str(k).isdigit() else k: v for k, v in (got.get("rooms") or {}).items()}
    out = []
    for s in shades:
        key = f"{gateway['key_prefix']}{s['id']}"
        own = per_device.get(key, {})
        routes = _merge_routes(defaults["routes"], own)
        out.append({
            "key": key,
            "name": s.get("ptName"),
            "house": gateway["home"],
            "room": rooms.get(s.get("roomId")),
            "type": own.get("type", defaults["type"]),
            "vendor": "Hunter Douglas",
            "model": f"PowerView Gen {s.get('firmware', {}).get('revision')}",
            "firmware": ".".join(str(s.get("firmware", {}).get(k))
                                 for k in ("revision", "subRevision", "build")),
            "ids": {
                "mac": None,
                "serial": s.get("serialNumber"),
                "gateway_id": s.get("id"),
                "dhcp_hostname": None,
                "vendor_id": s.get("bleName"),
            },
            "network": {
                # A shade has no IP: it speaks BLE to the gateway. Reporting one would
                # be an invention, and reporting the gateway's own would be worse — it
                # would read as an address you could call.
                "segment": None, "ip": None, "ip_kind": None,
                "reachable_from": [],
            },
            "via": defaults["via"],
            "controllable": own.get("controllable", defaults["controllable"]),
            # Every row carries the key so a consumer never has to ask whether it
            # is absent or false. A device in these families is not a gateway.
            "gateway": False,
            "routes": routes,
            "notes": own.get("notes"),
        })
    return out


def _hue_devices(overlay: dict[str, dict[str, dict[str, typing.Any]]], gateway: dict[str, str]) -> list[dict[str, typing.Any]]:
    """One device row per light this bridge knows, from its held members reading.
    on/brightness/reachable are STATE and are not written here."""
    defaults = overlay["defaults"].get(gateway["template"])
    if not defaults:
        return []
    got = gateway_members._members(gateway["template"], overlay)
    lights, room_of = got["lights"], got["room_of"]
    out = []
    for lid, light in sorted(lights.items(), key=lambda kv: int(kv[0])):
        key = f"{gateway['key_prefix']}{lid}"
        own = overlay["devices"].get(key, {})
        out.append({
            "key": key,
            "name": light.get("name"),
            "house": gateway["home"],
            "room": own.get("room", room_of.get(lid)),
            "type": own.get("type", defaults["type"]),
            "vendor": "Signify (Philips Hue)",
            "model": light.get("modelid"),
            "firmware": light.get("swversion"),
            "ids": {
                # A Zigbee lamp has no MAC and no IP: it speaks to the bridge, and the
                # bridge speaks IP. uniqueid is the lamp's own Zigbee identity and is
                # the only id that survives the bridge renumbering its lights.
                "mac": None,
                "serial": None,
                "gateway_id": lid,
                "dhcp_hostname": None,
                "vendor_id": light.get("uniqueid"),
            },
            "network": {"segment": None, "ip": None, "ip_kind": None, "reachable_from": []},
            "via": defaults["via"],
            "controllable": own.get("controllable", defaults["controllable"]),
            # Every row carries the key so a consumer never has to ask whether it
            # is absent or false. A device in these families is not a gateway.
            "gateway": False,
            "routes": _merge_routes(defaults["routes"], own),
            "notes": own.get("notes"),
        })
    return out


def identity_note(device: dict[str, typing.Any], stored: str | None = None) -> str | None:
    """Why this device has no model or no serial -- on EVERY row that lacks one.

    Ask 4's Done is that a device either carries these two fields or carries a recorded
    "I could not find it, and here is what was tried". A blank tooltip reads as *the estate
    does not know*; a sentence with a reason in it has an owner and a fix. So the reason is
    served beside the gap rather than left for a renderer to invent, and it is composed from
    three sources in order: what `rakhwala.py identity` last wrote on the device's own row,
    then the DRIVER's own account of what an identity probe of it can and cannot say
    (the driver row, beside that driver's other wire facts), then the fact that nothing here
    speaks to it at all.

    Null when both fields are present -- a note about a gap that does not exist is noise.
    """
    have_model = bool(device.get("model"))
    have_serial = bool((device.get("ids") or {}).get("serial"))
    if have_model and have_serial:
        return None
    gap = " and ".join(f for f, ok in (("model", have_model), ("serial", have_serial)) if not ok)
    if stored:
        return stored
    routes = device.get("routes") or []
    if not routes:
        return f"missing {gap} — {NO_ROUTE_IDENTITY}"
    drivers_by_name = {d["driver"]: d for d in register.drivers()}
    for r in routes:
        row = drivers_by_name.get(r.get("driver")) or {}
        if row.get("identity_note"):
            return f"missing {gap} — {row['identity_note']}"
    return (f"missing {gap} — the {routes[0].get('driver')!r} driver has no account of what "
            f"an identity probe of it can tell you; that is a gap in the driver table.")


def _enphase_devices(overlay: dict[str, dict[str, dict[str, typing.Any]]], gateway: dict[str, str]) -> list[dict[str, typing.Any]]:
    """One `solar-ct` device row per live CT the Enphase gateway reports, from its held
    members reading, keyed `enphase:<eid>:<channel>`."""
    defaults = overlay["defaults"].get(gateway["template"])
    if not defaults:
        return []
    cts = gateway_members._members(gateway["template"], overlay)["cts"]
    out = []
    for ct in cts:
        key = ct["key"]
        own = overlay["devices"].get(key, {})
        out.append({
            "key": key,
            "name": own.get("name") or f"CT {ct['eid']}:{ct['channel']} ({ct['type']})",
            "house": gateway["home"],
            "room": None,
            "type": own.get("type", defaults["type"]),
            "vendor": "Enphase",
            "model": None,
            "firmware": None,
            "ids": {"mac": None, "serial": None, "gateway_id": f"{ct['eid']}:{ct['channel']}",
                    "dhcp_hostname": None, "vendor_id": str(ct["eid"])},
            "network": {"segment": None, "ip": None, "ip_kind": None, "reachable_from": []},
            "via": defaults["via"],
            "controllable": own.get("controllable", defaults["controllable"]),
            "gateway": False,
            "routes": _merge_routes(defaults["routes"], own),
            "notes": own.get("notes") or (
                f"Enphase {ct['type']} CT, meter {ct['eid']} channel {ct['channel']}. A meter: "
                f"it reads power and counters and drives nothing."),
        })
    return out


# ONE ENTRY PER GATEWAY: a member's key resolves from ITS OWN gateway's
# held members reading, so a dark bridge costs its own lamps and never another gateway's. Two
# gateways of one family are two entries; each loss is named with its reach.
COMPOSERS = {"shades": _shade_devices, "hue": _hue_devices, "lutron": _lutron_devices,
             "somfy": _somfy_devices, "enphase": _enphase_devices}


def _gateway_families(gateways: list[dict[str, str]] | tuple[typing.Any, ...] = homes.GATEWAYS) -> tuple[typing.Any, ...]:
    """(family, its composer, its templates) for each gateway of `homes.json`, in the file's order."""
    unknown = sorted({g["family"] for g in gateways} - set(COMPOSERS))
    if unknown:
        raise homes.BadSettings(f"homes.json names a gateway family no composer here builds: {unknown}")
    return tuple((g["family"], functools.partial(COMPOSERS[g["family"]], gateway=g), (g["template"],))
                 for g in gateways)


GATEWAY_FAMILIES = _gateway_families()
