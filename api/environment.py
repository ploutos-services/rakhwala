"""The store-world guard — whether this copy may read the store it was handed.

The write gate is ownership (api/ownership.py): the owner (`api`) writes only a reach it owns.
What is here is the guard below: a ground that is not production, pointed at production's store,
is production with another name on it.
"""

import os
import sys

ENV_KEY = "RAKHWALA_ENVIRONMENT"
PRODUCTION = "production"


# ── THE STORE THIS COPY MAY READ ────────────────────────────────────────────────
#
# A ground that is not production, pointed at production's store, is not a second environment —
# it is production with another name on it, and the first mistake made there is a real one.
# The guard below exists to make that impossible rather than something to remember.
#
# THE WORLD IS HANDED IN, NEVER INFERRED. This module does not parse a URL and it does not know
# what a staging store's address looks like: production is the only environment name allowed in
# code. The deployment renders KHAJANA_ENVIRONMENT beside KHAJANA_URL,
# naming the world the store belongs to, and the only judgement here is whether two declared
# names are the same string.
# names are the same string.
#
# ABSENCE IS ASYMMETRIC AND THAT IS DELIBERATE. Unset in production is the state every ground is
# in today, and refusing there would take every home down to introduce a check — so it reports
# UNDECLARED and serves. Unset anywhere else is refused, because the dangerous direction is the
# other one: a non-production copy silently reading production's rows. A guard that fails open
# in the direction that can hurt you is the costly one.
STORE_ENV_KEY = "KHAJANA_ENVIRONMENT"


class StoreWorldRefusal(Exception):
    """The store handed to this copy belongs to another world. Named, never worked around."""


def store_world_verdict():
    """(ok, sentence) — whether this copy may read the store it was handed, and why."""
    mine = (os.environ.get(ENV_KEY) or "").strip()
    theirs = (os.environ.get(STORE_ENV_KEY) or "").strip()
    if not mine:
        return False, (f"{ENV_KEY} is unset, so this copy does not know its own world and "
                       f"cannot judge the store it was handed")
    if not theirs:
        if mine == PRODUCTION:
            return True, (f"{STORE_ENV_KEY} is UNDECLARED — production reads production's "
                          f"store, which is the only pairing this ground has ever had, but "
                          f"nothing here proves it. Rendering that value makes this a check "
                          f"instead of an assumption")
        return False, (f"{STORE_ENV_KEY} is UNDECLARED and this copy is {mine!r}, not "
                       f"{PRODUCTION!r}. An undeclared store is refused here precisely because "
                       f"the failure it hides — a non-production copy reading production's "
                       f"rows — is the one that cannot be undone")
    if theirs != mine:
        return False, (f"this copy is {mine!r} and the store it was handed declares itself "
                       f"{theirs!r}. Refused: a ground reading another world's store is that "
                       f"world with a different name on it")
    return True, f"this copy is {mine!r} and so is the store it was handed"


def assert_store_world():
    """Raise unless this copy may read the store it was handed."""
    ok, why = store_world_verdict()
    if not ok:
        raise StoreWorldRefusal(why)
