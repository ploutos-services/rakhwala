"""`solar-day`: one `solar_day` row per CT per day, derived from history.

A DERIVATION, READING NO DEVICE. The CTs are the register's `solar-ct` rows; `solar_day.ct` is
`<eid>:<channel>` and a history key maps to it by removing `enphase:`.

    now          per CT, its newest history row — no door serves a clock, and this reads no host
                 clock or zone. A run derives every day after the CT's newest day row up to the
                 day before that row's local date under its `tz`, in order. It takes no day
                 argument.
    the start    the CT's newest day row's `read_end_at` and counter ends; each later day's
                 start is the row just written. A CT with no day row starts at its oldest history
                 row: its `as_of` the first span's `read_start_at`, its counters the start
                 counters, its `tz` the first bound's.
    the end      the last history row at or before the day's site-local midnight (`key` equal,
                 `as_of` to midnight, descending, limit one), midnight cut under the previous day
                 row's `tz` and read once more under the end row's when the two differ. The day
                 row's `tz` is the end row's.
    no row       when the end read is empty or its `as_of` is at or before the start, compared as
                 instants; the next day's span starts at the same instant, its `read_start_at`
                 two days back and visible on the row.

Every read is one filtered call, never the series.
"""
import datetime
import json
import typing
import urllib.parse

import ledger

SOURCE = "rakhwala solar-day"
CT_TYPE = "solar-ct"
KEY_PREFIX = "enphase:"
FIELDS_DLVD, FIELDS_RCVD = "whDlvd", "whRcvd"


class NoCT(Exception):
    """The register names no `solar-ct` row."""


def ct_of(key: str) -> str:
    return key.removeprefix(KEY_PREFIX)


def instant(v: typing.Any) -> datetime.datetime:
    """A stored datetime as an aware instant: the store keeps the instant; a naive answer is UTC."""
    if isinstance(v, datetime.datetime):
        d = v
    else:
        d = datetime.datetime.fromisoformat(str(v).replace("Z", "+00:00").replace(" ", "T", 1))
    return d if d.tzinfo else d.replace(tzinfo=datetime.UTC)


def zone(tz: str) -> datetime.tzinfo:
    """`-0400` as a fixed offset."""
    s = str(tz or "").strip()
    if len(s) != 5 or s[0] not in "+-" or not s[1:].isdigit():
        raise ValueError(f"tz {tz!r} is not an offset of the form -0400")
    minutes = int(s[1:3]) * 60 + int(s[3:5])
    return datetime.timezone(datetime.timedelta(minutes=-minutes if s[0] == "-" else minutes))


def local_date(as_of: str, tz: str) -> datetime.date:
    return instant(as_of).astimezone(zone(tz)).date()


def midnight_after(day: datetime.date, tz: str) -> datetime.datetime:
    """The instant the day ends: midnight starting the next day, under `tz`."""
    nxt = day + datetime.timedelta(days=1)
    return datetime.datetime(nxt.year, nxt.month, nxt.day, tzinfo=zone(tz))


def _values(row: typing.Any) -> dict[str, float]:
    v = row.get("values")
    if isinstance(v, str):
        v = json.loads(v)
    return v or {}


def _num(v: float | str | None) -> float | None:
    """A counter as a number: the store's quantity column may answer it as text."""
    return None if v is None else float(v)


def _one(store: typing.Any, params: dict[str, typing.Any], reads: list[dict[str, typing.Any]]) -> typing.Any:
    reads.append(params)
    body = store.get(urllib.parse.urlencode(params, doseq=True))
    rows = body.get("data") or []
    return rows[0] if rows else None


class Stores:
    """The three reads and the one write, each one call. `history` reads ha_history,
    `days` reads and writes solar_day, `register` reads the CT rows: all with the jobs' key."""

    def __init__(self, history: typing.Any = None, days: typing.Any = None, register: typing.Any = None) -> None:
        self.history = history or ledger.HISTORY
        self.days = days or ledger.SOLAR_DAYS
        self.register = register or ledger.REGISTER_DEVICES


def cts(stores: 'Stores') -> list[str]:
    body = stores.register.get(urllib.parse.urlencode({"type": CT_TYPE, "order": "key",
                                                       "limit": 1000}))
    keys = sorted({r.get("key") for r in body.get("data") or [] if r.get("type") == CT_TYPE
                   and r.get("key")})
    if not keys:
        raise NoCT("the register names no solar-ct row")
    return keys


def derive_ct(stores: 'Stores', key: str, reads: typing.Any = None, write: bool = True) -> tuple[list[dict[str, typing.Any]], str]:
    """Every missing day of one CT, written in order. Returns (rows written, a sentence)."""
    reads = reads if reads is not None else []
    ct = ct_of(key)
    newest = _one(stores.history, {"key": key, "order": "-as_of", "limit": 1}, reads)
    if newest is None:
        return [], f"{ct}: no history row — nothing to derive"
    last_day = local_date(newest["as_of"], newest["tz"]) - datetime.timedelta(days=1)
    prev = _one(stores.days, {"ct": ct, "order": "-day", "limit": 1}, reads)
    if prev is not None:
        day = datetime.date.fromisoformat(str(prev["day"])[:10]) + datetime.timedelta(days=1)
        start = {"at": prev["read_end_at"], "tz": prev["tz"],
                 "dlvd": _num(prev["delivered_counter_end"]),
                 "rcvd": _num(prev["received_counter_end"])}
    else:
        oldest = _one(stores.history, {"key": key, "order": "as_of", "limit": 1}, reads)
        vals = _values(oldest)
        day = local_date(oldest["as_of"], oldest["tz"])
        start = {"at": oldest["as_of"], "tz": oldest["tz"],
                 "dlvd": _num(vals.get(FIELDS_DLVD)), "rcvd": _num(vals.get(FIELDS_RCVD))}
    written, skipped = [], []
    while day <= last_day:
        bound = midnight_after(day, start["tz"])
        end = _one(stores.history, {"key": key, "to.as_of": bound.isoformat(),
                                    "order": "-as_of", "limit": 1}, reads)
        if end is not None and end.get("tz") != start["tz"]:
            # A TRANSITION NIGHT: the bound recomputed under the end row's tz, read once more.
            bound = midnight_after(day, end["tz"])
            end = _one(stores.history, {"key": key, "to.as_of": bound.isoformat(),
                                        "order": "-as_of", "limit": 1}, reads)
        if end is None or instant(end["as_of"]) <= instant(start["at"]):
            skipped.append(day.isoformat())
            day += datetime.timedelta(days=1)
            continue
        vals = _values(end)
        dlvd, rcvd = _num(vals[FIELDS_DLVD]), _num(vals[FIELDS_RCVD])
        row = {"day": day.isoformat(), "ct": ct,
               "delivered_wh": dlvd - start["dlvd"],
               "received_wh": rcvd - start["rcvd"],
               "delivered_counter_start": start["dlvd"],
               "delivered_counter_end": dlvd,
               "received_counter_start": start["rcvd"],
               "received_counter_end": rcvd,
               "read_start_at": instant(start["at"]).isoformat(),
               "read_end_at": instant(end["as_of"]).isoformat(),
               "tz": end["tz"], "source": SOURCE}
        if write:
            stores.days.put_day(row)
        written.append(row)
        start = {"at": end["as_of"], "tz": end["tz"], "dlvd": dlvd, "rcvd": rcvd}
        day += datetime.timedelta(days=1)
    said = f"{ct}: {len(written)} day row(s) written"
    if skipped:
        said += f"; no end row past the start for {', '.join(skipped)}"
    return written, said
