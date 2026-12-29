"""`rakhwala.py certificate`: what a box in the house shows, for the home to keep."""
import argparse
import sys

import own_certificate

DOC = """The certificate a box shows now, to keep in `certificates/<wire kind>.pem` of the home's settings.

    rakhwala.py certificate <host> <port>

It writes nothing and sends the box nothing but the handshake. Run it on the house's own network, and be sure that it is
the box that answers: whoever answers is trusted from then on."""


def run(argv: list[str]) -> None:
    ap = argparse.ArgumentParser(prog="rakhwala.py certificate", description=DOC, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("host")
    ap.add_argument("port", type=int)
    a = ap.parse_args(argv)
    from cryptography import x509
    try:
        pem = own_certificate.shown(a.host, a.port)
    except OSError as e:
        sys.exit(f"{a.host}:{a.port} showed no certificate: {type(e).__name__}: {e}")
    seen = x509.load_pem_x509_certificate(pem.encode())
    print(f"# {seen.subject.rfc4514_string()}, ends {seen.not_valid_after_utc:%Y-%m-%d}")
    print(pem, end="")
