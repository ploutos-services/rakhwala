"""liveness.py — the declared health route on rakhwala's public doors.

The manifest declares ONE health route, `GET /actuator/health`, and it
is called on EVERY public name the application answers — the api and the arrival
endpoint (arrive). A declared route must answer
wherever it is called, so every door serves it: the same shape as the api's
(`status`, `broken`, `running_commit`, `code_commit`), always 200, `status` DEGRADED naming each prerequisite
by name whose absence makes the door refuse everything. It is open, carries no estate data and
no value, and is never announced.
"""
import json
import typing

from settings_folder import CODE, FOLDER

PATH = "/actuator/health"


def _commit(root: typing.Any = FOLDER) -> str | None:
    """HEAD's commit READ FROM THE FILES, never by running git: these doors run as their own
    users (a uid per role), not the checkout's owner, and git refuses a
    repository another user owns, which would serve `running_commit: null`."""
    try:
        git = root / ".git"
        if git.is_file():   # a submodule: the file says where its git folder is
            git = root / git.read_text().split(":", 1)[1].strip()
        head = (git / "HEAD").read_text().strip()
        if not head.startswith("ref: "):
            return head or None
        ref = head[5:]
        loose = git / ref
        if loose.exists():
            return loose.read_text().strip() or None
        for line in (git / "packed-refs").read_text().splitlines():
            if line.endswith(" " + ref):
                return line.split(" ", 1)[0]
        return None
    except OSError:   # a clone may keep none, and then its commit is not known
        return None


# Captured ONCE, at import, for the same reason as api/actuator.py's: the carrier advances the
# checkout before the restart, so only the value read at load says what is running.
RUNNING_COMMIT = _commit()
# The commit of this code, where a home keeps its files in a repository of its own; else the same one.
CODE_COMMIT = _commit(CODE)


def is_health(path: str) -> bool:
    """True for the health route, with or without a query string."""
    return path.split("?", 1)[0] == PATH


def body(broken: list[typing.Any]) -> bytes:
    """The JSON bytes the route answers with 200; `broken` names each missing prerequisite."""
    return json.dumps({"status": "DEGRADED" if broken else "UP", "broken": list(broken),
                       "running_commit": RUNNING_COMMIT, "code_commit": CODE_COMMIT}).encode()
