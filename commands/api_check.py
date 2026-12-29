"""`rakhwala.py api --check`: Prove a ground can RUN the service half — before anything starts on it.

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
import json
import os
import socket
import typing
import urllib.error
from collections.abc import Collection

import ownership
import register_publish
import start

import fault_log
import homes
from commands.found import Row
from commands.rows import Rows
from settings_folder import FOLDER

logger = fault_log.logger


def run(timeout: float) -> typing.NoReturn:
    # THE CHECK IS THE API'S PROCESS, SO IT HOLDS THE API'S KEY,
    # as main.py sets it for the server. Left False, the check asks for the jobs' key, which the api
    # is not handed.
    register_publish.READ_ONLY = True
    rows = Rows()
    needs(rows)
    holds(rows)
    alarm_portal(rows)
    mailbox(rows)
    gateways(rows, timeout)
    certificates(rows)
    libraries(rows)
    constants(rows)
    from commands import api_check_health
    api_check_health.ask(rows)
    rows.finish()


def needs(rows: Rows) -> None:
    """The environment this entrypoint reads.

    THE LISTS ARE DERIVED, AND TYPED NOWHERE. REQUIRED_NAMES, WANTED_NAMES
    and SHOWN were typed here because service.json once said nothing about WHICH entrypoint
    needs a value. It says so now: every need the api reads carries `required_by: ["api"]`, and
    every credential need carries the `reach` it serves. So:

        required   a need naming `api` whose reach is this instance's own, or that has none
        not-owned  a need naming `api` whose reach this instance does not own — green, by name,
                   in every world: the render withholds it here, by design
        wanted     a need naming `api` that the manifest declares `required: false`
        shown      the value is echoed only for a need whose KIND authenticates nothing — a
                   secret reports as `set`, never as itself

    A need added to or taken from the manifest, or a reach added to or taken from the owned
    set, changes these rows with no edit here.
    """
    try:
        declared = [r for r in json.loads((FOLDER / "service.json").read_text())
                  .get("requires", []) if r.get("key")]
    except (OSError, ValueError) as e:
        # NEVER A BARE EXCEPTION: a check whose job is to report what is
        # wrong reports this too, by name.
        declared = []
        rows.row("manifest:service.json", False,
                 f"cannot be read ({e}) — the lists below are derived from it, so there are none")
    ownership.reset()
    owned = ownership.owned()
    if owned is None:
        rows.row("env:" + ownership.OWNS_NEED, False, "NOT SET — " + (ownership.error() or ""))
        owned = frozenset()
    else:
        rows.row("env:" + ownership.OWNS_NEED, True,
                 "{} reach(es) owned{}".format(len(owned), (": " + ", ".join(sorted(owned)))
                                           if owned else " — this instance writes no device"))
    if ownership.directory() is None and ownership.error() and ownership.DIRECTORY_NEED in (ownership.error() or ""):
        rows.row("env:" + ownership.DIRECTORY_NEED, False, "NOT SET — " + ownership.error())
    # THE OWNED SET AGAINST THE CREDENTIALS RENDERED: red before any gateway opens.
    for p in start.owned_against_rendered(owned, os.environ, declared):
        rows.row("owned:" + p.split()[1], False, p)
    for r in declared:
        if "api" in (r.get("required_by") or []):
            need(rows, r, owned)


def need(rows: Rows, r: Row, owned: Collection[str]) -> None:
    """One need the api reads: its presence, and never its value where it opens something."""
    name, hint = r["key"], (r.get("description") or "declared in service.json")[:150]
    value = os.environ.get(name, "")
    reach = r.get("reach")
    if reach and reach not in owned:
        rows.row("env:" + name, True, f"not-owned — {reach} is not this instance's reach, so its "
                 "credential is not rendered here")
        return
    shown = r.get("kind") in ("config", "service", "path", "mount")
    if r.get("required") is False:
        rows.row("env:" + name, True, ("not set (optional) — " + hint) if not value
                 else (value[:48] if shown else "set"))
        return
    rows.row("env:" + name, bool(value), "NOT SET — " + hint if not value
             else (value[:48] if shown else "set"))


def holds(rows: Rows) -> None:
    """THE HOLDS' NUMBERS: ttl, budget, floor, period, requests a period and a day, red by name over the ceiling or with a
    period at its floor. The lease table is not read here: the lease note is read off the health body."""
    try:
        import estate_store
        import front
        import register_store
        import standing
        all_holds = [register_store._held, estate_store._held, estate_store._leases_held, standing._held_doors]
        owned_now = ownership.owned() or frozenset()
        if not owned_now:
            all_holds += list(front.holds())
        for h in all_holds:
            n = h.numbers()
            red = h.problems()
            rows.row("hold:" + h.name, not red,
                     "ttl {}s, budget {}s, floor {}s, period {}s, {} request(s) a period, {} a day "
                     "(ceiling {}){}".format(n["ttl"], n["budget"], n["floor"], n["period"],
                                         n["requests_per_period"], n["requests_a_day"],
                                         n["ceiling"], ("" if not red else " — " + "; ".join(red))))
    except Exception as e:
        logger.exception("api_check: holds")
        rows.row("holds", False, f"the hold numbers could not be read: {type(e).__name__}: {e}")


def alarm_portal(rows: Rows) -> None:
    """THE ALARM.COM REACH'S CONSTANTS: the mint's deadline, the stream's bound and the cancel limit beside the HTTP library's
    own socket close wait, which it must exceed. Then the numbers of the credentials' mirror, where the household has one."""
    try:
        import wire_adc
        wait = wire_adc.socket_close_wait()
        rows.row("adc:stream", wait is not None and wire_adc.STREAM_CANCEL_LIMIT_SECONDS > wait,
                 f"bound {wire_adc.SOCKET_MAX_SECONDS}s, cancel limit {wire_adc.STREAM_CANCEL_LIMIT_SECONDS}s, socket close wait {wait}s (aiohttp), mint deadline {wire_adc.MINT_DEADLINE_SECONDS}s")
    except Exception as e:
        logger.exception("api_check: alarm_portal")
        rows.row("adc:stream", False, f"{type(e).__name__}: {e}")
    mirror = homes.own("mirror")
    if mirror is not None:
        rows.row("mirror:numbers", True, mirror.numbers())


def mailbox(rows: Rows) -> None:
    """THE MAILBOX THE OWNER'S MINT READS: the newest message the matcher considers, by subject and age — never a code. Only
    where the mailbox is handed."""
    if not os.environ.get("ADC_OTP_GMAIL_JSON"):
        return
    try:
        import otp_mailbox
        rows.row("adc:mailbox", True, otp_mailbox.mailbox_row())
    except OSError as e:
        # A MAILBOX THAT DID NOT ANSWER IS A VENDOR THAT DID NOT ANSWER: INCONCLUSIVE,
        # rc 3, never a rollback.
        # A 4xx is Google refusing the credential, and stays a FAIL.
        if isinstance(e, urllib.error.HTTPError) and e.code < 500:
            rows.row("adc:mailbox", False, f"the mailbox refused the credential: {type(e).__name__}: {str(e)[:200]}")
        else:
            rows.inconclusive.append("adc:mailbox")
            rows.row("adc:mailbox", True, f"the mailbox did not answer: {type(e).__name__}: {str(e)[:200]}")
    except Exception as e:
        logger.exception("api_check: mailbox")
        rows.row("adc:mailbox", False, f"the mailbox did not answer: {type(e).__name__}: {str(e)[:200]}")


def probed(rows: Rows) -> list[tuple[str, str, int, str | None]]:
    """The gateways to try: (kind, address, port, driver). The register opens these on every composition."""
    try:
        # The addresses are the templates' of homes.json, and the port to probe is the driver's own:
        # a TaHoma refuses tcp/80 and answers on 8443, and a check that reports a healthy device as
        # dark is worse than none. Both ship with this build, so the check needs no store.
        import register_store
        drivers = {r["driver"]: r for r in register_store.drivers()}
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
    except Exception as e:
        logger.exception("api_check: probed")
        targets = []
        rows.row("register:overlay", False, f"cannot read the gateways of homes.json — {e}")
    return targets


def gateways(rows: Rows, timeout: float) -> None:
    """Each gateway's answer from this server."""
    # A DEVICE THAT DOES NOT ANSWER IS INCONCLUSIVE, NOT THE GROUND'S RED (the verdict's own
    # contract below: "a vendor or a device did not answer ... rc 3, never a rollback"). On
    # One hung gateway must not roll a deploy back.
    # Only when NO gateway answers is it the ground's network, and red.
    dark = []
    answered = 0
    for kind, address, port, driver in probed(rows):
        try:
            with socket.create_connection((address, port), timeout=timeout):
                rows.row("reach:" + address, True, f"{address} answers on tcp/{int(port)} ({kind})")
            answered += 1
            continue
        except OSError as e:
            refused = e
        dark.append((address, port, refused))
    for address, port, refused in dark:
        ok, inc, detail = dark_reach_row(address, port, refused, answered)
        if inc:
            rows.inconclusive.append("reach:" + address)
        rows.row("reach:" + address, ok, detail)


def dark_reach_row(address: str, port: int, refused: OSError, answered: int) -> tuple[bool, bool, str]:
    """(ok, inconclusive, detail) for a gateway that did not answer `api --check`'s probe: a
    device while `answered` other gateways answer from this ground (rc 3, never a rollback);
    this ground's network, and red, when none does."""
    if answered:
        return True, True, (f"{address} does NOT answer on tcp/{int(port)} ({refused}) — a device, not this ground: {int(answered)} "
                            "other gateway(s) answer from here")
    return False, False, (f"{address} does NOT answer on tcp/{int(port)} ({refused}) — and no gateway answers from this "
                          "ground, so its network is at fault")


def certificates(rows: Rows) -> None:
    """The kept certificate of each kind of box this server speaks to, and its end (own_certificate.py)."""
    import datetime

    import own_certificate
    import register_store
    import seam
    try:
        wires = {r["driver"]: r["wire"] for r in register_store.drivers()}
        kinds = {wires[r["driver"]] for spec in homes.TEMPLATES.values() for r in spec.get("routes", [])
                 if r.get("driver") in wires and ownership.owns(r.get("reach"))}
        for kind in sorted(k for k in kinds if getattr(seam.wire_kind(k), "OWN_CERTIFICATE", False)):
            ok, undecided, detail = own_certificate.verdict(kind, datetime.datetime.now(datetime.UTC))
            if undecided:
                rows.inconclusive.append("certificate:" + kind)
            rows.row("certificate:" + kind, ok, detail)
    except Exception as e:
        logger.exception("api_check: certificates")
        rows.row("certificates", False, f"not read: {type(e).__name__}: {e}")


def libraries(rows: Rows) -> None:
    """The runtime."""
    for mod in ("fastapi", "uvicorn", "jsonschema"):
        try:
            __import__(mod)
            rows.row("py:" + mod, True, "importable")
        except ImportError:   # the row says it
            rows.row("py:" + mod, False, "not installed — api/requirements.txt")


def constants(rows: Rows) -> None:
    """THE GATE'S WINDOW FLOOR, the longest chain of declared ceilings, printed from the named constants so the carrier's
    window can be set above it and never typed; and EACH WIRE MODULE'S TIMEOUT AND EXCHANGE COUNT PER VERB CLASS, AND ITS
    LOGIN TERM, which every ceiling and that floor are computed from."""
    try:
        import standing
        floor, chains = standing.gate_window_floor()
        rows.row("gate:window-floor", True,
                 f"{floor}s — the carrier's gate window on /actuator/health must exceed it ("
                 + ", ".join(f"{k} {v}s" for k, v in chains.items()) + ")")
    except Exception as e:
        logger.exception("api_check: constants")
        rows.row("gate:window-floor", False, f"not computed: {type(e).__name__}: {e}")
    try:
        import ceilings
        for kind, info in ceilings.table().items():
            rows.row("wire:" + kind, True, ", ".join(
                     f"{_c} {_t}s×{_n}" for _c, (_t, _n) in info["classes"].items())
                     + "; login term {}s".format(info["login"]))
    except Exception as e:
        logger.exception("api_check: constants, the wires")
        rows.row("wire:constants", False, f"{type(e).__name__}: {e}")
