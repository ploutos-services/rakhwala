"""What this process prints or serves of an error carries no credential."""
import re
import typing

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

# A HUE BRIDGE'S KEY IS A STEP OF THE PATH: `/api/<key>/lights`. A key has 40 characters; words such as
# `/api/v2/` and `/web/api/troubleConditions/` are under the 20 asked for here.
_SECRET_PATH = re.compile(r"/api/[A-Za-z0-9_-]{20,}(?=[/?\s'\")]|$)")


def redact_secrets(text: str | None) -> typing.Any:
    """The secret VALUES of a query string and of a path replaced, the names kept. Never raises on odd input."""
    if not text:
        return text
    try:
        return _SECRET_PATH.sub("/api/<redacted>", _SECRET_QUERY.sub(lambda m: f"{m.group(1)}=<redacted>", text))
    except TypeError:
        # A guard that can throw is a guard that takes the output with it.
        return text
