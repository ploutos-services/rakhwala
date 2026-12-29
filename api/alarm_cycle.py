"""The alarm portal's part of a cycle: its one confirmation read, its stream's bound, its subscriptions, and the events it pushes."""
import time
import typing

import exchanges
import reaches as _reaches

if typing.TYPE_CHECKING:
    import reaches



def _alarm_cycle(reach: 'reaches.Reach', devs: list[dict[str, typing.Any]], drivers: dict[str, dict[str, typing.Any]]) -> None:
    """cloud:alarm.com: the held controller's one `async_update()`, the stream past its bound
    closed and reopened, the partition, the watched sensor and the doors subscribed."""
    import calls
    import seam
    import sessions
    route_dev = [(d, r) for d in devs for r in d.get("routes") or []
                 if r.get("reach") == reach.key and drivers.get(r.get("driver"), {}).get("wire")
                 == "adc"]
    d0, r0 = route_dev[0]
    values = calls._wire_values(drivers[r0["driver"]], d0, r0)
    with reach.lock:
        handle = reach.held_session(sessions.SIGN_IN["adc"], dict(values, mint=exchanges.mint_inputs()))
    if handle.expired():
        # The keep-alive task ended: one unanswered cycle; the next session restarts it.
        reach.drop_session()
        raise seam.wire_kind("adc").WireError("the keep-alive task ended")
    by_name = {}
    for d, r in route_dev:
        kind = ("partition" if d.get("type") == "alarm-partition" else
                "sensor" if d.get("type") == "sensor" else "door")
        by_name[(kind, r.get("gateway_id"))] = (d["key"], r["driver"])
    handle.event_sink = lambda dev: _alarm_event(reach, handle, dev, by_name)
    # THE CONFIRMATION READ IS ONE EXCHANGE, under the reach's lock like any other.
    reach.exchange(lambda: handle.run(handle.owner.update()))
    if not handle.owner.subscribed:
        handle.call(handle.owner.subscribe,
                    {"sensor": [n for (k, n) in by_name if k == "sensor"],
                     "door": [n for (k, n) in by_name if k == "door"]})
    handle.run(handle.owner.bound_stream())
    reach.stream = {"reopens": handle.owner.stream_reopens, "mints": handle.owner.mints,
                    "mint_error": handle.owner.mint_error,
                    "subscribed": list(handle.owner.subscribed)}


def _alarm_event(reach: 'reaches.Reach', handle: typing.Any, device: typing.Any, by_name: typing.Any) -> None:
    """A pushed event stamps the key it changes."""
    devs = handle.owner.controller.devices
    if device in devs.partitions.values():
        kind, name = "partition", None
    elif device in devs.garage_doors.values():
        kind, name = "door", device.name
    else:
        kind, name = "sensor", device.name
    hit = next((v for (k, n), v in by_name.items() if k == kind and (name is None or n == name)),
               None)
    if hit is None:
        return
    reach.readings[hit] = {"at": time.time(), "as_of": _reaches.now_iso(),
                           "state": {"state": device.state.name if device.state is not None
                                     else None},
                           "error": None, "event": True}
    reach.last_answered[hit[0]] = time.time()
