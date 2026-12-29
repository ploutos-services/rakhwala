"""`rakhwala.py sweep --check`: what the sweep needs, each by name."""
import os
import subprocess

import estate_publish

import fault_log
from commands.sweep import SITE_ENV, local_networks, told
from sweep_feed import OUI_CSV, fetch_leases, leases_env_names, mikrotik_env
from verdict import verdict

logger = fault_log.logger


def check() -> int:
    """Report our own prerequisites BY NAME.

    Never a bare 'degraded'. Each canonical id in service.json is answered here, and the
    probe runs inside this program because only this program knows what it needs.
    """
    # SWEEP_SITE IS NOT A .env VALUE. Whatever starts the sweep passes it inline, so the real
    # run has it. `--check` run standalone does not, because it is measuring the environment file
    # and this value does not come from one.
    #
    # So this row does not fail when it is unset: asking for a stored binding would be the wrong
    # fix, since one value can then land on several homes and be wrong on some of them, silently,
    # into an append-only feed. A check that asks for the wrong fix is worse than a check that is
    # quiet.
    configured = told()
    results = [*ground_rows(configured), *router_rows(configured), store_row()]
    missing = [c for c, ok, _ in results if not ok]
    for canonical, ok, detail in results:
        print(f"{'ok  ' if ok else 'FAIL'}  {canonical:32} {detail}")
    print(f"\nstatus: {'ok' if not missing else 'degraded'}  missing: {missing}")
    tell(configured, results)
    return 0 if not missing else 1


def ground_rows(configured: str) -> list[tuple[str, bool, str]]:
    """The site this box is told, its networks, the makers' list and the two programs."""
    results = []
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
        found = subprocess.run(["which", binary], capture_output=True, text=True, check=False).stdout.strip()
        results.append((canonical, bool(found), found or f"missing: {binary}"))
    return results


def router_rows(configured: str) -> list[tuple[str, bool, str]]:
    """The router's lease door. Each env's presence by name; the wire is probed only when the config is whole, and the
    password is never echoed. THE SITE DECIDES WHICH THREE NAMES ARE EVEN ASKED ABOUT: with no site handed in there is
    nothing to check, and saying one site is unset would be inventing a site."""
    if not configured:
        # NOT EXERCISED IS NOT A FAILURE: reporting it as one makes this check permanently red on
        # every ground that is not a sweep site. A check that is red by construction teaches its
        # readers to ignore reds, which is the whole value of the instrument.
        #
        # So the row states the condition and passes. It cannot hide a real gap: when a
        # site IS handed in, the branch above asks for that site's three names BY NAME and
        # fails on each absence — which is the only ground where those names mean anything.
        return [("env:MIKROTIK_<SITE>_*", True,
                 ("NOT EXERCISED — which three names apply depends on the site, and "
                 "no site is handed in here (see the SWEEP_SITE row above). On a "
                 "sweep ground the site arrives inline and each of its three names "
                 "is checked and failed individually."))]
    results = []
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
    if not missing:
        rows, err = fetch_leases(configured)
        results.append(("platform:mikrotik-rest",
                        err is None,
                        f"{len(rows)} leases" if err is None else err))
    return results


def store_row() -> tuple[str, bool, str]:
    """The publish half — an unattended run is only as good as its ability to write the store. Asked the way the publish
    asks it: a read of the feed it merges onto."""
    try:
        held = estate_publish.read_rows(sets=["sweep_macs"]).get("sweep_macs")
        return ("store:sweep-macs", held is not None,
                f"{len(held)} MAC(s) in ha_sweep_mac" if held is not None
                else "the store answered without the sweep_macs set")
    except Exception as e:   # named, never a traceback
        logger.exception("sweep_check: store_row")
        return ("store:sweep-macs", False, f"{type(e).__name__}: {str(e)[:240]}")


def tell(configured: str, results: list[tuple[str, bool, str]]) -> None:
    """Alert on what is missing, where an alert can go."""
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
    if not os.environ.get("RAKHWALA_VERDICT_DIR"):
        return
    # `configured` is the site this check already read, through `told`. Reading
    # os.environ.get("SWEEP_SITE") here instead would make `rakhwala.py env` DECLARE
    # that variable — and it must never be declared: it is per RUN, not per ground,
    # and generate-env.py refuses to render a .env without a declared-required value.
    subject = f"sweep-{(configured or 'unsited').lower()}"
    red = [f"{c} — {d}" for c, ok, d in results if not ok]
    if red:
        verdict(subject, "BAD", "sweep --check is degraded and this job cannot publish: " + "; ".join(red))
    else:
        verdict(subject, "OK")
