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

Each program is a module of its own: a command in `commands`, a rule in `logic`. It is imported when it is
called, so a broken dependency in one breaks no other. The dispatcher hands each one its own arguments.

EVERY SUBCOMMAND ANSWERS --check BY NAME. It is the whole self-diagnosis contract for a non-HTTP
atom; sharing a file must not merge the checks. `rakhwala.py solar-day --check` and
`rakhwala.py ups --check` each report their own prerequisites.

Environment is handed in, never inferred, and there are no defaults — see each subcommand's own
--check for the variables it needs by name.
"""
import os
import sys

import output
from settings_folder import FOLDER
from verdict import UNARMED

DOC_MAIN = __doc__
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "api"))


def cmd_solar_day(argv: list[str]) -> None:
    """One row for each CT and day."""
    from commands import solar_day
    solar_day.run(argv)


def cmd_arrive(argv: list[str]) -> None:
    """A phone reaches home."""
    from logic import arrive
    sys.exit(arrive.run(argv))


def cmd_sweep(argv: list[str]) -> None:
    """Every device on the home's networks."""
    from commands import sweep
    sweep.run(argv)


def cmd_ups(argv: list[str]) -> None:
    """Every home's UPS."""
    from logic import ups
    sys.exit(ups.run(argv))


def cmd_timed(argv: list[str]) -> None:
    """One device on and off by the clock."""
    from logic import timed
    sys.exit(timed.run(argv))


def cmd_presence(argv: list[str]) -> None:
    """The thermostats follow the alarm panel."""
    from logic import presence
    sys.exit(presence.run(argv))


def cmd_api(argv: list[str]) -> None:
    """The server, or whether one can run here."""
    from commands import api
    api.run(argv)


def cmd_shades(argv: list[str]) -> None:
    """The shades, watched and jogged."""
    from logic import shades
    sys.exit(shades.run(argv))


def cmd_identity(argv: list[str]) -> None:
    """What each device is."""
    from commands import identity
    identity.run(argv)


def cmd_command_check(argv: list[str]) -> None:
    """What is tested and when, and the supervised walk."""
    from logic import command_check
    sys.exit(command_check.run(argv))


def cmd_register(argv: list[str]) -> None:
    """The register, saved to the store."""
    from commands import register
    register.run(argv)


def cmd_proof(argv: list[str]) -> None:
    """Users can work."""
    from commands import proof
    proof.run(argv)


def cmd_certificate(argv: list[str]) -> None:
    """What a box in the house shows, for the home to keep."""
    from commands import certificate
    certificate.run(argv)


COMMANDS = {
    "certificate": (cmd_certificate, "print the certificate a box in the house shows, to keep it"),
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
if (FOLDER / "ours").is_dir():
    import ours
    COMMANDS.update(ours.COMMANDS)


def _heartbeat(argv: list[str], rc: int) -> None:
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


def main() -> None:
    # BEFORE ANY SUBCOMMAND RUNS, so the guard covers the eleven of them and every library
    # they import. See the note on redact_secrets: the leak this closes arrived through a
    # vendor's exception message, not through anything written here.
    output.guard_output()
    # And the same reasoning for volume: a library that logs the same traceback every five
    # minutes buries the one line that matters.
    output.quiet_repeats()
    if len(sys.argv) < 2 or sys.argv[1] in ("-h", "--help"):
        print(DOC_MAIN.strip())
        print("\nsubcommands:")
        for name, (_, blurb) in COMMANDS.items():
            print(f"    {name!s:<8} {blurb}")
        print("\nEach subcommand takes its own flags: rakhwala.py <subcommand> --help")
        sys.exit(0 if len(sys.argv) > 1 else 2)
    name = sys.argv[1]
    if name not in COMMANDS:
        sys.exit("rakhwala.py: unknown subcommand {!r} — one of: {}".format(name, ", ".join(COMMANDS)))
    # THE ROLE'S NEEDS, BEFORE ANYTHING RUNS. The role is the
    # manifest entry this argv derives; a check reports its own rows and is not refused here.
    import entry
    import start
    if not entry.is_check(sys.argv):
        try:
            start.enforce(entry.current())
        except start.RefusedToStart as e:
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
        if rc == 0 and UNARMED:
            # The subcommands exit through SystemExit by design, so the unarmed-
            # verdict escalation must live on THIS path too or it never runs.
            print(f"FAIL: {len(UNARMED)} verdict(s) had nowhere to land "
                  f"({', '.join(UNARMED)}) — RAKHWALA_VERDICT_DIR is unset or "
                  f"missing, so this watcher watched and could not alert")
            rc = 1
            _heartbeat(sys.argv[1:], rc)
            sys.exit(rc)
        _heartbeat(sys.argv[1:], rc)
        raise
    except BaseException:
        _heartbeat(sys.argv[1:], 70)   # 70 = the program died rather than refused
        raise
    if UNARMED:
        # A run whose alerting layer was unarmed is NOT a clean run: the
        # readings above are real, and nobody would have been told about a bad one.
        print(f"FAIL: {len(UNARMED)} verdict(s) had nowhere to land "
              f"({', '.join(UNARMED)}) — RAKHWALA_VERDICT_DIR is unset or missing "
              f"on this ground, so this watcher watched and could not alert")
        _heartbeat(sys.argv[1:], 1)
        sys.exit(1)
    _heartbeat(sys.argv[1:], 0)


if __name__ == "__main__":
    main()
