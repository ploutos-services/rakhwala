#!/usr/bin/env python3
"""rakhwala — ONE program for every home-automation task in a home.

The application has two natures: the SERVICE that answers (api/ — the register, the catalog, and
/v1/act, the one command door) and the WORKER that acts on a schedule (this file). A guard that only
answers questions is not guarding anything.

One script per OWNER. Two owners in one file share a deploy and a blast radius, and a mistake in a
thermostat must not take out UPS alerting.

There is ONE atom with one entrypoint per task: the next automation costs a subcommand and a schedule
line, with no new deployment.

**THE COMMAND TABLE AT THE BOTTOM OF THIS FILE IS THE LIST — never this docstring.** A prose list of
subcommands at the top of a file is a second copy of `COMMANDS`, and a second copy goes stale.
`tests-entrypoints.py` holds the lists that must agree — COMMANDS and the manifest's declared
entrypoints — so a subcommand that comes or goes breaks a test instead of a reader.

Each program sits inside its own function, so its private names cannot collide with another's and its
imports stay inside the subcommand that needs them. The dispatcher hands each one its own arguments
(`parse_args(argv)`), and each program's help text is a local `DOC` (inside a function, `__doc__`
resolves to THIS docstring rather than the section's).

EVERY SUBCOMMAND ANSWERS --check BY NAME. It is the whole self-diagnosis contract for a non-HTTP
atom; sharing a file must not merge the checks. `rakhwala.py solar-day --check` and
`rakhwala.py ups --check` each report their own prerequisites.

Environment is handed in, never inferred, and there are no defaults — see each subcommand's own
--check for the variables it needs by name.
"""
import sys

# Only what the DISPATCHER itself needs. Every subcommand still imports its own inside
# its function — this file is one program per subcommand by design, and hoisting their
# imports here would make a broken dependency in one break all eleven.
import json
import logging
import os
import platform
import re
import time


DOC_MAIN = __doc__

# ── NOTHING THIS PROCESS WRITES MAY CARRY A CREDENTIAL, INCLUDING WHAT A LIBRARY WROTE ───────
#
# A vendor library can log a credential: a websocket client logs a connection error with the
# exception, aiohttp's ConnectionTimeoutError names the host it could not reach, and for alarm.com
# that is a wss:// URL carrying the SESSION AUTH TOKEN as a query parameter. So a credential reaches
# the journal, readable by anything that reads logs, written by a library nobody here controls.
#
# THE GUARD IS AT THE PROCESS'S OUTPUT AND NOT AT THE CALL SITES, deliberately. The rule is "never a
# value", and this file obeys it everywhere it formats anything itself — a leak comes in through an
# EXCEPTION MESSAGE, which means the call sites that matter are the ones nobody has written yet, plus
# every `print(f"... {e}")` in the subcommands, plus whatever the next library decides to log. A list
# of those is a list that goes stale; a filter on the two file objects everything ends up in does
# not.
#
# It redacts the VALUE and keeps the KEY, so a reader still sees that an auth parameter was
# there — `auth=<redacted>` is evidence, `<redacted>` alone is a mystery.
SECRET_QUERY_KEYS = ("auth", "token", "access_token", "refresh_token", "id_token", "code",
                     "password", "passwd", "secret", "sig", "signature", "apikey",
                     "api_key", "access_key", "session", "cookie")

# TWO DELIBERATE NARROWINGS, and the test's negative control is what found both.
#
# `key` IS NOT IN THE LIST. This application prints `key=mac:aa:bb:cc:dd:ee` and
# `key=shade:12` all day — the register's own identifier, which is the opposite of a secret:
# it is what a person types to address a device. Redacting it would empty the most useful
# field in the output and teach every reader that the word means nothing. `apikey`,
# `api_key` and `access_key` are in, because those are never an identifier.
#
# SIXTEEN CHARACTERS, not eight. `code=200` is an HTTP status this file prints constantly and
# an eight-character floor redacted things like it; a real credential in a query string is
# long — the token found in the journal was about 700. A guard that redacts ordinary output
# is worse than the leak, because then nobody reads the output at all.
_SECRET_MIN = 16
_SECRET_QUERY = re.compile(
    r"\b(" + "|".join(SECRET_QUERY_KEYS) + r")=([^\s&'\"<>)\]]{" + str(_SECRET_MIN) + r",})",
    re.IGNORECASE)


def redact_secrets(text):
    """A query string's secret VALUES replaced, its keys kept. Never raises on odd input."""
    if not text:
        return text
    try:
        return _SECRET_QUERY.sub(lambda m: f"{m.group(1)}=<redacted>", text)
    except Exception:                                                  # noqa: BLE001
        # A guard that can throw is a guard that takes the output with it.
        return text


class _RedactingWriter:
    """A file object that redacts on the way out, delegating everything else.

    Wraps stdout and stderr rather than subclassing TextIOWrapper: the attributes anything
    downstream asks for (encoding, isatty, fileno, buffer) are the real ones, so a library
    that inspects the stream sees what it expects.
    """

    def __init__(self, wrapped):
        self._wrapped = wrapped

    def write(self, text):
        return self._wrapped.write(redact_secrets(text))

    def writelines(self, lines):
        for line in lines:
            self.write(line)

    def __getattr__(self, name):
        return getattr(self._wrapped, name)


class _CollapseRepeats:
    """A logging filter: the same message, again, within the window, is counted not printed.

    WHY: the alarm.com library logs `Unexpected WebSocket error` with the whole
    aiohttp traceback attached every time its push server drops the socket — which it does
    about every five minutes, by design. A traceback is worth exactly one printing: the second
    one tells a reader nothing and the hundredth hides the line that matters.

    The first occurrence prints IN FULL, with its traceback. Repeats are counted, and the
    next one after the window says how many were suppressed. Nothing is ever dropped without
    being counted — a silent filter would be the fails-open shape all over again.
    """

    def __init__(self, seconds=3600):
        self.seconds = seconds
        self._seen = {}

    def filter(self, record):
        key = (record.name, record.levelno, str(record.msg)[:200])
        now = time.time()
        first_at, n = self._seen.get(key, (0.0, 0))
        if now - first_at >= self.seconds:
            self._seen[key] = (now, 0)
            if n:
                record.msg = f"{record.msg}   [{n} identical message(s) suppressed since]"
                record.args = ()
            return True
        self._seen[key] = (first_at, n + 1)
        return False


def quiet_repeats(seconds=3600):
    """Install the collapse filter on the root logger. Idempotent."""
    root = logging.getLogger()
    if not any(isinstance(f, _CollapseRepeats) for f in root.filters):
        root.addFilter(_CollapseRepeats(seconds))
    # A filter on the LOGGER does not reach records made by child loggers, so it goes on the
    # handlers too — and if nothing is configured, one handler is installed to carry it
    # rather than leaving lastResort (which no filter can reach) to print everything.
    if not root.handlers:
        root.addHandler(logging.StreamHandler())
    for h in root.handlers:
        if not any(isinstance(f, _CollapseRepeats) for f in h.filters):
            h.addFilter(_CollapseRepeats(seconds))


def guard_output():
    """Install the redactor on this process's stdout and stderr. Idempotent."""
    if not isinstance(sys.stdout, _RedactingWriter):
        sys.stdout = _RedactingWriter(sys.stdout)
    if not isinstance(sys.stderr, _RedactingWriter):
        sys.stderr = _RedactingWriter(sys.stderr)

def _credential_row(name, hint):
    """One check row for a credential need, judged by ownership.

    A check reports a missing input whose need carries a `reach` this instance does not own as
    `not-owned`, GREEN, by name, in every world: the render withholds a reach's credentials where
    placement does not own it, so its absence there is the design working. A need whose reach is
    owned, or that carries none, is graded as before — set, or not set with the hint.
    """
    import json as _j
    reach = None
    try:
        here = os.path.dirname(os.path.abspath(__file__))
        for r in _j.loads(open(os.path.join(here, "service.json")).read()).get("requires", []):
            if r.get("key") == name:
                reach = r.get("reach")
    except (OSError, ValueError):
        reach = None
    if reach:
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "api"))
        import ownership
        ownership.reset()
        if not ownership.owns(reach):
            return (f"env:{name}", True,
                    f"not-owned — {reach} is not this instance's reach, so its credential is "
                    f"not rendered here")
    ok = bool(os.environ.get(name))
    return (f"env:{name}", ok, "set" if ok else f"not set — {hint}")


def cmd_solar_day(argv):
    DOC = """One solar_day row per CT per day, derived from history.

    rakhwala.py solar-day           derive and write every missing day of every CT
    rakhwala.py solar-day --check   prerequisites and each CT's position, by name

A DERIVATION, READING NO DEVICE. The CTs are the register's `solar-ct` rows. Per CT, now is
its newest history row; a run derives every day after the CT's newest day row up to the day
before that row's local date, in order, and takes no day argument. The minute series it reads
is written by the owner's refresh loop for the solar gateway's reach (history); api/solar_day.py says how
a day is cut.

Exit codes: 0 every CT derived; 2 a need is not set; 3 the store did not answer."""
    import argparse
    import datetime
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "api"))
    import ledger
    import solar_day

    # EACH NEED READ BY ITS LITERAL NAME (an indirect read is invisible to the env emitter).
    needs = (("KHAJANA_KEY_JOBS", os.environ.get("KHAJANA_KEY_JOBS")),   # pragma: allowlist secret
             ("KHAJANA_URL", os.environ.get("KHAJANA_URL")))
    ap = argparse.ArgumentParser(description=DOC,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args(argv)
    missing = [n for n, v in needs if not v]
    stores = solar_day.Stores()

    if a.check:
        bad = []
        for n, v in needs:
            print("%-4s env:%s" % ("ok" if v else "FAIL", n))
            if not v:
                bad.append("env:" + n)
        if missing:
            print("\nstatus: degraded  missing: %s" % bad)
            sys.exit(1)
        try:
            keys = solar_day.cts(stores)
            print("ok   register:solar-ct  %d CT row(s): %s" % (len(keys), ", ".join(keys)))
        except (solar_day.NoCT, ledger.StoreUnavailable) as e:
            print("FAIL register:solar-ct  %s" % e)
            print("\nstatus: degraded  missing: ['register:solar-ct']")
            sys.exit(1)
        for key in keys:
            ct = solar_day.ct_of(key)
            try:
                newest = solar_day._one(stores.history, {"key": key, "order": "-as_of",
                                                         "limit": 1}, [])
                prev = solar_day._one(stores.days, {"ct": ct, "order": "-day", "limit": 1}, [])
            except ledger.StoreUnavailable as e:
                print("FAIL ct:%-18s %s" % (ct, e))
                bad.append("ct:" + ct)
                continue
            if newest is None:
                print("ok   ct:%-18s no history row yet — nothing to derive" % ct)
                continue
            through = solar_day.local_date(newest["as_of"], newest["tz"])
            print("ok   ct:%-18s newest history %s (%s); %s" % (
                ct, newest["as_of"], newest["tz"],
                "newest day row %s" % str(prev["day"])[:10] if prev is not None else
                "no day row — the first span starts at its oldest history row"))
            print("     ct:%-18s a run derives through %s"
                  % (ct, (through - datetime.timedelta(days=1)).isoformat()))
        print("\nstatus: %s" % ("ok" if not bad else "degraded  missing: %s" % bad))
        sys.exit(1 if bad else 0)

    if missing:
        print("not configured: %s — declared in service.json, placed per ground; no defaults"
              % ", ".join(missing), file=sys.stderr)
        sys.exit(2)
    try:
        keys = solar_day.cts(stores)
    except solar_day.NoCT as e:
        print("not configured: %s" % e, file=sys.stderr)
        sys.exit(2)
    except ledger.StoreUnavailable as e:
        print("inconclusive: %s" % e, file=sys.stderr)
        sys.exit(3)
    failed = []
    for key in keys:
        try:
            _rows, said = solar_day.derive_ct(stores, key)
            print(said)
        except ledger.StoreUnavailable as e:
            print("inconclusive: %s: %s" % (solar_day.ct_of(key), e), file=sys.stderr)
            failed.append(key)
    sys.exit(3 if failed else 0)


# ==========================================================================
def cmd_arrive(argv):
    """The arrival rule — logic/arrive.py; this subcommand parses argv and
    calls it."""
    from logic import arrive
    sys.exit(arrive.run(argv))


def cmd_sweep(argv):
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

    import argparse
    import contextlib
    import csv
    import fcntl
    import ipaddress
    import json
    import os
    import re
    import socket
    import subprocess
    import sys
    from concurrent.futures import ThreadPoolExecutor
    from datetime import datetime, timezone

    # NO FILE IS READ OR WRITTEN but the lock. The names file and its
    # need are gone: the sweep merges onto the store's own rows, and a person's name is a
    # PATCH on that row. The clone's root holds the one-run lock.
    REPO = os.path.dirname(os.path.abspath(__file__))
    OUI_CSV = "/usr/share/ieee-data/oui.csv"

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
    # on some of them, silently.

    # Interface-name prefixes that are never a house network: containers, tunnels, virtual pairs.
    NOT_A_LAN = ("lo", "docker", "veth", "br-", "tailscale", "wg", "tun", "tap", "virbr", "ovpn")


    def local_networks():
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


    # PER SITE, SUFFIXED. One environment can span several homes, so an unsuffixed name has exactly
    # one slot for a value that must differ per home. Binding one router to it points every other
    # home's sweep at the wrong house, silently, into an append-only feed.
    LEASES_KEYS = ("URL", "USER", "PASSWORD")

    def leases_env_names(site_label):
        """The three env names for THIS site. A new site needs no code change, only its job's
        SWEEP_SITE and six bound values."""
        return tuple(f"MIKROTIK_{site_label.upper()}_{k}" for k in LEASES_KEYS)

    # NAMED IN homes.json, under `router`: every real read goes through leases_env_names(), which
    # no scanner of literals sees, so the settings file is where env.json learns the six names.


    # Two shapes of environment are read. The suffixed names bind centrally and carry the site in the
    # name, so SUFFIXED WINS when present. The unsuffixed names serve an environment rendered for one
    # host, which has one slot per host and so gets its own home's router by construction.
    def mikrotik_env(site_label):
        """The site router's REST door — handed in, never worked out.

        Which router serves this site, and as whom, are deployment facts: each home's door differs
        and its credential lives in the secret store, so whatever schedules this run renders them.
        No default and no INFERENCE, for the same reason as SWEEP_SITE: a guess keeps working after
        a change and writes wrong rows.

        Returns (values-by-canonical-key, missing, via) where `via` names which renderer
        supplied them, because a value whose source is ambiguous is one nobody can check later.
        """
        names = leases_env_names(site_label)
        vals = {k: (os.environ.get(k) or "").strip() for k in names}
        if all(vals.values()):
            return vals, [], "suffixed"
        bare = {f"MIKROTIK_{k}": (os.environ.get(f"MIKROTIK_{k}") or "").strip()
                for k in LEASES_KEYS}
        if all(bare.values()):
            # Mapped onto the suffixed keys so every caller downstream sees one shape.
            return ({n: bare[f"MIKROTIK_{k}"] for n, k in zip(names, LEASES_KEYS)}, [],
                    "unsuffixed")
        # NEITHER IS WHOLE. Report the SUFFIXED names as missing — they are the ones an
        # operator can bind centrally, and naming the fallback here would send somebody to
        # place a value in the renderer that is already correct wherever it runs.
        return vals, [k for k in names if not vals[k]], "neither"


    def fetch_leases(site_label):
        """GET the DHCP lease table from the site router; rows in the snapshot's shape.

        Returns (rows, None) or (None, why) — the caller decides whether a failure is fatal
        (config missing: yes, before any work) or degrades loudly (wire failure: the devices already seen are
        still saved, and that site's leases stay as they are, visibly old).
        """
        import base64
        import urllib.request

        u_name, user_name, pass_name = leases_env_names(site_label)
        vals, missing, _via = mikrotik_env(site_label)
        if missing:
            return None, "unset: " + ", ".join(missing)
        url = vals[u_name].rstrip("/") + "/rest/ip/dhcp-server/lease"
        req = urllib.request.Request(url)
        cred = base64.b64encode(
            f"{vals[user_name]}:{vals[pass_name]}".encode()).decode()
        req.add_header("Authorization", "Basic " + cred)
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                # A DHCP hostname is arbitrary bytes — a router can serve one that is not UTF-8.
                # Replace, never crash: a mangled
                # character in one name must not cost the whole snapshot.
                raw = json.loads(resp.read().decode("utf-8", "replace"))
        except Exception as exc:
            return None, f"{url}: {exc}"
        # A REPLACED BYTE IS MARKED, NOT LEFT TO LOOK LIKE A NAME. `replace`
        # above keeps the snapshot whole and substitutes U+FFFD for whatever the router
        # actually holds — which is right, because the MAC and the address are ASCII and are
        # what every consumer of this file uses. What is NOT right is letting the result sit
        # in the feed looking like a hostname somebody chose: "TV-\ufffd\ufffd" reads as a
        # name, and a reader cannot tell it from a device genuinely called that.
        #
        # So the row says so, by name, in the same act that decodes it. The alternative —
        # refusing the row — would cost the whole
        # site's sweep for one device's hostname, and the two fields anybody joins on are
        # undamaged.
        rows = []
        for entry in raw:
            host = entry.get("host-name", "")
            comment = entry.get("comment", "")
            row = {
                "address": entry.get("address", ""),
                "mac": entry.get("mac-address", ""),
                "hostname": host,
                "static": entry.get("dynamic", "true") != "true",
                "comment": comment,
            }
            damaged = [f for f, v in (("hostname", host), ("comment", comment))
                       if "\ufffd" in v]
            if damaged:
                row["undecodable"] = damaged
            rows.append(row)
        rows.sort(key=lambda r: tuple(int(o) for o in r["address"].split("."))
                  if r["address"].count(".") == 3 else (999, 0, 0, 0))
        return rows, None


    def site():
        """The site label for every row this run writes. Handed in, never inferred.

        A box is at one site, so every network it can ARP is at that site -- there is no
        per-network answer to give and never was.
        """
        value = (os.environ.get(SITE_ENV) or "").strip()
        if not value:
            sys.exit(
                f"{SITE_ENV} is not set. Which site this box is at is a deployment fact and "
                f"this program does not work it out -- set it where the job is defined. "
                f"Declared in service.json; see --check."
            )
        return value


    def ping_sweep(cidr):
        """Populate the ARP table. Every host in the /24, one ping, 1s timeout."""
        hosts = [str(h) for h in ipaddress.ip_network(cidr).hosts()]
        with ThreadPoolExecutor(max_workers=128) as pool:
            list(pool.map(
                lambda ip: subprocess.run(
                    ["ping", "-c1", "-W1", ip],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                ),
                hosts,
            ))


    def arp_table(cidr):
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
                continue
            seen[mac] = ip
        return seen


    # EVERY ONE OF THESE THREE USED TO RETURN {} AND SAY NOTHING. `--check` has
    # rows for the two files, but a scheduled run does not call `--check` — it calls these,
    # and an absent file was indistinguishable from an empty one and from a present one that
    # happened to name nothing this box can see. So the check named a prerequisite that the
    # run then declined to enforce, which is the fail-open shape this repo has now paid for
    # three times.
    #
    # They still return {} — a missing name table must not stop a sweep whose ARP half is
    # perfectly good. What changed is that the absence is SAID, on stderr, with the
    # consequence spelled out, so the run's own log names it. Degrade loudly, exactly as
    # fetch_leases() already does for the router wire.
    def _absent(canonical, path, consequence):
        print(f"DEGRADED — {canonical}: {path} is not on this box. {consequence} "
              f"(`rakhwala.py sweep --check` has a row for it.)", file=sys.stderr)


    def load_oui():
        if not os.path.exists(OUI_CSV):
            _absent("path:ieee-oui-db", OUI_CSV,
                    "No MAC prefix can be resolved to a manufacturer on this run; every "
                    "vendor this run would have written is left as whatever the feed "
                    "already holds.")
            return {}
        with open(OUI_CSV) as f:
            return {r["Assignment"].upper(): r["Organization Name"] for r in csv.DictReader(f)}


    def rdns(ip):
        try:
            return socket.gethostbyaddr(ip)[0]
        except (OSError, socket.herror):
            return None


    @contextlib.contextmanager
    def single_run():
        """One sweep at a time per clone. A second run exits rather than queues."""
        path = os.path.join(REPO, ".sweep.lock")
        lock = open(path, "w")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            lock.close()
            sys.exit("another sweep is running in this clone — exiting")
        try:
            yield
        finally:
            # Remove it, do not merely unlock it. Left behind it is an untracked
            # file in a git clone, and one `git add -A` from being committed -- which is exactly
            # happens. .gitignore is the belt.
            fcntl.flock(lock, fcntl.LOCK_UN)
            lock.close()
            try:
                os.unlink(path)
            except FileNotFoundError:
                pass


    def check():
        """Report our own prerequisites BY NAME.

        Never a bare 'degraded'. Each canonical id in service.json is answered here, and the
        probe runs inside this program because only this program knows what it needs.
        """
        results = []

        # SWEEP_SITE IS NOT A .env VALUE. Whatever starts the sweep passes it inline, so the real
        # run has it. `--check` run standalone does not, because it is measuring the environment file
        # and this value does not come from one.
        #
        # So this row does not fail when it is unset: asking for a stored binding would be the wrong
        # fix, since one value can then land on several homes and be wrong on some of them, silently,
        # into an append-only feed. A check that asks for the wrong fix is worse than a check that is
        # quiet.
        configured = (os.environ.get(SITE_ENV) or "").strip()
        results.append((
            f"env:{SITE_ENV}",
            True,
            f"{configured} (handed in)" if configured else
            "not set HERE, and that is expected: the job that runs the sweep derives it from "
            "the server it runs on and passes it inline, so a real run always has it. This row "
            "cannot see that and does not claim to — it is not a .env value, and must not "
            "become one (one binding, two grounds, one of them wrong).",
        ))

        nets = local_networks()
        results.append((
            "platform:site-lan-layer2",
            bool(nets),
            ", ".join(sorted(nets)) if nets else "this box is on no sweepable network",
        ))

        ok = os.path.exists(OUI_CSV)
        results.append(("path:ieee-oui-db", ok, OUI_CSV if ok else f"missing: {OUI_CSV}"))

        for canonical, binary in (("binary:iproute2", "ip"), ("binary:ping", "ping")):
            found = subprocess.run(["which", binary], capture_output=True, text=True).stdout.strip()
            results.append((canonical, bool(found), found or f"missing: {binary}"))

        # The router lease door. Presence of each env by name; the wire is
        # probed only when the config is whole, and the password is never echoed.
        # THE SITE DECIDES WHICH THREE NAMES ARE EVEN ASKED ABOUT. With no site handed in
        # there is nothing to check and saying one site is unset would be inventing a site — so
        # the row says that, by name, instead of reporting three absences that mean nothing.
        if configured:
            vals, missing, via = mikrotik_env(configured)
            for key in leases_env_names(configured):
                ok = key not in missing
                shown = ("set" if key.endswith("_PASSWORD") else vals[key]) if ok else \
                    f"{key} is not set — the site router's REST door is handed in"
                if ok and via.startswith("unsuffixed"):
                    # SAY WHICH NAME ANSWERED. Two renderers write this environment under two
                    # sets of names and both are legitimate on their own ground; a green row
                    # that does not say which one it read is a row nobody can check later.
                    shown += f"   [read from {via}, not from {key}]"
                results.append((f"env:{key}", ok, shown))
        else:
            # NOT EXERCISED IS NOT A FAILURE: reporting it as one makes this check permanently red on
            # every ground that is not a sweep site. A check that is red by construction teaches its
            # readers to ignore reds, which is the whole value of the instrument.
            #
            # So the row states the condition and passes. It cannot hide a real gap: when a
            # site IS handed in, the branch above asks for that site's three names BY NAME and
            # fails on each absence — which is the only ground where those names mean anything.
            results.append(("env:MIKROTIK_<SITE>_*", True,
                            "NOT EXERCISED — which three names apply depends on the site, and "
                            "no site is handed in here (see the SWEEP_SITE row above). On a "
                            "sweep ground the site arrives inline and each of its three names "
                            "is checked and failed individually."))
            # Still non-empty, so the wire probe below is SKIPPED rather than run against a
            # site nobody named. It is a control-flow flag, not a verdict — the row above is
            # the verdict, and the first cut of this change dropped this line and would have
            # raised NameError on exactly the grounds it was fixing.
            missing = ["(no site handed in)"]
        if not missing:
            rows, err = fetch_leases(configured)
            results.append(("platform:mikrotik-rest",
                            err is None,
                            f"{len(rows)} leases" if err is None else err))

        # The publish half — an unattended run is only as good as its ability to write the
        # store. Asked the way the publish asks it: a read of the feed it merges onto.
        try:
            sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "api"))
            import estate_publish
            held = estate_publish.read_rows(sets=["sweep_macs"]).get("sweep_macs")
            results.append(("store:sweep-macs", held is not None,
                            f"{len(held)} MAC(s) in ha_sweep_mac" if held is not None
                            else "the store answered without the sweep_macs set"))
        except Exception as e:   # named, never a traceback
            results.append(("store:sweep-macs", False, f"{type(e).__name__}: {str(e)[:240]}"))

        missing = [c for c, ok, _ in results if not ok]
        for canonical, ok, detail in results:
            print(f"{'ok  ' if ok else 'FAIL'}  {canonical:32} {detail}")
        print(f"\nstatus: {'ok' if not missing else 'degraded'}  missing: {missing}")

        # THE REASON HAS TO REACH SOMEBODY: a dispatcher may keep only its own line, and not this output.
        #
        # A verdict is rakhwala's own alerting path, the one `shades`, `ups` and `presence`
        # already use, and it does not depend on what a dispatcher chooses to journal. It
        # alerts on a CHANGE, so a run that stays broken says it once rather than nightly, and
        # the row names are in the message — which is the whole point.
        # ONLY WHERE THE VERDICT DIR IS ARMED, and that restraint is deliberate. An unarmed
        # verdict escalates a 0 to a 1 (see _verdict and main), so writing one unconditionally
        # would turn `sweep --check` red on every ground that holds no RAKHWALA_VERDICT_DIR —
        # including this box and CI. Making the dir a prerequisite of this entrypoint is a
        # separate decision with a deploy gate behind it; getting the REASON out where the
        # channel exists costs nothing and is the thing that was missing.
        if os.environ.get("RAKHWALA_VERDICT_DIR"):
            # `configured` is the site this check already read, through SITE_ENV. Reading
            # os.environ.get("SWEEP_SITE") here instead would make `rakhwala.py env` DECLARE
            # that variable — and it must never be declared: it is per RUN, not per ground,
            # and generate-env.py refuses to render a .env without a declared-required value.
            subject = f"sweep-{(configured or 'unsited').lower()}"
            if missing:
                _verdict(subject, "BAD",
                         "sweep --check is degraded and this job cannot publish: "
                         + "; ".join(f"{c} — {d}" for c, ok, d in results if not ok))
            else:
                _verdict(subject, "OK")
        return 0 if not missing else 1


    def merge(site, live, seen_on, hostnames, now, oui, feed_rows=None):
        """Fold this sweep's sightings into `feed_rows` — the MAC feed as the store holds it — and return the rows.

        `publish_sweep_to_store` hands in the one list of all homes. The merge only adds.

        `feed_rows=None` is the dry run, which reads no store: it merges onto nothing, so what
        it prints is this run's sightings and nothing older.
        """
        feed = {r["mac"]: dict(r) for r in (feed_rows or []) if r.get("mac")}

        for mac, ip in live.items():
            row = feed.setdefault(mac, {"mac": mac, "first_seen": now, "name": None})
            row["site"] = site
            row["ip"] = ip
            row["network"] = seen_on.get(mac)
            row["last_seen"] = now
            # A curated row carries first_seen=null and a `source` note saying it has
            # never been seen. The first sweep that finds it must retire both, or the row
            # contradicts itself forever.
            if not row.get("first_seen"):
                row["first_seen"] = now
            row.pop("source", None)
            # THE FALLBACK MUST NOT BE ABLE TO ERASE A FACT. This line read
            # `oui.get(...) or "locally-administered"`, so on a box with no /usr/share/
            # ieee-data/oui.csv the lookup table is empty, EVERY live row's vendor resolves
            # to the fallback, and a correct manufacturer written by a sweep from a box that
            # HAD the table is overwritten with a false one — silently, into a feed whose
            # whole rule is that a MAC never loses an attribute. A value invented from a
            # missing input is written where nobody looks again.
            #
            # Order: a live lookup wins (an OUI reassignment must reach the feed), then
            # whatever the row already carried, then the fallback. A genuinely
            # locally-administered MAC lands on the fallback on its first sweep and stays
            # there, which is the same answer as before.
            row["vendor"] = (oui.get(mac.replace(":", "")[:6])
                             or row.get("vendor")
                             or "locally-administered")
            host = hostnames.get(mac)
            if host:
                # The reverse DNS name this run saw: discovered, the sweep's, and not the
                # classifier's input.
                row["hostname"] = host
            # THE HELD NAME BEATS A NEW REVERSE DNS. A person's name is a PATCH on
            # this row; otherwise the name is the reverse DNS of the first sighting, carried
            # forward. A sweep never overwrites a name the row already holds.
            row["name"] = row.get("name") or host

        # Repair rows that were seen by an EARLIER sweep and still carry the curated row's
        # "never seen on a sweep" note. The note is provably false once last_seen exists, so it
        # goes. first_seen is left null rather than back-filled from last_seen: we know it has
        # been seen, we do not know when it was first seen, and inventing the earlier date
        # would be an inference stated as a fact.
        for row in feed.values():
            if row.get("last_seen") and "never seen" in (row.get("source") or ""):
                row.pop("source", None)

        return sorted(feed.values(), key=lambda r: (r.get("last_seen") or "", r["mac"]), reverse=True)


    def publish_to_store(site, live, seen_on, hostnames, now, oui, leases=None):
        """The sweep's publish half, at module scope so it can be drilled — see
        `publish_sweep_to_store`. The merge is handed in closed over THIS run's sightings,
        because the caller is the only thing that knows them."""
        return publish_sweep_to_store(
            site, live,
            lambda current: merge(site, live, seen_on, hostnames, now, oui,
                                  feed_rows=current),
            leases=leases,
            echo=lambda m: print(m, file=sys.stderr))


    def main(argv):
        ap = argparse.ArgumentParser()
        ap.add_argument("--dry-run", action="store_true",
                        help="sweep and print this run's sightings; read and write no store")
        ap.add_argument("--check", action="store_true",
                        help="report own prerequisites by name and exit")
        args = ap.parse_args(argv)

        if args.check:
            sys.exit(check())

        sync = not args.dry_run
        networks = local_networks()
        if not networks:
            sys.exit("this box is on no sweepable network")
        label = site()

        with single_run():
            if sync:
                # The lease door's CONFIG is checked before any work, same rule as SWEEP_SITE:
                # a publishing run with the router door unset would quietly re-create the
                # snapshots nothing writes. A WIRE failure later does not
                # stop the run — that is fetch_leases()'s split, handled below.
                _, missing, _via = mikrotik_env(label)
                if missing:
                    sys.exit(
                        f"{', '.join(missing)} not set — the site router's lease pull is part "
                        "of a publishing sweep. Set them where the job is defined, "
                        "or run --dry-run for an "
                        "ARP-only local sweep that publishes nothing."
                    )

            now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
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


    main(argv)


# THE ALERT AND ITS ALERT-LOG LINE LIVE IN logic/alert.py: the
# logic's one outbound call beside the door, imported here by every other subcommand that posts.
from logic import alert   # noqa: E402
from verdict import UNARMED as _VERDICT_UNARMED, verdict as _verdict   # noqa: E402


class _SkipComparison(Exception):
    """The row-for-row comparison could not be run, and that is not a failure.

    A named exception rather than a flag, so the branch that skips it cannot be confused
    with the branch that catches a real error — the two used to share one `except`.
    """


def _correction_name(c):
    """table.column for a single-column correction, table.[a, b, c] for a multi-column one.

    ONE PLACE, because the multi-column form was added in five printers and crashed in the
    two I did not change: `register --check` died on KeyError 'column' the first time it met
    a correction declared with `columns`. A shape that exists in two forms needs one reader,
    or every printer is a place the next form can crash.
    """
    if c.get("door") == "retire":
        return f"{c.get('table')}.(retire)"
    cols = c.get("columns")
    where = f"[{', '.join(sorted(cols))}]" if cols else c.get("column")
    return f"{c.get('table')}.{where}"


class _CheckTape:
    """A check's stdout, written through and kept, so its red lines can be said again last.

    THE RUN DOOR SERVES A CHECK'S LAST 8000 BYTES. Red reasons printed above many advice lines
    never reach the reply. A red block is a line starting
    `FAIL` and the indented lines under it; `red_blocks()` returns them in order, so the check
    repeats them directly above its verdict, where the tail keeps them.
    """

    def __init__(self, out):
        self._out, self._text = out, []

    def write(self, s):
        self._text.append(s)
        return self._out.write(s)

    def flush(self):
        self._out.flush()

    def red_blocks(self):
        red, inside = [], False
        for line in "".join(self._text).splitlines():
            if line.startswith("FAIL"):
                inside = True
            elif not line.startswith(" "):
                inside = False
            if inside:
                red.append(line)
        return red


def _cell_is_pending(problem, pending):
    """Is this row-for-row complaint about a cell a declared correction is going to change?

    Matched on the row ADDRESS and the COLUMN both, never on the address alone: a correction
    to one column of a row must not excuse a real mismatch in another column of the same row,
    which is how a narrow allowance becomes a blanket one.

    TWO ADDRESS SHAPES, because the tables have two. A `key` correction (ha_device,
    ha_estate_entry — the only two with a column of that name) is a string that appears in
    the complaint. A `match` correction is a tuple of natural-key VALUES, and those are
    compared against the row identity the compare printed — the "on row (...)" segment
    alone, never the whole line, so a value that happens to occur inside a notes column
    cannot excuse a cell nobody declared.
    """
    import re
    m = re.search(r"on row \((.*?)\):", problem)
    ident = m.group(1) if m else ""
    for key, col in pending:
        if not key or f".{col} differs" not in problem:
            continue
        if isinstance(key, tuple):
            if ident and all(str(v) in ident for v in key):
                return True
        elif key in problem:
            return True
    return False


def publish_sweep_to_store(site, live, merge_rows, leases=None, echo=print):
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
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "api"))
    import estate_publish
    rows = [r for r in merge_rows(estate_publish.scanned()) if r["mac"] in live]
    got = estate_publish.save_scan(site, rows, leases)
    for name, entry in got.items():
        echo(f"{name}: {site} written {entry['written']} retired {entry['retired']}"
             f" -> {estate_publish.TABLES[name]}")
    return rows


def cmd_ups(argv):
    """Both houses' UPS — the rule is logic/ups.py; this subcommand
    parses argv and calls it."""
    from logic import ups
    sys.exit(ups.run(argv))


def cmd_timed(argv):
    """One device on and off by the clock — the rule is logic/timed.py; this
    subcommand parses argv and calls it."""
    from logic import timed
    sys.exit(timed.run(argv))


def cmd_presence(argv):
    """The thermostats follow the alarm panel — the rule is logic/presence.py;
    this subcommand parses argv and calls it."""
    from logic import presence
    sys.exit(presence.run(argv))


def dark_reach_row(address, port, refused, answered):
    """(ok, inconclusive, detail) for a gateway that did not answer `api --check`'s probe: a
    device while `answered` other gateways answer from this ground (rc 3, never a rollback);
    this ground's network, and red, when none does."""
    if answered:
        return True, True, ("%s does NOT answer on tcp/%d (%s) — a device, not this ground: %d "
                            "other gateway(s) answer from here" % (address, port, refused,
                                                                   answered))
    return False, False, ("%s does NOT answer on tcp/%d (%s) — and no gateway answers from this "
                          "ground, so its network is at fault" % (address, port, refused))


def cmd_api(argv):
    """Prove a ground can RUN the service half — before anything starts on it.

    WHY THIS EXISTS. Every other nature of this atom has a `--check` that names its own
    prerequisites (the things a static manifest cannot see). The service half needs one too, so
    that what a correct ground for it looks like is something a ground can be checked against.

    It checks the four things that actually decide whether this ground works, and the
    third is the one nobody would guess from the manifest: THE REGISTER IS COMPOSED FROM
    LIVE GATEWAYS. A ground with every variable set and no route to the device LAN
    serves 503 on every device call. That is a placement constraint, so it has to be checkable,
    not remembered.

    It starts nothing and writes nothing. Run it on a candidate ground; a green run is
    the acceptance test for the deploy.
    """
    import argparse
    import json as _json
    import os
    import socket
    import sys

    ap = argparse.ArgumentParser(prog="rakhwala.py api",
                                 description="serve the API half in this process; --check "
                                             "proves a ground can")
    ap.add_argument("--check", action="store_true", help="report prerequisites BY NAME, exit 1 on any failure")
    ap.add_argument("--timeout", type=float, default=4.0, help="seconds per reachability probe")
    args = ap.parse_args(argv)
    here = os.path.dirname(os.path.abspath(__file__))
    if not args.check:
        # THE PROCESS IS THE SERVER: `rakhwala.py api` binds its own
        # loopback listener at RAKHWALA_API_BIND and runs the ASGI server in-process.
        sys.path.insert(0, os.path.join(here, "api"))
        import serve
        try:
            serve.run()
        except serve.NotConfigured as e:
            print(f"rakhwala api: {e}", file=sys.stderr)
            sys.exit(2)
        return

    # THE CHECK IS THE API'S PROCESS, SO IT HOLDS THE API'S KEY,
    # as main.py sets it for the server. Left False, the check asks for the jobs' key, which the api
    # is not handed.
    sys.path.insert(0, os.path.join(here, "api"))
    import register_publish
    register_publish.READ_ONLY = True

    rows = []
    inconclusive = []

    def row(name, ok, detail):
        rows.append((name, ok, detail))

    # ---- 1. the environment this entrypoint actually reads
    # THE LISTS ARE DERIVED, AND TYPED NOWHERE. REQUIRED_NAMES, WANTED_NAMES
    # and SHOWN were typed here because service.json once said nothing about WHICH entrypoint
    # needs a value. It says so now: every need the api reads carries `required_by: ["api"]`, and
    # every credential need carries the `reach` it serves. So:
    #
    #     required   a need naming `api` whose reach is this instance's own, or that has none
    #     not-owned  a need naming `api` whose reach this instance does not own — green, by name,
    #                in every world: the render withholds it here, by design
    #     wanted     a need naming `api` that the manifest declares `required: false`
    #     shown      the value is echoed only for a need whose KIND authenticates nothing — a
    #                secret reports as `set`, never as itself
    #
    # A need added to or taken from the manifest, or a reach added to or taken from the owned
    # set, changes these rows with no edit here.
    sys.path.insert(0, os.path.join(here, "api"))
    try:
        _needs = [r for r in _json.loads(open(os.path.join(here, "service.json")).read())
                  .get("requires", []) if r.get("key")]
    except (OSError, ValueError) as e:
        # NEVER A BARE EXCEPTION: a check whose job is to report what is
        # wrong reports this too, by name.
        _needs = []
        row("manifest:service.json", False,
            "cannot be read (%s) — the lists below are derived from it, so there are none"
            % e)
    import ownership as _own
    import start as _start
    _own.reset()
    _owned = _own.owned()
    if _owned is None:
        row("env:" + _own.OWNS_NEED, False, "NOT SET — " + (_own.error() or ""))
        _owned = frozenset()
    else:
        row("env:" + _own.OWNS_NEED, True,
            "%d reach(es) owned%s" % (len(_owned), (": " + ", ".join(sorted(_owned)))
                                      if _owned else " — this instance writes no device"))
    if _own.directory() is None and _own.error() and _own.DIRECTORY_NEED in (_own.error() or ""):
        row("env:" + _own.DIRECTORY_NEED, False, "NOT SET — " + _own.error())
    # THE OWNED SET AGAINST THE CREDENTIALS RENDERED: red before any gateway opens.
    for _p in _start.owned_against_rendered(_owned, os.environ, _needs):
        row("owned:" + _p.split()[1], False, _p)
    for r in _needs:
        if "api" not in (r.get("required_by") or []):
            continue
        name, hint = r["key"], (r.get("description") or "declared in service.json")[:150]
        value = os.environ.get(name, "")
        reach = r.get("reach")
        if reach and reach not in _owned:
            row("env:" + name, True, "not-owned — %s is not this instance's reach, so its "
                "credential is not rendered here" % reach)
            continue
        shown = r.get("kind") in ("config", "service", "path", "mount")
        if r.get("required") is False:
            row("env:" + name, True, ("not set (optional) — " + hint) if not value
                else (value[:48] if shown else "set"))
            continue
        row("env:" + name, bool(value), "NOT SET — " + hint if not value
            else (value[:48] if shown else "set"))

    # ---- 2. THE HOLDS' NUMBERS: ttl, budget, floor, period, requests per
    # period and a day, red by name over the ceiling or with a period at its floor. The lease
    # table is no longer read here: the lease note is read off the health body below.
    try:
        sys.path.insert(0, os.path.join(here, "api"))
        import actuator as _act_mod
        import estate_store as _es
        import front as _front
        import register_store as _rs
        _holds = [_rs._held, _es._held, _es._leases_held, _act_mod._held_doors]
        _owned_now = _own.owned() or frozenset()
        if not _owned_now:
            _holds += list(_front.holds())
        for _h in _holds:
            _n = _h.numbers()
            _red = _h.problems()
            row("hold:" + _h.name, not _red,
                "ttl %ss, budget %ss, floor %ss, period %ss, %s request(s) a period, %s a day "
                "(ceiling %s)%s" % (_n["ttl"], _n["budget"], _n["floor"], _n["period"],
                                    _n["requests_per_period"], _n["requests_a_day"],
                                    _n["ceiling"], ("" if not _red else " — " + "; ".join(_red))))
    except Exception as e:                                        # noqa: BLE001
        row("holds", False, "the hold numbers could not be read: %s: %s" % (type(e).__name__, e))
    # THE ALARM.COM REACH'S CONSTANTS: the mint's deadline, the stream's bound and
    # the cancel limit beside the HTTP library's own socket close wait, which it must exceed.
    try:
        import wire_adc as _adc
        _wait = _adc.socket_close_wait()
        row("adc:stream", _wait is not None and _adc.STREAM_CANCEL_LIMIT_SECONDS > _wait,
            "bound %ss, cancel limit %ss, socket close wait %ss (aiohttp), mint deadline %ss"
            % (_adc.SOCKET_MAX_SECONDS, _adc.STREAM_CANCEL_LIMIT_SECONDS, _wait,
               _adc.MINT_DEADLINE_SECONDS))
    except Exception as e:                                        # noqa: BLE001
        row("adc:stream", False, "%s: %s" % (type(e).__name__, e))
    # The numbers of the credentials' mirror, where the household has one.
    import homes
    _mirror = homes.own("mirror")
    if _mirror is not None:
        row("mirror:numbers", True, _mirror.numbers())
    # THE MAILBOX THE OWNER'S MINT READS: the newest message the matcher
    # considers, by subject and age — never a code. Only where the mailbox is handed.
    if os.environ.get("ADC_OTP_GMAIL_JSON"):
        import urllib.error
        try:
            import otp_mailbox
            row("adc:mailbox", True, otp_mailbox.mailbox_row())
        except OSError as e:
            # A MAILBOX THAT DID NOT ANSWER IS A VENDOR THAT DID NOT ANSWER: INCONCLUSIVE,
            # rc 3, never a rollback.
            # A 4xx is Google refusing the credential, and stays a FAIL.
            if isinstance(e, urllib.error.HTTPError) and e.code < 500:
                row("adc:mailbox", False, "the mailbox refused the credential: %s: %s"
                    % (type(e).__name__, str(e)[:200]))
            else:
                inconclusive.append("adc:mailbox")
                row("adc:mailbox", True, "the mailbox did not answer: %s: %s"
                    % (type(e).__name__, str(e)[:200]))
        except Exception as e:                                    # noqa: BLE001
            row("adc:mailbox", False, "the mailbox did not answer: %s: %s"
                % (type(e).__name__, str(e)[:200]))

    # ---- 3. THE GATEWAYS. The register opens these on every composition.
    try:
        # The addresses are the templates' of homes.json, and the port to probe is the driver's own:
        # a TaHoma refuses tcp/80 and answers on 8443, and a check that reports a healthy device as
        # dark is worse than none. Both ship with this build, so the check needs no store.
        import homes
        sys.path.insert(0, os.path.join(here, "api"))
        import register_store as _rs
        drivers = {r["driver"]: r for r in _rs.drivers()}
        targets = []
        for kind, spec in homes.TEMPLATES.items():
            for r in spec.get("routes", []):
                if not (isinstance(r, dict) and r.get("address")):
                    continue
                drv = drivers.get(r.get("driver")) or {}
                port = drv.get("probe_port", 80)
                if port is None:
                    # Declared unprobeable by its own driver row — UDP, or a device that
                    # accepts one connection at a time and would be disturbed by a probe.
                    continue
                targets.append((kind, r["address"], port, r.get("driver")))
    except Exception as e:  # noqa: BLE001
        targets = []
        row("register:overlay", False, "cannot read the gateways of homes.json — %s" % e)
    # A DEVICE THAT DOES NOT ANSWER IS INCONCLUSIVE, NOT THE GROUND'S RED (the verdict's own
    # contract below: "a vendor or a device did not answer ... rc 3, never a rollback"). On
    # One hung gateway must not roll a deploy back.
    # Only when NO gateway answers is it the ground's network, and red.
    dark = []
    answered = 0
    for kind, address, port, driver in targets:
        try:
            with socket.create_connection((address, port), timeout=args.timeout):
                row("reach:" + address, True, "%s answers on tcp/%d (%s)" % (address, port, kind))
            answered += 1
            continue
        except OSError as e:
            refused = e
        dark.append((address, port, refused))
    for address, port, refused in dark:
        ok, inc, detail = dark_reach_row(address, port, refused, answered)
        if inc:
            inconclusive.append("reach:" + address)
        row("reach:" + address, ok, detail)

    # ---- 4. the runtime
    for mod in ("fastapi", "uvicorn", "jsonschema"):
        try:
            __import__(mod)
            row("py:" + mod, True, "importable")
        except ImportError:
            row("py:" + mod, False, "not installed — api/requirements.txt")

    # ---- 5. HOW LONG EACH DOOR TAKES.
    #
    # A latency instrument that is only a TIMEOUT says pass or hang, nothing in between, and a
    # door drifting from 6s to 14s reads green until the day it crosses.
    # So this reports each door's wall-clock and FAILS at a THIRD of the timeout its consumer
    # allows (drift reads /actuator/info with timeout=15). A third is deliberate: it turns a
    # cliff into a slope, so a door that is getting slower is a number days before it is an
    # outage. /v1/grid is excluded by name — it reads every device live and its seconds are
    # the house answering, not this process waiting.
    DOOR_BUDGET_SECONDS = 5.0
    CONSUMER_TIMEOUT_SECONDS = 15.0
    # THE GATE'S WINDOW FLOOR: the longest chain of declared ceilings, printed from
    # the named constants so the carrier's window can be set above it and never typed.
    try:
        sys.path.insert(0, os.path.join(here, "api"))
        import actuator as _actuator
        _floor, _chains = _actuator.gate_window_floor()
        row("gate:window-floor", True,
            f"{_floor}s — the carrier's gate window on /actuator/health must exceed it ("
            + ", ".join(f"{k} {v}s" for k, v in _chains.items()) + ")")
    except Exception as e:                                        # noqa: BLE001
        row("gate:window-floor", False, f"not computed: {type(e).__name__}: {e}")
    # EACH WIRE MODULE'S TIMEOUT AND EXCHANGE COUNT PER VERB CLASS, AND ITS LOGIN TERM:
    # the constants themselves, which every ceiling and the gate-window floor are computed from.
    try:
        sys.path.insert(0, os.path.join(here, "api"))
        import ceilings as _ceil
        for _kind, _info in _ceil.table().items():
            row("wire:" + _kind, True, ", ".join(
                "%s %ss×%s" % (_c, _t, _n) for _c, (_t, _n) in _info["classes"].items())
                + "; login term %ss" % _info["login"])
    except Exception as e:                                        # noqa: BLE001
        row("wire:constants", False, "%s: %s" % (type(e).__name__, e))
    base = (os.environ.get("RAKHWALA_API_URL") or "").rstrip("/")
    if not base:
        row("latency:doors", True,
            "NOT EXERCISED — RAKHWALA_API_URL is unset, so there is no door to time from here")
    else:
        import time as _time
        import urllib.error
        import urllib.request

        # NOT WHILE THE PROCESS IS WARMING, AND THIS CHECK LEARNED THAT THE EXPENSIVE WAY.
        #
        # The deploy runs `api --check` as its ACCEPTANCE gate seconds after restarting the
        # units, when the store holds nothing and /v1/register legitimately takes 45s. A latency
        # row failing there rolls back the very deploy that carried it.
        #
        # store_cache's own docstring says it in one line: a budget that refuses a read which
        # is merely slow is not a fix, it is the outage with a different message. A latency
        # budget is a STEADY-STATE instrument and there is exactly one honest thing to say
        # inside the warm-up window: not measured yet.
        #
        # The process answers that question itself — /health reports whether the composition
        # has finished its first read (that row was added the same day) — so this ASKS rather
        # than guessing from a clock.
        warming = None
        try:
            try:
                with urllib.request.urlopen(base + "/health", timeout=10.0) as r:
                    body = _json.loads(r.read().decode())
            except urllib.error.HTTPError as e:
                body = _json.loads(e.read().decode() or "{}")
            # THE LEASE NOTE IS THE HEALTH BODY'S, read off the lease
            # hold's own state — this check makes no lease read of its own.
            _notes = [n for n in body.get("notes") or [] if "lease" in n]
            row("store:leases", not _notes, _notes[0] if _notes else
                "the lease hold holds addresses (the health body's lease note is empty)")
            # THE WARMING KEY, read as a key: every hold with nothing held.
            for _w in body.get("warming") or []:
                row("warming:" + str(_w.get("hold")), True,
                    "nothing held, attempt %s%s" % (_w.get("attempt"),
                                                  (" — " + str(_w.get("last_error"))[:160])
                                                  if _w.get("last_error") else ""))
            # EACH REACH'S MEASURED CYCLE BESIDE ITS PERIOD: a cycle longer than
            # the period is red; a reach with no measured cycle is NOT EXERCISED, green.
            for _r in body.get("reaches") or []:
                _c, _p = _r.get("cycle_seconds"), _r.get("period")
                if _c is None:
                    row("reach:" + str(_r.get("reach")), True,
                        "NOT EXERCISED — no measured cycle yet (%s)" % _r.get("state"))
                    continue
                row("reach:" + str(_r.get("reach")), _p is None or _c <= _p,
                    "cycle %.1fs, period %s, %s, depth %s"
                    % (_c, ("%ss" % _p) if _p is not None else "underived", _r.get("state"),
                       _r.get("depth")))
                for _k in _r.get("meta_unanswered") or []:
                    row("meta:" + _k, True, "its identity read has not answered; re-read on "
                        "each answering cycle of %s until it does" % _r.get("reach"))
                _und = _r.get("undeclared") or {}
                if _und:
                    row("undeclared:" + str(_r.get("reach")), True,
                        "%d undeclared served key(s), dropped: %s"
                        % (sum(len(v) for v in _und.values()),
                           "; ".join(f"{t}: {', '.join(v)}" for t, v in _und.items())[:200]))
                for _k in _r.get("asleep") or []:
                    row("asleep:" + _k, True, "asleep — its LAN route went unanswered on %s, "
                        "which a device that sleeps is not red for" % _r.get("reach"))
                # THE REACH'S HISTORY WRITER: cycles waiting for the store,
                # cycles a full queue dropped, and a `tz` past its age — the reach and since when.
                if "history-behind" in _r:
                    # MORE THAN ONE HANG'S WORTH WAITING IS AN OUTAGE, red though nothing is lost
                    # yet: the queue is in memory, and a restart loses what it holds.
                    _hb, _hd = _r.get("history-behind") or 0, _r.get("history-depth-derived")
                    row("history:behind:" + str(_r.get("reach")), _hd is None or _hb <= _hd,
                        "%s cycle(s) wait for the store, of %s the queue holds%s"
                        % (_hb, _r.get("history-depth"),
                           (" — " + str(_r.get("history-error"))[:200])
                           if _r.get("history-error") else ""))
                    _hl = _r.get("history-lost") or 0
                    row("history:lost:" + str(_r.get("reach")), not _hl,
                        "none" if not _hl else "%s dropped: a cycle by a full queue, or a row "
                        "the store refused (`ledger-refused` in the journal)" % _hl)
                    if _r.get("history-tz"):
                        row("history:tz:" + str(_r.get("reach")), False,
                            str(_r.get("history-tz"))[:240])
                # EACH ACTION'S CEILINGS ON THE REACH: the span, the reach's ceiling with
                # the fair lock's term per take, and `deadline`'s default — or absent, by name.
                for _v, _c in (_r.get("ceilings") or {}).items():
                    row("ceiling:%s:%s" % (_r.get("reach"), _v), True,
                        "absent — the reach's listing has not landed, so an act sent with no "
                        "deadline is not dropped" if _c == "absent" else
                        "span %ss, ceiling %ss (%s takes × depth %s × %ss), deadline default %ss"
                        % (_c["span"], _c["ceiling"], _c["takes"], _r.get("depth"), _c["take"],
                           _c["deadline_default"]))
                if _r.get("token_wait_until"):
                    row("token-wait:" + str(_r.get("reach")), True,  # pragma: allowlist secret
                        "a refused token or refresh: nothing is sent on the reach until %s"
                        % _r.get("token_wait_until"))
                    inconclusive.append("token-wait:" + str(_r.get("reach")))  # pragma: allowlist secret
                if _r.get("sign_in_floor_until"):
                    row("sign-in-floor:" + str(_r.get("reach")), True,
                        "a read met the sign-in floor; no sign-in is sent until %s"
                        % _r.get("sign_in_floor_until"))
            # THE PORTAL'S KEPT LANDING: the last non-JSON answer the TCC wire met,
            # named by its path where it is neither the sign-in page nor an error page.
            _land = body.get("tcc_landing")
            if _land:
                row("tcc:landing", True, "%s at %s — %s" % (_land.get("path"), _land.get("at"),
                                                           _land.get("kind")))
            if body.get("pool_tokens") is not None:
                row("pool:tokens", True, "%s token(s): the derived depths plus one per store "
                    "hold, no headroom" % body.get("pool_tokens"))
            # WHAT THE STORE TOOK WHILE ITS DATABASE WAS AWAY AND COULD NOT KEEP AFTERWARDS: it was
            # answered `saved`, so nothing else would ever say it was not.
            import environment
            import keep
            try:
                _cl = keep.clashed("api")
                row("store:clashed", not _cl, "none" if not _cl else
                    "%d held save(s) were not kept: %s" % (len(_cl), str(_cl[:3])[:300]))
            except (keep.KeepError, environment.StoreWorldRefusal) as _e:
                row("store:clashed", True, "not asked — %s" % str(_e)[:200])
            for _m in body.get("mirror") or []:
                row("mirror:" + str(_m.get("reach")),
                    _m.get("verdict") not in ("local-only", "mismatch"),
                    "%s (calls %s, pages %s)" % (_m.get("verdict"), _m.get("calls"),
                                                 _m.get("pages")))
            # A NO-REACH INSTANCE'S FRONT: its composition doors are timed only
            # while `front: held`; otherwise they are NOT EXERCISED naming it, rc 3.
            if "front" in body:
                row("front", True, str(body.get("front")))
                if body.get("front") != "held":
                    inconclusive.append("front")
            # THE COMPOSITION'S VERDICT IS A FIELD, read as one — never a sentence
            # grepped out of the notes.
            comp = body.get("composition")
            # `failed` IS THE INCONCLUSIVE ARM, NOT THE GROUND'S RED: a
            # gateway or a store hold did not answer, or the store does not yet hold what the
            # register job writes — the job runs after the gate, so failing here would roll the
            # deploy back over rows only the deployed code can write. rc 3.
            if comp == "failed":
                inconclusive.append("composition")
            if body.get("another_servers"):
                row("another-servers", True, "%s: %s" % (
                    "gateways this server does not own",
                    ", ".join(x.get("reach", "?") for x in body["another_servers"])))
            row("composition", comp in ("held", "warming", "failed"),
                f"{comp}" + (f" — {body.get('composition_failed')}: "
                             f"{body.get('composition_detail')}" if comp == "failed" else "")
                + (f" (warming: {', '.join(body.get('composition_warming') or [])})"
                   if comp == "warming" else "")
                + (f"; a gateway not answering, its family served from the last publish: "
                   f"{', '.join(x.get('gateway', '?') for x in body.get('composition_lost'))}"
                   if body.get("composition_lost") else ""))
            # A ROW THE VALIDATOR REFUSES IS INCONCLUSIVE, BY NAME, NEVER FAIL.
            # The owner serves the composition and names the rows on its health body; the rows
            # that turn the validator green are the `register` job's corrections, which run past
            # this gate — so a refused row is the store behind its corrections, or a curated
            # cell out of its enum, and never this ground's red.
            for v in body.get("validator_refused") or []:
                name = "validator:" + str(v.get("row"))
                inconclusive.append(name)
                row(name, True, "the store's row is refused: " + str(v.get("why"))[:240])
            if body.get("validator_error"):
                row("validator", True, "did not run on the owner: "
                    + str(body.get("validator_error"))[:240])
            # THE COMMAND LEDGER'S WRITER: accepted acts whose rows
            # wait for the store, and rows a full queue lost to the journal.
            if "ledger-behind" in body:
                row("ledger:behind", True, "%s row(s) wait for the store%s"
                    % (body.get("ledger-behind"),
                       (" — " + str(body.get("ledger-error"))[:200])
                       if body.get("ledger-error") else ""))
                lost = body.get("ledger-lost") or 0
                row("ledger:lost", not lost,
                    "none" if not lost else "%s row(s) lost to a full queue — each is written "
                    "whole to the journal as `ledger-lost`, to be imported" % lost)
            if comp == "warming":
                warming = "composition warming"
            elif comp == "failed":
                warming = "composition failed"
        except Exception as e:                                    # noqa: BLE001
            row("latency:doors", False,
                f"/health did not answer, so nothing below it can be timed: "
                f"{type(e).__name__}")
            warming = "unreachable"
        if warming == "composition failed":
            row("latency:doors", True,
                "NOT EXERCISED — the composition failed (above), so the composition doors "
                "answer 503 and there is nothing steady to time")
        elif warming and warming != "unreachable":
            row("latency:doors", True,
                "NOT EXERCISED — this process is still warming (its own /health says the "
                "register composition has not finished its first read), and a cold store read "
                "is legitimately tens of seconds. A budget applied here fails a deploy for "
                "being new, which is exactly what it did once")
        slow, unreachable = [], []
        _front_dark = "front" in inconclusive
        if _front_dark:
            row("latency:composition", True,
                "NOT EXERCISED — front is not held, so this instance's composition doors have "
                "nothing to serve; the estate doors are its own store holds and are timed")
        for path in (() if warming else
                     (("/health", "/v1/estate", "/v1/estate/gaps") if _front_dark else
                      ("/health", "/v1/register", "/v1/estate", "/v1/estate/gaps",
                       "/v1/devices"))):
            started = _time.monotonic()
            try:
                with urllib.request.urlopen(base + path,
                                            timeout=CONSUMER_TIMEOUT_SECONDS) as r:
                    r.read(1)
                took = _time.monotonic() - started
            except Exception as e:                                # noqa: BLE001
                took = _time.monotonic() - started
                unreachable.append(f"{path} {type(e).__name__} after {took:.1f}s")
                continue
            if took >= DOOR_BUDGET_SECONDS:
                slow.append(f"{path} {took:.2f}s")
            row("latency:" + path, took < DOOR_BUDGET_SECONDS, f"{took:.3f}s")
        if warming:
            pass                       # the row is already written above
        elif unreachable:
            row("latency:doors", False, "did not answer: " + "; ".join(unreachable))
        elif slow:
            row("latency:doors", False,
                f"over the {DOOR_BUDGET_SECONDS:.0f}s budget: " + ", ".join(slow)
                + f" — the budget is a third of the {CONSUMER_TIMEOUT_SECONDS:.0f}s its "
                f"consumer allows, so this is a warning with days in hand, not an outage")
        else:
            row("latency:doors", True,
                f"every door under {DOOR_BUDGET_SECONDS:.0f}s (a third of the consumer's "
                f"{CONSUMER_TIMEOUT_SECONDS:.0f}s)")

    # THE VERDICT FIRST. A deploy may quote this stdout into one journal line and cut it after
    # ~600 characters, so a FAIL row below the first few is invisible to everyone reading the
    # deploy.
    failing = [name for name, ok, _ in rows if not ok]
    if failing:
        print("FAIL rows: " + ", ".join(failing))
    bad = 0
    for name, ok, detail in rows:
        mark = "ok  " if ok and name not in inconclusive else ("INC " if ok else "FAIL")
        print("%s  %-32s %s" % (mark, name, detail))
        bad += 0 if ok else 1
    if bad:
        print("\n%d prerequisite(s) unmet — this ground cannot serve the API half yet." % bad)
    elif inconclusive:
        # THE CAUSE IS NAMED, the store beside a vendor or a device: a row the
        # validator refuses is the store behind the register job's corrections, not a subject
        # that did not answer.
        print("\nINCONCLUSIVE: " + ", ".join(inconclusive) + " — the ground and the code are "
              "fine; a vendor or a device did not answer, or the store holds a row the "
              "validator refuses until the register job's corrections land (rc 3, never a "
              "rollback)")
    else:
        print("\nthis ground can serve the API half: python3 rakhwala.py api")
    sys.exit(1 if bad else 3 if inconclusive else 0)


def cmd_shades(argv):
    """The shades, watched and jogged — the rule is logic/shades.py; this
    subcommand parses argv and calls it."""
    from logic import shades
    sys.exit(shades.run(argv))


def cmd_identity(argv):
    DOC = """What each device IS -- read at the front, written to its own table.

    rakhwala.py identity           read every MAC device's state() at the front; write nothing
    rakhwala.py identity --write   ...and write each device's row to ha_sweep_identity
    rakhwala.py identity --check   prerequisites, and the sweep's newest sighting against the
                                   identity table's newest row

TOUCHES NO DEVICE. The owner reads each device's identity on its own
session and serves it in state() as a `meta` field; this reads state() at the front's door
(RAKHWALA_FRONT_URL), anonymously, for every MAC device the front's partial pair composes —
running to the end with a gateway family dark, and naming it — and writes the identity job's
own table through the row door: mac, model, serial, identity_note, as_of (when the front served
this read), source `front`. A device whose reach another server owns is that server's to write,
and is passed over; one with no route is written by every server, from the same stored rows.
A cell the front did not serve is carried from the row it read, so a
device that stops answering keeps the identity it last gave.

WHERE NOTHING ANSWERS THE RECORD IS THE DELIVERABLE. identity_note says what is missing and
why, from the driver's own account. A blank says nothing; a sentence says what to look for.

WHEN IT RUNS. On the front's ground, from one schedule after the last of the homes' sweeps; `--check` is red when a sweep ran after it."""

    import argparse
    import datetime
    import os
    import sys

    HERE = os.path.dirname(os.path.abspath(__file__))
    sys.path.insert(0, os.path.join(HERE, "api"))

    ap = argparse.ArgumentParser(prog="rakhwala.py identity",
                                 description=DOC,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--write", action="store_true",
                    help="write each device's row to ha_sweep_identity")
    ap.add_argument("--check", action="store_true", help="prerequisites by name")
    a = ap.parse_args(argv)

    import estate_publish
    import front
    import identity
    import register_publish

    def newest(rows, col):
        """The newest instant in a column — parsed, never compared as text: the store serves
        `as_of` in its own offset and the sweep writes `last_seen` in UTC."""
        vals = []
        for r in rows:
            v = r.get(col)
            if not v:
                continue
            try:
                vals.append(datetime.datetime.fromisoformat(str(v).replace("Z", "+00:00")))
            except ValueError:
                continue
        return max(vals) if vals else None

    if a.check:
        rc = 0
        try:
            front_url = front.url()
            row = ("ok   ", "env:RAKHWALA_FRONT_URL", front_url)
        except front.NotConfigured as e:
            row = ("FAIL ", "env:RAKHWALA_FRONT_URL", str(e))
            rc = 1
        print(f"{row[0]}{row[1]:24s} {row[2]}")
        # THE ORDER OF THE TWO JOBS: identity runs after the later sweep, so the
        # sweep rows' newest last_seen is older than the identity rows' newest as_of. A sweep
        # that ran after it is red — never graded on `created`.
        try:
            held = estate_publish.read_rows(sets=["sweep_macs", "sweep_identity"])
            seen = newest(held.get("sweep_macs") or [], "last_seen")
            asof = newest(held.get("sweep_identity") or [], "as_of")
            ok = bool(seen and asof and asof >= seen)
            print(f"{'ok   ' if ok else 'FAIL '}{'order:sweep-then-identity':24s} "
                  f"newest sweep last_seen {seen}, newest identity as_of {asof}"
                  + ("" if ok else " — a sweep ran after the last identity run"))
            rc = rc or (0 if ok else 1)
        except register_publish.PublishError as e:
            print(f"FAIL {'store:read':24s} {e}")
            rc = 1
        print(f"\nstatus: {'ok' if rc == 0 else 'failed'}")
        return sys.exit(rc)

    try:
        devices, lost = front.partial()
    except (front.NotConfigured, front.Unreachable, front.Refused) as e:
        print(f"identity: {e}", file=sys.stderr)
        return sys.exit(1)
    for u in lost:
        print(f"lost  {u.get('family')}: {u.get('reason')} (fills {', '.join(u.get('types') or [])})")
    try:
        held_rows = estate_publish.read_rows(sets=["sweep_identity"]).get("sweep_identity") or []
    except register_publish.PublishError as e:
        print(f"identity: the identity table did not answer: {e}", file=sys.stderr)
        return sys.exit(1)
    held = {}
    for r in held_rows:
        n = {register_publish._norm_key(k): v for k, v in r.items()}
        held[(n.get("mac") or "").upper()] = {
            "model": n.get("model"), "serial": n.get("serial"),
            "identity_note": n.get(register_publish._norm_key("identity_note"))}

    rows, theirs = [], []
    for d in devices:
        mac = ((d.get("ids") or {}).get("mac") or "")
        if not mac or not str(d.get("key") or "").startswith("mac:"):
            continue
        served = None
        if d.get("routes"):
            try:
                served = front.state(d["key"])
            except front.Refused as e:
                if isinstance(e.detail, dict) and e.detail.get("reason") == "not-owner":
                    theirs.append(d)
                    continue
                served = {"meta_error": f"the front refused the read: {e}"}
            except front.Unreachable as e:
                served = {"meta_error": str(e)}
        at = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
        r = identity.row(d, served, held.get(mac.upper(), {}), at)
        if r:
            rows.append((d, r))

    if theirs:
        print(f"{len(theirs)} device(s) are another server's, and are written there: "
              + ", ".join(str(d.get("name")) for d in theirs))
    known = [r for _d, r in rows if r["model"] or r["serial"]]
    print(f"\n{len(rows)} MAC device(s); {len(known)} carry a model or a serial; "
          f"{len(rows) - len(known)} carry a reason\n")
    for d, r in sorted(rows, key=lambda x: ((x[0].get("house") or ""), x[0].get("name") or "")):
        print(f"{(d.get('house') or '--'):3s} {(d.get('name') or '')[:30]:30s} "
              f"{(r['model'] or '-')[:34]:34s} {(r['serial'] or '-')[:20]:20s}")
        if r["identity_note"]:
            print(f"       {r['identity_note'][:150]}")

    if not a.write:
        print("\nnothing written — pass --write to write each row to ha_sweep_identity")
        return 0
    failed = 0
    for _d, r in rows:
        try:
            register_publish.upsert_row(estate_publish.TABLES["sweep_identity"], r)
        except register_publish.PublishError as e:
            failed += 1
            print(f"FAIL {r['mac']}: {e}", file=sys.stderr)
    print(f"\n{len(rows) - failed} row(s) written to ha_sweep_identity, {failed} refused")
    return sys.exit(1 if failed else 0)


def cmd_command_check(argv):
    """What is tested and when, and the supervised walk — the rule is logic/command_check.py; this subcommand parses argv and calls it."""
    from logic import command_check
    sys.exit(command_check.run(argv))


def route_host_names(devices):
    """The route addresses that name a host, sorted. A cloud unit's address is its path at the
    vendor (an eero's `/2.2/eeros/<id>`), which names no host and has nothing to resolve."""
    return sorted({r.get("address") for d in devices for r in d.get("routes") or []
                   if r.get("address") and not str(r["address"]).startswith("/")})


def cmd_register(argv):
    """The register's writer: the whole set to the store, in one save (the ONE store).

    rakhwala.py register --publish           compose the five sets and save them
    rakhwala.py register --publish --echo    ...and print the store's own rows back
    rakhwala.py register --check             prerequisites and the composed counts, no save
    rakhwala.py register --snapshot [--out DIR]  write the snapshot: the fourteen curated
                                             tables of THIS world's store and their stamp,
                                             into the tree's tests-fixtures

    ONE store; live device state alone stays composed per read.
    The five lists are saved as all there are, against the lists got before the front composed: a
    row somebody put in meanwhile makes the save be refused and the register composed again.
    """
    import argparse
    ap = argparse.ArgumentParser(prog="rakhwala.py register",
                                 description="publish the register to the store")
    ap.add_argument("--publish", action="store_true")
    ap.add_argument("--echo", action="store_true",
                    help="ask the door for every stored row back (?echo=rows)")
    ap.add_argument("--check", action="store_true", help="prerequisites by name, no PUT")
    ap.add_argument("--snapshot", action="store_true",
                    help="write the snapshot of this world's store into the tree")
    ap.add_argument("--out", help="where --snapshot writes (default: tests-fixtures/register-seed)")
    a = ap.parse_args(argv)
    if not (a.publish or a.check or a.snapshot):
        ap.print_help()
        sys.exit(2)

    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "api"))

    import register
    import register_publish
    import register_store

    # THE SNAPSHOT IS A READ AND A FILE WRITE, never a store write. It is taken on a development
    # box against the world the stamp names, and the developer commits what it wrote.
    if a.snapshot:
        import register_snapshot
        world = os.environ.get("KHAJANA_ENVIRONMENT") or os.environ.get("RAKHWALA_ENVIRONMENT")
        if not world:
            sys.exit("register --snapshot: not configured: KHAJANA_ENVIRONMENT — the stamp "
                     "names the world it was read from, and this will not guess one")
        try:
            rows = register_snapshot.take(register_publish.read_rows)
        except register_publish.PublishError as e:
            sys.exit(f"register --snapshot: {e}")
        stamp = register_snapshot.write(rows, world, out=a.out)
        print(f"snapshot  world {stamp['world']}  read {stamp['read_at']}  "
              + ", ".join(f"{t} {n}" for t, n in stamp["counts"].items()))
        return

    if a.check:
        bad = []
        tape = sys.stdout = _CheckTape(sys.stdout)
        import time as _time
        import estate_publish
        import estate_store
        import front
        import register_snapshot
        _started = _time.monotonic()
        register_publish.READS["requests"] = 0
        front.READS["requests"] = 0

        # WHAT THE STORE NEEDS, and nothing more: its address and the jobs' key. Whether it ADMITS
        # the key and holds the kinds as this build declares them is a second fact, on its own line:
        # the two can come apart.
        for k, v in (("KHAJANA_URL", os.environ.get("KHAJANA_URL")),
                     ("KHAJANA_KEY_JOBS", os.environ.get("KHAJANA_KEY_JOBS"))):   # pragma: allowlist secret
            print("%-4s env:%s" % ("ok" if v else "FAIL", k))
            if not v:
                bad.append(k)
        try:
            _told = register_publish.store_usable()
            print("%-4s store:kinds          %s" % (
                "ok" if not _told else "FAIL",
                "the key is known, and every kind is described as schema.json declares it"
                if not _told else f"{len(_told)} disagreement(s) — `register --publish` describes "
                                  f"a kind khajana has not been told of"))
            for _d in _told[:20]:
                print(f"      {_d}")
            if _told:
                bad.append("store:kinds")
        except register_publish.StoreRefused as e:
            print("FAIL store:kinds          %s" % e)
            bad.append("store:kinds")
        except Exception as e:  # noqa: BLE001 — a check names its failure, it does not die
            print("warn store:kinds          the store did not answer, so this says nothing "
                  "about the key: %s" % e)
        # EACH TABLE IS READ ONCE. One paged read of
        # every table this check grades — the register's six, the eight information tables, the
        # sweep's two — held in the register and estate holds, so every grade below, the
        # composition's store reads included, is served from that one read. A page's body
        # carries `total`, so the counts are that read too.
        ALL = dict(register_publish.SETS_TO_TABLE, reach="haReach")
        # THE ESTATE HOLD'S LIST IS THE OWNER'S: the client's tables less
        # the register's six and the lease table; the lease table is the lease hold's alone.
        INFO = estate_store.hold_tables()
        LEASE = estate_publish.TABLES["sweep_leases"]
        stored = None
        try:
            got = register_publish.read_rows(
                tables={t: t for t in list(ALL.values()) + list(INFO.values()) + [LEASE]})
            stored = got
            register_store._held.hold({k: got[t] for k, t in ALL.items()})
            estate_store._held.hold({k: got[t] for k, t in INFO.items()})
            estate_store._leases_held.hold({"sweep_leases": got[LEASE]})
            counts = {k: len(got[t]) for k, t in ALL.items()}
            empty = [n for n, c in counts.items() if not c]
            print("%-4s store:read-back      %s" % ("ok" if not empty else "warn",
                  ", ".join(f"{n} {c}" for n, c in counts.items())))
            if empty:
                print(f"      the store answers but holds no rows for {', '.join(empty)} — "
                      f"the door and the grant are working and nothing has been published "
                      f"to this ground yet")
        except Exception as e:  # noqa: BLE001 — a check names its failure, it does not die
            print(f"FAIL store:read-back     {e}")
            bad.append("store:read-back")

        sets = None
        unreachable = []
        devices = []
        # THE FRONT'S VERDICT, AS IT STANDS: the same verdict the job reads, waiting
        # on nothing — held, warming or failed with its input named, or the front not answering.
        try:
            _v = front.health()
            _comp = _v.get("composition")
            print("%-4s front:composition   %s" % (
                "ok" if _comp == "held" else "warn",
                {"held": "held — the job would publish"
                         + (f"; {', '.join(x.get('gateway', '?') for x in _v['composition_lost'])}"
                            f" not answering, its family from the last publish"
                            if _v.get("composition_lost") else ""),
                 "warming": "warming — the job would exit owner-not-composed, rc 3",
                 "failed": f"failed on {_v.get('composition_failed')} — the job would exit "
                           f"owner-not-composed, rc 3: {_v.get('composition_detail')}"}
                .get(_comp, f"{_comp!r} — not a verdict this check knows")))
        except front.NotConfigured as e:
            print(f"FAIL front:composition   {e}")
            bad.append("front")
        except (front.Unreachable, front.Refused) as e:
            print(f"FAIL front:composition   owner-unreachable — {e}")
            bad.append("front")
        try:
            # THE PARTIAL PAIR, AT THE FRONT'S DOOR. This check composes nothing:
            # it reads the rows that composed and, per lost family, its name and reason, and
            # runs to the end with a family dark, naming it.
            devices, unreachable = front.partial()
            sets, dropped = register_publish.compose_sets(
                devices, register.device_types(), register.drivers(), register.knowledge())
            for u in unreachable:
                print(f"warn compose:lost-family  {u.get('family')}: {str(u.get('reason'))[:120]} "
                      f"(fills {', '.join(u.get('types') or [])})")
            keyless = [r for r in sets["devices"] if not r.get("key")]
            print("%-4s compose: %s" % ("FAIL" if keyless else "ok",
                  ", ".join(f"{k} {len(v)}" for k, v in sets.items())))
            if keyless:
                bad.append("keyless-devices")
                print(f"      {len(keyless)} device row(s) carry no key — the door refuses them")
            for name, keys in dropped.items():
                print(f"warn  '{name}' carries key(s) the store has no column for: {keys} — "
                      f"a new register field needs a column in schema.json")
            refused = register_publish.reach_refusals(sets["routes"], set(register_store.reaches()))
            print("%-4s reach               %s" % (
                "ok" if not refused else "FAIL",
                f"every one of {len(sets['routes'])} route(s) names a reach that has a row"
                if not refused else f"{len(refused)} route(s) the publish would refuse"))
            for r in refused[:20]:
                print(f"      {r}")
            if refused:
                bad.append("reach")
        except Exception as e:  # noqa: BLE001 — a check names its failure, it does not die
            print(f"FAIL compose: {e}")
            bad.append("compose")

        # EACH REACH'S DERIVED DEPTH: its device count plus one, from this
        # composition; a declared ceiling below it is reported and refuses nothing.
        if devices:
            depths = register.derived_depths(devices)
            print("ok   reach:depth          " + ", ".join(f"{k} {v}" for k, v in sorted(depths.items())))
            for k, ceiling, derived in register.depth_reports(devices, register_store.reaches()):
                print(f"warn reach:ceiling        {k}: the vendor's ceiling {ceiling} lies below "
                      f"the derived depth {derived} — a `busy` a rule will meet, not a broken row")

        # THE VALIDATOR GATES HERE: the store's rows from the one read
        # above and the front's composition in its served form, against schema.json — keys and
        # values. A refused row is red, by name; at compose the owner only reports it.
        import register_validate
        if stored is not None:
            try:
                _sets = register_validate.shaped(
                    {k: stored.get(t) or [] for k, t in
                     list(register_store.HOLD_TABLES.items())
                     + [(k, estate_publish.TABLES[k]) for k in register_validate.INFORMATION]})
                if devices:
                    _sets["devices"] = devices
                _refused = register_validate.grade(_sets)
                _names = register_validate.refused_names(_refused)
                print("%-4s validator           %s" % (
                    "ok" if not _refused else "FAIL",
                    f"{sum(len(v) for v in _sets.values())} row(s) graded against schema.json; "
                    "none refused" if not _refused else
                    f"{len(_names)} row(s) refused — each named below"))
                for _line in register_validate.row_lines(_refused):
                    print(f"      {_line}")
                if _refused:
                    bad.append("validator")
                # EACH REACH'S REFRESH PERIOD, DERIVED: min(half the smallest
                # max_age_seconds, the smallest history_seconds) over the fields its routes
                # carry, raised to the reach row's floor.
                _reaches = register_store.reaches(rows={"reach": stored.get("haReach") or []})
                for _k, _p in register_validate.derived_periods(
                        _sets["device_types"], _sets["drivers"], devices, _reaches).items():
                    print("ok   reach:period         %s: %s" % (_k, (
                        "no period — every field it carries is `meta`, so it never cycles"
                        if _p["period"] is None else
                        f"derived {_p['derived']:g}s, floor "
                        + (f"{_p['floor']:g}s" if _p["floor"] is not None else "none")
                        + f", period {_p['period']:g}s ({_p['devices']} device(s))")))
                for _k, _f, _age, _floor in register_validate.age_reports(
                        _sets["device_types"], _sets["drivers"], devices, _reaches):
                    print(f"warn reach:age            {_k}: {_f} max_age_seconds {_age:g} is under "
                          f"twice the floor {float(_floor):g}s — served stale between cycles")
                for _d, _drv, _verb, _f in register_validate.not_carried(
                        _sets["device_types"], _sets["drivers"], devices):
                    print(f"warn not-carried          {_d} via {_drv}: {_verb} reads {_f}, which "
                          f"the driver does not carry — the attempt is the probe")
            except Exception as e:  # noqa: BLE001 — a check names its failure, it does not die
                print(f"FAIL validator           did not run: {type(e).__name__}: {e}")
                bad.append("validator")

        # WHAT A PUBLISH WOULD NEWLY SERVE, BY TYPE: the composed rows the
        # store does not yet hold. A devices page reads the store, so these are the rows
        # that land on it.
        if sets is not None and stored is not None:
            held_keys = {({register_publish._norm_key(k): v for k, v in r.items()}).get("key")
                         for r in stored.get("haDevice") or []}
            new_by_type = {}
            for d in devices:
                if d.get("key") not in held_keys:
                    new_by_type.setdefault(d.get("type") or "(none)", []).append(d.get("name"))
            print("%-4s store:not-yet-held   %s" % (
                "ok", "every composed row is held" if not new_by_type else
                ", ".join(f"{t} {len(v)}" for t, v in sorted(new_by_type.items()))
                + " — rows a publish would newly serve"))
            for t, names in sorted(new_by_type.items()):
                print(f"      {t}: {', '.join(str(n) for n in names[:12])}"
                      + (f" and {len(names) - 12} more" if len(names) > 12 else ""))

        # ROW FOR ROW, not row COUNTS. A total agrees with a publish that wrote the
        # right NUMBER of wrong rows; the check compares cells and prints the SIZE of what it
        # compared. A partial compose is not compared: every device behind a dark gateway would
        # read as a row the store invented, and that is the ground's, not a defect.
        try:
            if sets is None:
                raise register_publish.PublishError(
                    "nothing was composed, so there is nothing to compare the store against "
                    "— see the compose line above for which input is missing. The store "
                    "read-back above is unaffected: it asks the door and needs no compose.")
            if stored is None:
                raise register_publish.PublishError("the store did not answer — see above")
            if unreachable:
                print("warn store:row-for-row    NOT COMPARED — %d gateway family(ies) did "
                      "not answer, so this compose is partial and every device behind them "
                      "would read as a row the store invented. Named above as "
                      "compose:lost-family." % len(unreachable))
                raise _SkipComparison()
            five = {k: stored[t] for k, t in register_publish.SETS_TO_TABLE.items()}
            # ANOTHER SERVER'S ROWS ARE ITS OWN CHECK'S: here they are what the store held
            # some minutes ago, and that server may have saved newer ones since.
            theirs = {d["key"] for d in devices if d.get("$another_server")}
            if theirs:
                print(f"ok   another-servers        {len(theirs)} device(s) of "
                      + ", ".join(sorted({d["$another_server"]["reach"] for d in devices
                                          if d.get("$another_server")}))
                      + " are not compared here; that server's own check does")
                for name, col in (("devices", "key"), ("routes", "device_key")):
                    five[name], sets[name] = (
                        [r for r in rows_ if {register_publish._norm_key(k): v for k, v in
                                              r.items()}.get(register_publish._norm_key(col))
                         not in theirs] for rows_ in (five[name], sets[name]))
            probs, covered = register_publish.compare_rows(sets, five)
            drift = covered.pop("$drift", {})
            size = ", ".join(f"{n} {r} rows/{c} cells" for n, (r, c) in covered.items())
            print("%-4s store:row-for-row    %s" % ("ok" if not probs else "FAIL", size))
            for pr in probs[:20]:
                print(f"      {pr}")
            if len(probs) > 20:
                print(f"      ... and {len(probs) - 20} more")
            if probs:
                bad.append("store:row-for-row")
            if drift:
                print("      store is older than the sweep on %s — %s. Not a fault; the "
                      "next publish closes it."
                      % (", ".join(f"{k} x{v}" for k, v in sorted(drift.items())),
                         "discovered columns only"))
            sent_g, held_g = register_publish.gateway_id_coverage(sets, five)
            print("%-4s store:gateway_id     composed %d route(s) carry one, store holds %d"
                  % ("ok" if sent_g and sent_g == held_g else "FAIL", sent_g, held_g))
            if not (sent_g and sent_g == held_g):
                bad.append("store:gateway_id")
        except _SkipComparison:
            pass          # already reported above, with what it skipped and why
        except Exception as e:  # noqa: BLE001
            print(f"FAIL store:row-for-row   {e}")
            bad.append("store:row-for-row")

        # THE SWEEP SETS, SPLIT BY SITE — because a TOTAL cannot answer the question these two
        # sets are actually asked. A whole-set write by one site that retires the other's rows
        # shows one house between sweeps, so each site's run must leave the other's rows
        # standing.
        for name in ("sweep_macs", "sweep_leases"):
            rows = (stored or {}).get(estate_publish.TABLES[name]) or []
            if not rows:
                continue
            per = {}
            for r in rows:
                site = ({register_publish._norm_key(k): v
                         for k, v in r.items()}.get("site") or "(none)")
                per[site] = per.get(site, 0) + 1
            # BOTH SITES OR IT SAYS SO. One site alone is not proof of a fault — a site may
            # genuinely hold no leases — but it is the shape the retirement bug made, so
            # it is called out rather than left for a reader to notice a number changed.
            mark = "ok  " if len(per) > 1 else "warn"
            print("%-4s  store:by-site %-14s %s%s" % (
                mark, name, ", ".join(f"{k} {v}" for k, v in sorted(per.items())),
                "" if len(per) > 1 else
                "  — ONE SITE ONLY. Either the other has nothing, or a whole-set write "
                "retired it."))

        # THE DEPLOYED SNAPSHOT AGAINST THE STORE, ROW FOR ROW. The
        # snapshot is a stamped copy the suite reads; a store edited since it was taken is
        # `snapshot-behind`, named by table and row. Reported, never red: the store is the
        # authority, and the cure is a new snapshot committed from a development tree. The stamp is printed
        # beside the verdict and never compared — a store row carries no edit time.
        try:
            snap, stamp = register_snapshot.load()
            live = register_snapshot.take(
                lambda tables: {t: (stored or {}).get(c) or [] for t, c in tables.items()})
            lag = register_snapshot.behind(snap, live)
            stamp_s = ("UNSTAMPED" if not stamp else
                       f"stamp {stamp.get('world')} {stamp.get('read_at')}")
            print("%-4s snapshot              %s; %d row(s) differ from this store"
                  % ("ok" if not lag else "warn", stamp_s, len(lag)))
            for t, k, what in lag[:20]:
                print(f"      snapshot-behind {t} {'/'.join(str(x) for x in k)}: {what}")
            if len(lag) > 20:
                print(f"      ... and {len(lag) - 20} more")
        except Exception as e:  # noqa: BLE001 — a check names its failure, it does not die
            print(f"FAIL snapshot              {e}")
            bad.append("snapshot")

        # THE CREDENTIAL TABLE'S KEYS: a live row with a null `key` is red by name —
        # "the seed has not landed" — the same red the keyed write refuses on.
        unkeyed = [({register_publish._norm_key(k): v for k, v in r.items()}).get("item")
                   for r in (stored or {}).get("haEstateCredential") or []
                   if not ({register_publish._norm_key(k): v for k, v in r.items()}).get("key")]
        print("%-4s store:credential-keys %s" % (
            "ok" if not unkeyed else "FAIL",
            "every live credential row carries its key" if not unkeyed else
            f"{len(unkeyed)} live row(s) carry no key — the seed has not landed: "
            + ", ".join(str(i) for i in unkeyed[:6])))
        if unkeyed:
            bad.append("store:credential-keys")

        # THE CLASSIFIER. Its rules are pairwise disjoint over the names it
        # classifies — a name two rules claim, or a rule and the exclusion list, is red; every
        # `unclassified` row is listed by name; a rename that changed a row's kind is reported,
        # the row still served.
        try:
            rules = register._classifier()
            names = sorted({d.get("name") for d in devices
                            if str(d.get("key") or "").startswith("mac:") and d.get("name")})
            twice = []
            for n in names:
                claims = [t["type"] for t in rules["types"] if register._claims(n, t["match"])]
                if register._claims(n, rules["excluded"]["match"]):
                    claims.append("$excluded")
                if len(claims) > 1:
                    twice.append(f"{n} <- {', '.join(claims)}")
            print("%-4s classifier:disjoint  %s" % (
                "ok" if not twice else "FAIL",
                f"{len(names)} name(s), each claimed by at most one rule" if not twice
                else f"{len(twice)} name(s) two rules claim"))
            for t in twice[:20]:
                print(f"      {t}")
            if twice:
                bad.append("classifier:disjoint")
            uncl = sorted(d.get("name") for d in devices if d.get("type") == "unclassified")
            print("%-4s classifier:unclassified %d%s" % (
                "ok" if not uncl else "warn", len(uncl),
                (": " + ", ".join(uncl)) if uncl else ""))
            swept = register._sweep_rows()
            moved = []
            for d in devices:
                k = str(d.get("key") or "")
                v = swept.get(k[4:].upper()) if k.startswith("mac:") else None
                if v and v.get("name") and d.get("name") != v.get("name"):
                    before = register._classify(v["name"]) or register.INFRASTRUCTURE_TYPE
                    after = register._classify(d["name"]) or register.INFRASTRUCTURE_TYPE
                    if before != after:
                        moved.append(f"{v['name']!r} -> {d['name']!r}: {before} -> {after}")
            if moved:
                print(f"warn classifier:renamed   {len(moved)} rename(s) moved a row's kind; "
                      f"each row is still served")
                for m_ in moved[:20]:
                    print(f"      {m_}")
        except Exception as e:  # noqa: BLE001
            print(f"FAIL classifier          {e}")
            bad.append("classifier")

        # ADDRESSES. Every named route address resolves on the ground this runs on
        # — a name with no answer is red by name; a null-address route whose device the last
        # sweep did not see (no observed ip, no lease) is red; a row whose lease and observed
        # ip disagree is reported.
        try:
            import concurrent.futures as _cf
            import socket as _socket
            named = route_host_names(devices)

            def _resolves(name):
                try:
                    _socket.getaddrinfo(name, None)
                    return name, None
                except OSError as e_:
                    return name, str(e_)
            with _cf.ThreadPoolExecutor(max_workers=8) as _pool:
                answered = list(_pool.map(_resolves, named))
            dead = [f"{n}: {why}" for n, why in answered if why]
            print("%-4s address:names        %s" % (
                "ok" if not dead else "FAIL",
                f"{len(named)} named route address(es) resolve here" if not dead
                else f"{len(dead)} of {len(named)} do not resolve on this ground"))
            for d_ in dead[:20]:
                print(f"      {d_}")
            if dead:
                bad.append("address:names")
            # A ROUTE WHOSE DRIVER READS ITS DAEMON FROM ITS `auth_env` (the NUT and NIS routes,
            # see `auth_env`) is not resolved here: its driver's answer grades it.
            unseen = [d.get("name") for d in devices
                      if any(r.get("address") is None
                             and r.get("driver") not in register.DAEMON_ROUTED_DRIVERS
                             for r in d.get("routes") or [])
                      and not (d.get("network") or {}).get("ip")]
            print("%-4s address:endpoints    %s" % (
                "ok" if not unseen else "FAIL",
                "every device that is its own endpoint has a lease or an observed ip"
                if not unseen else "a device the last sweep did not see: " + ", ".join(unseen)))
            if unseen:
                bad.append("address:endpoints")
            disagree = [f"{d.get('name')}: lease {(d.get('network') or {}).get('ip')}, "
                        f"seen at {(d.get('network') or {}).get('observed_ip')}"
                        for d in devices
                        if (d.get("network") or {}).get("ip_kind") == "lease"
                        and (d.get("network") or {}).get("observed_ip")
                        and (d.get("network") or {}).get("observed_ip")
                        != (d.get("network") or {}).get("ip")]
            if disagree:
                print(f"warn address:moved        {len(disagree)} row(s) whose lease and "
                      f"observed ip disagree")
                for d_ in disagree[:20]:
                    print(f"      {d_}")
        except Exception as e:  # noqa: BLE001
            print(f"FAIL addresses           {e}")
            bad.append("addresses")

        # THE SEED'S LANDING. Per row the fixture names: a
        # live row without its list is red by name; a row the store does not serve live is
        # named and not red — the store serves live rows alone, so retired and absent
        # read the same here.
        try:
            import json as _json
            with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "tests-fixtures",
                                   "register-seed", "devices-overlay.json"),
                      encoding="utf-8") as _f:
                fixture = _json.load(_f)["devices"]
            live_dev = {({register_publish._norm_key(k): v for k, v in r.items()}).get("key"):
                        ({register_publish._norm_key(k): v for k, v in r.items()})
                        for r in (stored or {}).get("haDevice") or []}
            unlisted = [k for k in fixture
                        if k in live_dev and not live_dev[k].get("curatedcolumns")]
            gone = [k for k in fixture if k not in live_dev]
            print("%-4s seed:landing         %d fixture row(s): %d live and listed, %d live "
                  "and unlisted, %d not live" % (
                      "ok" if not unlisted else "FAIL", len(fixture),
                      len(fixture) - len(unlisted) - len(gone), len(unlisted), len(gone)))
            for k in unlisted[:20]:
                print(f"      UNLISTED {k}")
            for k in gone[:20]:
                print(f"      not live (retired or never held) {k}")
            if unlisted:
                bad.append("seed:landing")
        except Exception as e:  # noqa: BLE001
            print(f"FAIL seed:landing        {e}")
            bad.append("seed:landing")

        # THE CORRECTIONS, graded against the same one read: outstanding (a real
        # work item), already-landed (a no-op whose entry should be deleted), unmatched or
        # refused (red, by name — never counted as landed).
        try:
            corrections = register_publish.declared_corrections()
            if not corrections:
                print("ok   corrections         none declared — the finished state")
            else:
                out, res, unm = register_publish.outstanding_corrections(corrections,
                                                                          stored=stored)
                # The summary AFTER its entries: the run door serves the tail, and a summary
                # printed above 191 entries never reached it.
                for c, _rid, have in out:
                    print(f"      OUTSTANDING {_correction_name(c)} {register_publish.correction_address(c)} "
                          f"({c.get('ticket', 'no ticket')}) — the store holds "
                          f"{str(have)[:80]!r}; `register --publish` applies it")
                for c in res:
                    print(f"      landed      {_correction_name(c)} {register_publish.correction_address(c)} "
                          f"({c.get('ticket', 'no ticket')}) — delete this entry")
                for c, why in unm:
                    print(f"      UNMATCHED   {_correction_name(c)} {register_publish.correction_address(c)} — {why}")
                print("%-4s corrections         %d declared: %d outstanding, %d already "
                      "landed, %d unmatched"
                      % ("FAIL" if unm else ("warn" if out else "ok"),
                         len(corrections), len(out), len(res), len(unm)))
                if unm:
                    bad.append("corrections")
        except Exception as e:  # noqa: BLE001
            print(f"FAIL corrections         {e}")
            bad.append("corrections")

        # THE PHASES OF ONE STORE REQUEST, from this ground (moved here from `estate --check`):
        # dns, tcp, tls, first byte. An instrument; it reports and never fails the check.
        _phase_url = os.environ.get("KHAJANA_URL") or ""
        if _phase_url:
            print("ok   store:phases        %s" % _store_phase_probe(
                _phase_url.rstrip("/") + "/v1/health"))

        # WHAT THIS CHECK COST: its requests, counted where they are made, and its
        # duration, measured — never computed.
        print("ok   check:cost          %d store request(s), %d front request(s), %.1fs" % (
            register_publish.READS["requests"], front.READS["requests"],
            _time.monotonic() - _started))
        # THE VERDICT LAST, BY NAME. The run door serves this output's TAIL, so a failing row and
        # its reasons printed early can be cut off — every red block is said again here, above the
        # verdict (_CheckTape).
        if bad:
            red = tape.red_blocks()
            print("-- the red lines again, so the tail carries them:")
            for line in red[-60:]:
                print(line)
            print("FAIL rows: " + ", ".join(bad))
        sys.stdout = tape._out
        sys.exit(1 if bad else 0)

    # THE JOB'S OUTPUT IS IN ORDER, AND ITS LAST LINE SAYS WHICH ARM IT IS.
    # The run door merges stdout and stderr into one pipe (`2>&1 | sed | logger`), and a pipe
    # block-buffers stdout while stderr is not — so a verdict written to stderr overtook the lines
    # above it and the job's last line was not the line it wrote last. Every line goes to stdout,
    # line-buffered from here, and the final write on every exit is the arm line: `nothing
    # published`, `published; the validator refuses nothing`, `published; the validator refuses N
    # row(s): ...`, or `published; the grade did not run: ...` — each within one journal message.
    try:
        sys.stdout.reconfigure(line_buffering=True)
    except (AttributeError, ValueError):
        pass
    import register_validate

    def arm(published, refusals=(), grade_error=None):
        for line in register_validate.row_lines(refusals):
            print(line)
        print(register_validate.arm_line(
            published, register_validate.refused_names(refusals), grade_error))
        sys.stdout.flush()

    # AN EXIT NOBODY WROTE STILL ENDS ON THE ARM LINE: an exception the job did not expect is
    # printed on the same stream, and the arm line says whether the publish had landed.
    published = {"done": False}

    def run(tries=3):
        # THE CORRECTIONS LAND BEFORE THE COMPOSITION, AND AGAIN AFTER THE PUBLISH.
        # Before: a store that has never held a reach row, or a curated
        # route that names none, is a composition the reach rule refuses — and the declared
        # corrections are the only writer that can give it them, so applying them only after a
        # publish that cannot happen would never let a world arrive. After: the whole-set PUT
        # writes back what the composition read, so a correction the composition read stale is
        # reverted by it, and the second pass lands it again. Both passes are idempotent: a
        # correction already landed is read as landed and never written twice.
        def corrections_pass(when):
            try:
                outstanding, resolved, unmatched = register_publish.outstanding_corrections()
            except register_publish.PublishError as e:
                print(f"FAIL corrections ({when}): {e}")
                return False
            if not (outstanding or resolved or unmatched):
                print(f"corrections   ({when}) none declared — the file is empty or gone, which is "
                      f"the finished state")
                return True
            if when == "after":
                for c in resolved:
                    print(f"corrections   {_correction_name(c)} {register_publish.correction_address(c)} "
                          f"already correct in the store ({c.get('ticket', 'no ticket')}) — delete "
                          f"this entry")
            applied, ok = [], True
            try:
                register_publish.apply_corrections(outstanding, done=applied)
            except register_publish.PublishError as e:
                print(f"FAIL corrections ({when}): {e}")
                ok = False
            finally:
                for c, reply in applied:
                    if c.get("door") == "retire":
                        print(f"corrections   ({when}) RETIRED {c['table']} "
                              f"[{register_publish.correction_address(c)}] outcome "
                              f"{reply.get('outcome')!r} ({c.get('ticket', 'no ticket')})")
                        continue
                    print(f"corrections   ({when}) wrote {reply.get('table')} {reply.get('id')} "
                          f"<- {', '.join(reply.get('changed') or [])} "
                          f"[{register_publish.correction_address(c)}] ({c.get('ticket', 'no ticket')})")
            for c, why in unmatched:
                print(f"FAIL corrections ({when}): {_correction_name(c)} "
                      f"{register_publish.correction_address(c)} — {why}")
            return ok and not unmatched

        # KHAJANA IS TOLD THE KINDS FIRST. Told again it changes nothing; a build that adds a column
        # is the build that describes it.
        try:
            register_publish.describe_kinds()
        except register_publish.PublishError as e:
            print(f"register: the kinds were not described: {e}")
            arm(False)
            sys.exit(1)

        # This process's own hold is not filled yet, so its reads below see what the first pass
        # wrote; the FRONT's hold is older than this pass, so the front is asked for a fresh
        # composition below — or the publish retires the row the pass just posted.
        before_ok = corrections_pass("before")

        # THE COMPOSITION IS THE OWNER'S. Composing asks each gateway what it
        # holds, a read on that reach's one session, so this job composes nothing: it reads the
        # production front's verdict ONCE, and publishes the front's composition only when it is
        # held. Not held: `owner-not-composed`, rc 3 — the inconclusive class, never a failed
        # deploy — and nothing is published. The front down: `owner-unreachable`, rc 1. It opens no
        # gateway, whoever runs it and wherever.
        import front
        try:
            verdict = front.health()
        except front.NotConfigured as e:
            print(f"register: {e}")
            arm(False)
            sys.exit(1)
        except (front.Unreachable, front.Refused) as e:
            print(f"register: owner-unreachable — {e}")
            arm(False)
            sys.exit(1)
        comp = verdict.get("composition")
        if comp != "held":
            print(f"register: owner-not-composed — the front's composition is {comp!r}"
                  + (f", failed on {verdict.get('composition_failed')}: "
                     f"{verdict.get('composition_detail')}" if comp == "failed" else "")
                  + ". Nothing is published; the store keeps its rows.")
            arm(False)
            sys.exit(3)
        # WHAT IS HELD IS GOT BEFORE THE FRONT COMPOSES, so a row a person puts in meanwhile makes the
        # publish be refused as a whole; it is then composed again, and the row is never removed.
        try:
            held_lists = register_publish.held_lists()
            devices = front.devices(fresh=True)
        except register_publish.PublishError as e:
            print(f"register: {e}")
            arm(False)
            sys.exit(1)
        except front.Refused as e:
            print(f"register: owner-not-composed — the front held its composition and then refused "
                  f"it: {e}. Nothing is published.")
            arm(False)
            sys.exit(3)
        except front.Unreachable as e:
            print(f"register: owner-unreachable — {e}")
            arm(False)
            sys.exit(1)
        # A DARK GATEWAY'S FAMILY IS ITS STORED ROWS, PUBLISHED BACK AS THEY WERE.
        _held_fams = sorted({(d.get("$held") or {}).get("family") for d in devices
                             if d.get("$held")})
        if _held_fams:
            print(f"register: {sum(1 for d in devices if d.get('$held'))} device(s) of "
                  f"{', '.join(_held_fams)} are the store's last publish — the gateway did not "
                  f"answer; they are written back unchanged")
        _theirs = [d for d in devices if d.get("$another_server")]
        if _theirs:
            print(f"register: {len(_theirs)} device(s) of "
                  + ", ".join(sorted({d["$another_server"]["reach"] for d in _theirs}))
                  + " are another server's; they are written back as they are stored")
        # THE TYPES, DRIVERS AND FACTS ARE SAVED TOO, so they are read from the store's writer and
        # never from a copy, refused by name past the hold's budget.
        try:
            register_store.reread()
        except register_store.StoreUnavailable as e:
            print(f"register: the register hold {e}")
            arm(False)
            sys.exit(1)
        sets, dropped = register_publish.compose_sets(
            devices, register.device_types(), register.drivers(), register.knowledge())
        for name, keys in dropped.items():
            print(f"warn: '{name}' carries key(s) the store has no column for: {keys}")
        # A ROUTE WITH NO REACH, OR A REACH WITH NO ROW, IS A PUBLISH REFUSAL.
        refused = register_publish.reach_refusals(sets["routes"], set(register_store.reaches()))
        if refused:
            for r in refused:
                print(f"REFUSED {r}")
            print("register: the publish is refused — every route names a reach that has a row")
            arm(False)
            sys.exit(1)
        try:
            receipt = register_publish.publish(sets, held_lists, echo_rows=a.echo)
        except register_publish.ListChanged as e:
            if tries > 1:
                print(f"register: {e} — composing again")
                return run(tries - 1)
            print(f"register: {e}")
            arm(False)
            sys.exit(1)
        except register_publish.PublishError as e:
            print(f"register: {e}")
            arm(False)
            sys.exit(1)
        published["done"] = True
        problems = register_publish.check_receipt(sets, receipt)
        for name in ("devices", "routes", "device_types", "drivers", "knowledge"):
            entry = receipt.get(name) or {}
            print(f"{name:14} written {entry.get('written')} retired {entry.get('retired')} "
                  f"-> {entry.get('table')}")
        if a.echo:
            for name in sets:
                rows = (receipt.get(name) or {}).get("rows")
                if rows is not None:
                    print(f"{name:14} store holds {len(rows)} live row(s)")

        # THE GRADE, AFTER THE PUBLISH: the store's rows read DIRECTLY —
        # `register_publish.read_rows`, the read the corrections pass uses — never through a hold
        # filled before the after-pass, and the front's composition in its served form. A read
        # that fails is rc 1 naming the store, never a grade of held rows. A refused row is rc 3 —
        # the inconclusive class the run door reads by `rc_inconclusive` — only where the job would
        # otherwise exit 0: a receipt mismatch or a correction that did not land stays rc 1, and
        # its output names the refused rows too.
        def grade():
            try:
                graded = register_validate.from_store(register_publish.read_rows)
                graded["devices"] = devices
                return register_validate.grade(graded), None
            except Exception as e:  # noqa: BLE001 — the store's refusal, named on the arm line
                return [], f"{type(e).__name__}: {e}"

        if problems:
            for p in problems:
                print(f"FAIL {p}")
            refusals, grade_error = grade()
            arm(True, refusals, grade_error)
            sys.exit(1)
        print("receipt whole: every set's written count matches what was sent")

        # A FAILURE HERE DOES NOT UNDO THE PUBLISH and must not be reported as though it did.
        # The publish is already committed and whole; this exits non-zero naming what did not
        # land, which is a different sentence from "the register did not publish".
        after_ok = corrections_pass("after")
        if not after_ok:
            print("THE PUBLISH ABOVE LANDED AND IS WHOLE")
        refusals, grade_error = grade()
        arm(True, refusals, grade_error)
        if not (before_ok and after_ok) or grade_error is not None:
            sys.exit(1)
        if refusals:
            sys.exit(3)
        sys.exit(0)

    try:
        run()
    except SystemExit:
        raise
    except Exception as e:  # noqa: BLE001 — the arm line is the final write on every exit
        import traceback
        traceback.print_exc(file=sys.stdout)
        print(f"register: {type(e).__name__}: {e}")
        arm(published["done"], grade_error=(f"the job failed before its grade: {type(e).__name__}"
                                             if published["done"] else None))
        sys.exit(1)


def _store_phase_probe(url, timeout=30.0):
    """curl's five timers, from this process, against a door it already calls.

    Returns one line: dns/tcp/tls/ttfb/total and the status. Never raises — it is an
    instrument inside a check, and an instrument that can take the check down is worse than
    no instrument.
    """
    import socket
    import ssl
    import time as _t
    import urllib.parse
    try:
        u = urllib.parse.urlsplit(url)
        host = u.hostname
        port = u.port or (443 if u.scheme == "https" else 80)
        path = u.path + (("?" + u.query) if u.query else "")
        t0 = _t.monotonic()
        addrs = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
        t_dns = _t.monotonic() - t0
        # EVERY ADDRESS THE NAME RESOLVES TO, in order, as a client library would: `localhost`
        # answers ::1 first on this box and the store listens on 127.0.0.1 alone.
        sock, t1, last = None, _t.monotonic(), None
        for family, socktype, proto, _canon, sockaddr in addrs:
            try:
                sock = socket.socket(family, socktype, proto)
                sock.settimeout(timeout)
                t1 = _t.monotonic()
                sock.connect(sockaddr)
                break
            except OSError as e:
                last, sock = e, None
        if sock is None:
            raise last or OSError("no address answered")
        t_tcp = _t.monotonic() - t1
        t_tls = 0.0
        if u.scheme == "https":
            ctx = ssl.create_default_context()
            t2 = _t.monotonic()
            sock = ctx.wrap_socket(sock, server_hostname=host)
            t_tls = _t.monotonic() - t2
        req = (f"GET {path} HTTP/1.1\r\nHost: {host}\r\n"
               f"Accept: application/json\r\nConnection: close\r\n")
        sock.sendall((req + "\r\n").encode())
        t3 = _t.monotonic()
        first = sock.recv(1)
        t_ttfb = _t.monotonic() - t3
        rest = sock.recv(200)
        status = (first + rest).split(b"\r\n", 1)[0].decode(errors="replace")[:24]
        # Drain and close politely; the body's size is not what is being measured.
        try:
            while sock.recv(65536):
                pass
        except Exception:                                          # noqa: BLE001
            pass
        sock.close()
        total = _t.monotonic() - t0
        where = ("tls" if t_tls > max(t_ttfb, t_dns, t_tcp)
                 else "ttfb" if t_ttfb > max(t_dns, t_tcp)
                 else "dns" if t_dns > t_tcp else "tcp")
        return (f"dns={t_dns:.3f} tcp={t_tcp:.3f} tls={t_tls:.3f} ttfb={t_ttfb:.3f} "
                f"total={total:.3f}  [{status}]  the seconds are mostly in: {where}")
    except Exception as e:                                          # noqa: BLE001
        return f"not measured: {type(e).__name__}: {str(e)[:120]}"


def cmd_proof(argv):
    DOC = """Proof that users can work.

    rakhwala.py proof    the register at its own door; one solar_day row written back and read

STEP 1, THE REGISTER: GET /v1/register/devices at this instance's own listener answers 200 with
at least one row. STEP 2, A WRITE READ BACK: the newest solar_day row is got from the store, saved back
unchanged, and got again equal. Nothing
changes value and no device is commanded, so it runs on every ground.

Exit codes: 0 both steps passed; 1 a step failed (the step is named); 2 a need is not set."""
    import argparse
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "api"))
    import ledger
    import solar_day
    from logic import door

    ap = argparse.ArgumentParser(description=DOC,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.parse_args(argv)
    # EACH NEED READ BY ITS LITERAL NAME (an indirect read is invisible to the env emitter).
    needs = (("RAKHWALA_API_BIND", os.environ.get("RAKHWALA_API_BIND")),
             ("KHAJANA_KEY_JOBS", os.environ.get("KHAJANA_KEY_JOBS")),   # pragma: allowlist secret
             ("KHAJANA_URL", os.environ.get("KHAJANA_URL")))
    missing = [n for n, v in needs if not v]
    if missing:
        print("not configured: %s — declared in service.json, placed per ground; no defaults"
              % ", ".join(missing))
        sys.exit(2)
    failed = []

    try:
        # THE DOOR CLIENT IS THE ONE WAY IN (tests-import-scan.py): this program imports no client.
        rows = door._get("/v1/register/devices", "composition", timeout=30)
        # The door answers {"devices": [...], ...} (api/main.py register_devices).
        rows = rows.get("devices") if isinstance(rows, dict) else rows
        ok = isinstance(rows, list) and len(rows) > 0
        print("%-4s step 1 register: GET /v1/register/devices answered %d row(s)"
              % ("ok" if ok else "FAIL", len(rows) if isinstance(rows, list) else 0))
    except (door.Refused, door.Unreachable, door.NotConfigured) as e:
        ok = False
        print("FAIL step 1 register: GET /v1/register/devices: %s" % str(e)[:300])
    if not ok:
        failed.append("register")

    fields = ("day", "ct", "delivered_wh", "received_wh", "delivered_counter_start",
              "delivered_counter_end", "received_counter_start", "received_counter_end",
              "read_start_at", "read_end_at", "tz", "source")
    stores = solar_day.Stores()
    try:
        row = solar_day._one(stores.days, {"order": "-day", "limit": 1}, [])
        if row is None:
            raise ledger.StoreUnavailable("solar_day holds no row to write back")
        mine = {k: row.get(k) for k in fields}
        stores.days.put_day(mine)
        back = solar_day._one(stores.days, {"ct": mine["ct"], "day": mine["day"], "limit": 1}, [])
        same = back is not None and all(str(back.get(k)) == str(mine[k]) for k in fields)
        print("%-4s step 2 write: solar_day %s %s PUT back and read %s"
              % ("ok" if same else "FAIL", mine["ct"], str(mine["day"])[:10],
                 "equal" if same else "DIFFERENT"))
        ok = same
    except ledger.StoreUnavailable as e:
        ok = False
        print("FAIL step 2 write: %s" % str(e)[:300])
    if not ok:
        failed.append("write")

    print("\nstatus: %s" % ("ok" if not failed else "red  failed: %s" % failed))
    sys.exit(1 if failed else 0)


COMMANDS = {
    "solar-day": (cmd_solar_day, "derive each CT's solar_day rows from history"),
    "proof":    (cmd_proof,    "users can work: the register at its own door, a write read back"),
    "identity": (cmd_identity, "ask every reachable device what model and serial it is"),
    "presence": (cmd_presence, "thermostats follow the alarm panel"),
    "timed":    (cmd_timed,    "one device on and off by the clock"),
    "sweep":    (cmd_sweep,    "discover every device on the home's networks"),
    "ups":      (cmd_ups,      "every UPS, read as a fact of the home"),
    "api":      (cmd_api,      "prove a ground can run the service half (--check)"),
    "shades":   (cmd_shades,   "the shades: position, battery, and who cannot be reached"),
    "arrive":   (cmd_arrive,   "a phone reaches home after dark -> the lights"),
    "register": (cmd_register,
                 "publish the whole register to the store"),
    "command-check": (cmd_command_check,
                 "prove every device still takes a command, human-watched, one house, safe no-op"),
    # sys.exit, because the dispatcher discards a bare return. A check that exits 0 while
    # reporting a failure is worse
    # than no check, and this one is meant to gate a build.
}

# WHAT IS ONE HOUSEHOLD'S OWN is in the folder `ours`, where there is one: its commands join these.
if os.path.isdir(os.path.join(os.path.dirname(os.path.abspath(__file__)), "ours")):
    import ours
    COMMANDS.update(ours.COMMANDS)


def _heartbeat(argv, rc):
    """Record that this invocation finished, and with what.

    "Read the scheduler" reports whether a job FIRED, not whether the work FINISHED. Those come
    apart exactly when it matters.

    WHY IT IS HERE AND NOT IN A WRAPPER. A scheduled job may invoke this file directly, and a
    heartbeat in a wrapper that does not run is a guard that reports ok over the bug it was
    written for. So it lives at the one point every invocation passes through.

    WRITTEN ON FAILURE TOO. A heartbeat that appears only on success cannot distinguish
    "it failed" from "it never ran", and those demand different actions. The rc is
    recorded, never judged here.

    NO NEW DEPLOYMENT FACT: `RAKHWALA_VERDICT_DIR` is already handed in. An unset or
    missing directory SKIPS — a heartbeat that is not there must read as "not recorded",
    never as a false "ran" — and a failure to write it can never fail the task it is
    only observing.
    """
    # The KEY is the subcommand plus its first flag, because one subcommand's flags can be
    # different jobs on different cadences (`register --publish` and `register --check`), and
    # one file for both would let a frequent run hide a daily one that has not run in a week.
    key = argv[0] if argv else "?"
    flag = next((a[2:] for a in argv[1:] if a.startswith("--")), None)
    if flag:
        key = f"{key}-{flag}"
    import heartbeat
    heartbeat.write(key, argv=" ".join(argv), rc=rc, finished_at=heartbeat.stamp())


def main():
    # BEFORE ANY SUBCOMMAND RUNS, so the guard covers the eleven of them and every library
    # they import. See the note on redact_secrets: the leak this closes arrived through a
    # vendor's exception message, not through anything written here.
    guard_output()
    # And the same reasoning for volume: a library that logs the same traceback every five
    # minutes buries the one line that matters.
    quiet_repeats()
    if len(sys.argv) < 2 or sys.argv[1] in ("-h", "--help"):
        print(DOC_MAIN.strip())
        print("\nsubcommands:")
        for name, (_, blurb) in COMMANDS.items():
            print("    %-8s %s" % (name, blurb))
        print("\nEach subcommand takes its own flags: rakhwala.py <subcommand> --help")
        sys.exit(0 if len(sys.argv) > 1 else 2)
    name = sys.argv[1]
    if name not in COMMANDS:
        sys.exit("rakhwala.py: unknown subcommand %r — one of: %s"
                 % (name, ", ".join(COMMANDS)))
    # THE ROLE'S NEEDS, BEFORE ANYTHING RUNS. The role is the
    # manifest entry this argv derives; a check reports its own rows and is not refused here.
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "api"))
    import entry as _entry
    import start as _start
    if not _entry.is_check(sys.argv):
        try:
            _start.enforce(_entry.current())
        except _start.RefusedToStart as e:
            print(e.code, file=sys.stderr)
            _heartbeat(sys.argv[1:], 1)
            sys.exit(1)
    # Every subcommand here exits through SystemExit rather than returning — that is
    # deliberate — so the heartbeat is taken off the exit code, and
    # a hard crash is recorded too rather than leaving the last good run standing.
    try:
        COMMANDS[name][0](sys.argv[2:])
    except SystemExit as e:
        rc = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
        if rc == 0 and _VERDICT_UNARMED:
            # The subcommands exit through SystemExit by design, so the unarmed-
            # verdict escalation must live on THIS path too or it never runs.
            print(f"FAIL: {len(_VERDICT_UNARMED)} verdict(s) had nowhere to land "
                  f"({', '.join(_VERDICT_UNARMED)}) — RAKHWALA_VERDICT_DIR is unset or "
                  f"missing, so this watcher watched and could not alert")
            rc = 1
            _heartbeat(sys.argv[1:], rc)
            sys.exit(rc)
        _heartbeat(sys.argv[1:], rc)
        raise
    except BaseException:
        _heartbeat(sys.argv[1:], 70)   # 70 = the program died rather than refused
        raise
    if _VERDICT_UNARMED:
        # A run whose alerting layer was unarmed is NOT a clean run: the
        # readings above are real, and nobody would have been told about a bad one.
        print(f"FAIL: {len(_VERDICT_UNARMED)} verdict(s) had nowhere to land "
              f"({', '.join(_VERDICT_UNARMED)}) — RAKHWALA_VERDICT_DIR is unset or missing "
              f"on this ground, so this watcher watched and could not alert")
        _heartbeat(sys.argv[1:], 1)
        sys.exit(1)
    _heartbeat(sys.argv[1:], 0)


if __name__ == "__main__":
    main()
