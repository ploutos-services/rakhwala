#!/usr/bin/env python3
"""A box in the house is known by the certificate the home keeps, and by nothing else; every other host by the usual
authorities. Real TLS servers on this machine, each counting the bytes of a request it was given.

    python3 tests-tls-verify.py
"""
import datetime
import ipaddress
import os
import pathlib
import re
import ssl
import subprocess
import sys
import tempfile
import threading
import types

REPO = pathlib.Path(__file__).resolve().parent
sys.path[:0] = [str(REPO / "api"), str(REPO / "tests-fixtures")]

import socket

import enphase
import own_certificate
import wire
import wire_http
import wire_http_enphase
import wire_https_tahoma
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from verdicts import FAILED, check

NOW = datetime.datetime.now(datetime.UTC)
DAY = datetime.timedelta(days=1)
TMP = pathlib.Path(tempfile.mkdtemp(prefix="tls-verify-"))
own_certificate.FOLDER = TMP / "certificates"
own_certificate.FOLDER.mkdir()


def made(name, issuer=None, days=400):
    """(certificate, key): signed by `issuer`, else by itself; for 127.0.0.1, as a public authority would write it."""
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    signer = issuer or (None, key)
    b = (x509.CertificateBuilder().subject_name(subject).issuer_name(issuer[0].subject if issuer else subject)
         .public_key(key.public_key()).serial_number(x509.random_serial_number()).not_valid_before(NOW - 2 * DAY)
         .not_valid_after(NOW + days * DAY).add_extension(x509.BasicConstraints(ca="authority" in name, path_length=None), critical=True)
         .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), critical=False)
         .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
         .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(signer[1].public_key()), critical=False))
    if "authority" in name:
        b = b.add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False, key_encipherment=False, data_encipherment=False,
                                          key_agreement=False, key_cert_sign=True, crl_sign=True, encipher_only=False, decipher_only=False), critical=True)
    return b.sign(signer[1], hashes.SHA256()), key


def pem(cert):
    return cert.public_bytes(serialization.Encoding.PEM).decode()


def serve(pair):
    """(port, the bytes each caller sent after its handshake) of a TLS server with this certificate."""
    f = TMP / f"{pair[0].serial_number}.pem"
    f.write_text(pem(pair[0]) + pair[1].private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                      serialization.NoEncryption()).decode())
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(f)
    door, got = socket.create_server(("127.0.0.1", 0)), []

    def loop():
        while True:
            raw, _ = door.accept()
            raw.settimeout(5)
            try:
                with ctx.wrap_socket(raw, server_side=True) as s:
                    got.append(s.recv(65536))
                    s.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}")
            except OSError:
                got.append(b"")
    threading.Thread(target=loop, daemon=True).start()
    return door.getsockname()[1], got


def ask(module, port, scheme="https"):
    """What the wire of this kind makes of the server: the status, or the refusal."""
    w = wire_http.HttpWire(module)
    w.bearer = "made-up"
    try:
        return w.send("read", "GET", f"{scheme}://127.0.0.1:{port}/setup").status
    except wire.Unanswered as e:
        return e


KEPT, OTHER, AUTHORITY = made("the box"), made("another box"), made("an authority")
SIGNED = made("a public host", AUTHORITY)
(TMP / "machine.pem").write_text(pem(AUTHORITY[0]))
os.environ.update(SSL_CERT_FILE=str(TMP / "machine.pem"))      # what this machine trusts, for this run
kept, other, signed = serve(KEPT), serve(OTHER), serve(SIGNED)
CLOUD = types.ModuleType("a_cloud_kind")
CLOUD.__dict__.update({k: v for k, v in vars(wire_https_tahoma).items() if k.isupper()}, KIND="https-cloud", OWN_CERTIFICATE=False)

for module in (wire_https_tahoma, wire_http_enphase):
    kind = module.KIND
    print(f"\n{kind}")
    got = ask(module, kept[0])
    check("with no file it is refused, by the file's name, and is sent nothing",
          isinstance(got, wire.Unrecognised) and f"{kind}.pem" in str(got) and not any(kept[1]), repr(got))
    own_certificate.file_of(kind).write_text(pem(KEPT[0]))
    check("the box with the kept certificate is answered", ask(module, kept[0]) == 200 and any(kept[1]), kept[1])
    kept[1].clear()
    got = ask(module, other[0])
    check("one with another certificate is refused as that, and is sent nothing",
          isinstance(got, wire.Unrecognised) and "another certificate" in str(got) and not any(other[1]), f"{got!r} {other[1]}")
    got = ask(module, signed[0])
    check("so is one whose certificate an authority of this machine signed", isinstance(got, wire.Unrecognised) and not any(signed[1]), repr(got))
    check("an address that is not https is refused before anything is sent", "not https" in str(ask(module, kept[0], "http")))
    own_certificate.file_of(kind).write_text(pem(OTHER[0]) + pem(KEPT[0]))
    check("a home with two boxes of the kind keeps both in the one file", (ask(module, kept[0]), ask(module, other[0])) == (200, 200))
    other[1].clear()
    kept[1].clear()

print("\nevery other host")
check("a cloud whose certificate an authority signed is answered", ask(CLOUD, signed[0]) == 200)
got = ask(CLOUD, kept[0])
check("one with a certificate of its own making is not, and is sent nothing", isinstance(got, wire.Unanswered) and not any(kept[1]), repr(got))
w = wire_http_enphase.new()
for name in ("LOGIN_URL", "TOKEN_URL"):
    check(f"enphase's {name} is one of them, not the box", w._own_box(getattr(enphase, name)) is False)
check("a name that only begins like it is the box's", w._own_box("https://entrez.enphaseenergy.com.example.org/login") is True)

print("\nthe end of a certificate")
f = own_certificate.file_of("https-tahoma")
for what, days, want in (("one that lasts is good", 400, (True, False)), ("one that ends in its last 60 days is not decided", 59, (True, True)),
                         ("one that has ended is refused", -1, (False, False))):
    f.write_text(pem(KEPT[0]) + pem(made("the box", days=days)[0]))
    check(what, own_certificate.verdict("https-tahoma", NOW)[:2] == want, own_certificate.verdict("https-tahoma", NOW))
f.unlink()
check("no file is refused, by its name", own_certificate.verdict("https-tahoma", NOW)[:2] == (False, False) and f.name in own_certificate.verdict("https-tahoma", NOW)[2])
p = subprocess.run([sys.executable, REPO / "rakhwala.py", "certificate", "127.0.0.1", str(kept[0])], capture_output=True, text=True, timeout=60, check=False)
check("`rakhwala.py certificate` prints what a box shows, and its end", pem(KEPT[0]) in p.stdout and f"ends {NOW + 400 * DAY:%Y-%m-%d}" in p.stdout, p.stdout + p.stderr)

print("\nthe program")
UNCHECKED = re.compile(r"CERT_NONE|verify\s*=\s*False|_create_unverified_context")
# The television's remote: its set shows its certificate only when it is on, and its file is a step of its own.
LEFT = ["api/wire_http_samsung.py"]


def unchecked(sources):
    return sorted(n for n, text in sources.items() if UNCHECKED.search(text))


names = subprocess.run(["git", "-C", REPO, "ls-files", "--cached", "--others", "--exclude-standard", "*.py"], capture_output=True, text=True, check=True).stdout.split()
program = {n: (REPO / n).read_text() for n in names if "tests" not in n}
check("a connection that checks nothing is seen", unchecked({"a.py": "ctx.verify_mode = ssl.CERT_NONE", "b.py": "get(u, verify=False)", "c.py": "ok"}) == ["a.py", "b.py"])
check(f"none of the {len(program)} files makes one, but the television's", len(program) > 100 and unchecked(program) == LEFT, unchecked(program))

print("\nstatus:", "ok" if not FAILED else "FAILED")
sys.exit(1 if FAILED else 0)
