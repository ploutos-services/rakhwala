"""The certificate of a box in the house, where no authority a machine trusts has signed it: the home keeps it, and it is
all that TLS trusts for that box.

`certificates/<wire kind>.pem` in the home's settings holds one certificate for each box of that kind. The box shows it to
every caller, so it is no secret; it names the box, so it is the home's own. `rakhwala.py certificate <host> <port>` prints
what a box shows now.
"""
import datetime
import pathlib
import ssl

import wire

import settings_folder

FOLDER = settings_folder.FOLDER / "certificates"
SOON = datetime.timedelta(days=60)


def file_of(kind: str) -> pathlib.Path:
    return FOLDER / f"{kind}.pem"


def context(kind: str) -> ssl.SSLContext:
    """A TLS context that trusts the kept certificates of `kind` and nothing else. It starts empty: with the name unchecked,
    for the box carries another, a machine's own authorities would let any public certificate pass."""
    path = file_of(kind)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN      # the one kept is the end of the chain, whoever signed it
    try:
        ctx.load_verify_locations(cafile=path)
    except (OSError, ssl.SSLError) as e:
        raise wire.Unrecognised(f"{path} holds no certificate to know the box by ({type(e).__name__}): nothing was sent") from e
    return ctx


def first_end(kind: str) -> datetime.datetime:
    """When the first of the kept certificates ends."""
    from cryptography import x509
    return min(c.not_valid_after_utc for c in x509.load_pem_x509_certificates(file_of(kind).read_bytes()))


def verdict(kind: str, now: datetime.datetime) -> tuple[bool, bool, str]:
    """(good, not decided, what was seen) of the file of `kind`, for `api --check`."""
    try:
        end = first_end(kind)
    except (OSError, ValueError) as e:
        return False, False, f"{file_of(kind)} holds no certificate ({type(e).__name__}): the box is not spoken to"
    if end <= now:
        return False, False, f"a certificate in {file_of(kind)} ended on {end:%Y-%m-%d}: the box is not spoken to"
    return True, end - now < SOON, f"the kept certificate ends on {end:%Y-%m-%d}"


def shown(host: str, port: int, timeout: float = 15) -> str:
    """The certificate the box shows now, as PEM. Nothing is sent to it but the handshake."""
    return ssl.get_server_certificate((host, port), timeout=timeout)
