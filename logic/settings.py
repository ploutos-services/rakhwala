"""What a rule is told of the home it runs in: its section of `rules.json`. The rule's behaviour is code; its devices, hours and limits
are the file's.

A rule asks for its own section alone, by the names it needs. A setting that is absent stops that
rule at its start and is named; no other rule is touched.
"""
import datetime
import json
import pathlib

import homes

PATH = pathlib.Path(__file__).resolve().parent.parent / "rules.json"


class BadSettings(Exception):
    """rules.json does not say what the rule needs."""


class NoSuchRule(BadSettings):
    """rules.json says nothing of the rule: this home does not run it."""


def of(rule, *needs, path=PATH):
    """The rule's section, once every one of `needs` is in it and holds something."""
    try:
        said = json.loads(pathlib.Path(path).read_text())
    except (OSError, ValueError) as e:
        raise BadSettings(f"{path}: {e}") from e
    mine = said.get(rule)
    if not isinstance(mine, dict):
        raise NoSuchRule(f"{path} says nothing of the rule {rule}")
    missing = [n for n in needs if mine.get(n) in (None, "", [], {})]
    if missing:
        raise BadSettings(f"{path}: the rule {rule} is not told its " + ", ".join(missing))
    home = mine.get("home")
    if "home" in needs and home not in homes.NAMES:
        raise BadSettings(f"{path}: the rule {rule} is for {home!r}, which is no home in homes.json")
    return mine


def hour(rule, name, said):
    """A local time of day written HH:MM."""
    try:
        return datetime.time.fromisoformat(said)
    except (TypeError, ValueError) as e:
        raise BadSettings(f"the rule {rule}: its {name} is {said!r}, not a time written HH:MM") from e
