"""`rakhwala.py sweep`: every device on the home's networks, saved to the store."""
import argparse
import contextlib
import fcntl
import ipaddress
import json
import os
import re
import socket
import subprocess
import sys
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

import estate_publish

from commands.found import Row
from sweep_feed import fetch_leases, load_oui, merge, mikrotik_env

DOC = """Network discovery for the house LANs.

Sweeps EVERY network this box is attached to -- there is no list of subnets to keep and
nothing to configure. Each site has two: the house network (wifi) and the server network
(ethernet), and a box sits on both. Whatever `ip addr` shows, it sweeps.

Nothing keys off an interface NAME. Interfaces are renamed, so a name
is not something code may depend on; only addresses are.

Produces the MAC feed: one row per MAC ever seen, carrying its name, its current/last IP, the
network it answered on, and last_seen, saved to ha_sweep_mac. Rows are never
deleted -- a device that stops answering keeps its name and its last_seen goes stale, which is
the whole point.

    rakhwala.py sweep            sweep every attached network, publish to the store
    rakhwala.py sweep --dry-run  sweep and print this run's sightings; no store
    rakhwala.py sweep --check    report prerequisites by name and exit

Built to run unattended on a daily schedule. Every site contributes to ONE feed from
different grounds -- ARP is layer 2, so a box only ever sees the segments it is on -- so the
publish gets the one list of all homes, merges onto it, and saves the MACs it saw as this
home's own rows; another home's run cannot be in its way (publish_sweep_to_store). The sweep touches
no git.

Contract:
  - Reads: the local ARP table after a ping sweep of each attached network, and the site
    router's DHCP lease table over its REST door (read-only). Nothing else on the network
    is touched; no port is probed.
  - Writes: ha_sweep_mac (this house's rows of the MACs it saw) and ha_sweep_lease
    (this site's rows replaced, the other site's kept). Merge is additive per MAC. An
    existing name is never overwritten by a weaker one (a resolved name beats a bare vendor
    string). This site's leases are a snapshot, because the router is the authority and a
    stale row is a lie. No file is written.
  - A MAC absent from this sweep keeps every field from its last sighting untouched.
  - One sweep at a time per clone (flock); a second run exits rather than queues.
  - The router door is handed in (MIKROTIK_<SITE>_URL / _USER / _PASSWORD). Unset in a
    publishing run is a named exit BEFORE sweeping — same rule as SWEEP_SITE. A router that
    answers the config but not the wire degrades loudly: the MAC feed still publishes, this
    site's lease rows are left as they were, and the failure is printed by name."""

# NO FILE IS WRITTEN. The names file and its need are gone: the sweep merges onto the store's
# own rows, and a person's name is a PATCH on that row.

# WHICH SITE THIS BOX IS AT IS HANDED IN, NEVER WORKED OUT.
#
# An application must not know its environment. A box is physically at one site; which one is a
# deployment fact, and whoever deploys it knows.
#
# NO DEFAULT AND NO FALLBACK. Guessing the site from an address range would keep working
# after a renumber and mislabel every row it wrote -- silently, into an append-only feed
# where a wrong label is permanent. Unset is a loud failure named by `--check`.
SITE_ENV = "SWEEP_SITE"
# It is passed inline for each run by whatever starts the sweep, and is not a value of the
# environment file: one environment can span several homes, so one stored value would be wrong
# on some of them, silently. So it is read by a name handed over (`told`), which `rakhwala.py env` does not declare.

# Interface-name prefixes that are never a house network: containers, tunnels, virtual pairs.
NOT_A_LAN = ("lo", "docker", "veth", "br-", "tailscale", "wg", "tun", "tap", "virbr", "ovpn")


def local_networks() -> dict[str, str]:
    """Every network this box is attached to and can therefore ARP. Sweep all of them.

    ARP is layer 2, so a box only ever sees the segments it is physically on -- which is
    exactly what `ip addr` lists. Nothing is hardcoded and nothing is refused: whatever is
    there gets swept. Skipped only: loopback, container and tunnel interfaces (no house
    devices live there), and anything bigger than /22, which is a scan not a sweep.
    """
    out = subprocess.run(
        ["ip", "-4", "-o", "addr", "show"], capture_output=True, text=True, check=True
    ).stdout
    nets = {}
    for line in out.splitlines():
        m = re.match(r"\d+:\s+(\S+)\s+inet\s+(\d+\.\d+\.\d+\.\d+)/(\d+)", line)
        if not m:
            continue
        iface, ip, prefix = m.group(1), m.group(2), int(m.group(3))
        if iface.startswith(NOT_A_LAN) or prefix < 22:
            continue
        addr = ipaddress.ip_address(ip)
        if not addr.is_private:
            continue
        nets[str(ipaddress.ip_network(f"{ip}/{prefix}", strict=False))] = ip
    return nets


def told(name: str = SITE_ENV) -> str:
    """What this run was told, or nothing."""
    return (os.environ.get(name) or "").strip()


def site() -> str:
    """The site label for every row this run writes. Handed in, never inferred.

    A box is at one site, so every network it can ARP is at that site -- there is no
    per-network answer to give and never was.
    """
    value = told()
    if not value:
        sys.exit(
            f"{SITE_ENV} is not set. Which site this box is at is a deployment fact and "
            f"this program does not work it out -- set it where the job is defined. "
            f"Declared in service.json; see --check."
        )
    return value


def ping_sweep(cidr: str) -> None:
    """Populate the ARP table. Every host in the /24, one ping, 1s timeout."""
    hosts = [str(h) for h in ipaddress.ip_network(cidr).hosts()]
    with ThreadPoolExecutor(max_workers=128) as pool:
        list(pool.map(
            lambda ip: subprocess.run(
                ["ping", "-c1", "-W1", ip],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
            ),
            hosts,
        ))


def arp_table(cidr: str) -> dict[str, str]:
    """MAC -> IP for everything in cidr that the kernel currently has a lladdr for."""
    net = ipaddress.ip_network(cidr)
    out = subprocess.run(["ip", "neigh", "show"], capture_output=True, text=True, check=True).stdout
    seen = {}
    for line in out.splitlines():
        m = re.match(r"(\S+)\s+dev\s+\S+\s+lladdr\s+(\S+)\s+(\S+)", line)
        if not m:
            continue
        ip, mac, state = m.group(1), m.group(2).upper(), m.group(3)
        if state == "FAILED":
            continue
        try:
            if ipaddress.ip_address(ip) not in net:
                continue
        except ValueError:
            continue   # a neighbour whose address is no address is no device
        seen[mac] = ip
    return seen


def rdns(ip: str) -> str | None:
    try:
        return socket.gethostbyaddr(ip)[0]
    except (OSError, socket.herror):   # an address without a name
        return None


@contextlib.contextmanager
def single_run() -> Iterator[None]:
    """One sweep at a time per clone. A second run exits rather than queues. The lock is on this
    file, opened for reading: the account that sweeps may not write where the code is."""
    with open(__file__) as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:   # it ends and says so
            sys.exit("another sweep is running in this clone — exiting")
        yield                 # closing the file lets go of the lock


def run(argv: list[str]) -> None:
    ap = argparse.ArgumentParser(prog="rakhwala.py sweep", description=DOC,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true",
                    help="sweep and print this run's sightings; read and write no store")
    ap.add_argument("--check", action="store_true",
                    help="report own prerequisites by name and exit")
    args = ap.parse_args(argv)

    if args.check:
        from commands import sweep_check
        sys.exit(sweep_check.check())

    sync = not args.dry_run
    networks = local_networks()
    if not networks:
        sys.exit("this box is on no sweepable network")
    label = site()

    with single_run():
        if sync:
            refuse_without_router(label)
        now = datetime.now(UTC).replace(microsecond=0).isoformat()
        live, seen_on = {}, {}
        for cidr, own_ip in networks.items():
            print(f"sweeping {cidr} from {own_ip} ...", file=sys.stderr)
            ping_sweep(cidr)
            found = arp_table(cidr)
            print(f"  {len(found)} devices answered", file=sys.stderr)
            live.update(found)
            seen_on.update({mac: cidr for mac in found})
        print(f"{len(live)} devices across {len(networks)} networks", file=sys.stderr)

        oui = load_oui()
        with ThreadPoolExecutor(max_workers=32) as pool:
            hostnames = dict(zip(live, pool.map(rdns, live.values())))

        if args.dry_run:
            json.dump(merge(label, live, seen_on, hostnames, now, oui), sys.stdout, indent=1)
            print()
            return

        # Config was verified before the sweep; a failure here is the wire. Loud, named,
        # and NOT fatal: the ARP half still publishes, and this site's lease rows in the
        # store stay as the last run that reached the router left them.
        leases, why = fetch_leases(label)
        if leases is None:
            print(f"LEASE PULL FAILED — this site's lease rows in the store are left as they were: {why}", file=sys.stderr)
        else:
            print(f"{len(leases)} leases from the router", file=sys.stderr)

        # THE STORE IS THE PUBLISH PATH; publish_sweep_to_store reads back what it wrote.
        publish_to_store(label, live, seen_on, hostnames, now, oui, leases)


def refuse_without_router(label: str) -> None:
    """The lease door's CONFIG is checked before any work, same rule as SWEEP_SITE: a publishing run with the router
    door unset would quietly re-create the snapshots nothing writes. A WIRE failure later does not stop the run: that is
    fetch_leases()'s split, handled where it is called."""
    _, missing, _via = mikrotik_env(label)
    if missing:
        sys.exit(
            f"{', '.join(missing)} not set — the site router's lease pull is part "
            "of a publishing sweep. Set them where the job is defined, "
            "or run --dry-run for an "
            "ARP-only local sweep that publishes nothing."
        )


def publish_to_store(site: str, live: dict[str, str], seen_on: dict[str, str], hostnames: dict[str, str | None],
                     now: str, oui: dict[str, str], leases: list[Row] | None = None) -> list[Row]:
    """The sweep's publish half. The merge is handed in closed over THIS run's sightings, because the caller is the only
    thing that knows them."""
    return publish_sweep_to_store(
        site, live,
        lambda current: merge(site, live, seen_on, hostnames, now, oui,
                              feed_rows=current),
        leases=leases,
        echo=lambda m: print(m, file=sys.stderr))


def publish_sweep_to_store(site: str, live: dict[str, str], merge_rows: Callable[[list[Row]], list[Row]],
                           leases: list[Row] | None = None, echo: Callable[[str], object] = print) -> list[Row]:
    """Save this house's scan: the MACs it saw, and its leases as all there are (design
    rakhwala-khajana, section 5).

    AT MODULE SCOPE SO IT CAN BE DRILLED: discovery needs the router doors, which no development box
    reaches, so without this the publish half would run for the first time on a ground.

    `merge_rows(current)` is cmd_sweep's own merge, closed over this run's sightings. It starts from
    the one list of all homes, so a MAC first seen in another home keeps its name, its vendor
    and its first sighting. Only the MACs seen by this run are saved, as this house's own rows: the
    other house's are neither changed nor in the way, whenever it scans.

    NO FALLBACK TO A FILE. A store that does not answer raises by name: "the store is unreachable"
    and "the sweep found nothing" must never render the same.
    """
    rows = [r for r in merge_rows(estate_publish.scanned()) if r["mac"] in live]
    got = estate_publish.save_scan(site, rows, leases)
    for name, entry in got.items():
        echo(f"{name}: {site} written {entry['written']} retired {entry['retired']}"
             f" -> {estate_publish.TABLES[name]}")
    return rows
