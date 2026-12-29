"""A house's local clock: the machine's UTC clock in the house's zone.

All machines are on the same clock. A rule with a local window takes its
home's zone from `homes.json` and converts the machine's clock with `zoneinfo`, so a
daylight-saving day is 23 or 25 hours and no device's reading is leaned on. The zone data is the
`tzdata` package (api/requirements.txt), never the ground's own zone files.
"""
import datetime

import fault_log

logger = fault_log.logger


def local(now: datetime.datetime, zone: datetime.tzinfo | str) -> tuple[datetime.datetime | None, str | None]:
    """(local datetime, None) for the UTC instant `now` in `zone`, or (None, why) where the zone
    does not load. `zone` is a name, or a tzinfo the suite hands in."""
    if isinstance(zone, datetime.tzinfo):
        return now.astimezone(zone), None
    try:
        import zoneinfo
        tz = zoneinfo.ZoneInfo(str(zone))
    except Exception as e:
        logger.exception("clock: local")
        return None, f"the zone {zone!r} does not load: {type(e).__name__}: {e}"
    return now.astimezone(tz), None
