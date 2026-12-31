#!/usr/bin/env python3
"""rakhwala in a home that does not exist: its devices, its store and its sign-in are pretend, rakhwala is real.

    python3 demo/run.py          starts all of it on this machine; Ctrl-C ends it and leaves nothing behind
    python3 demo/try.py          in another terminal: lists the devices, reads one, commands one, is refused twice
    python3 demo/run.py --try    both, one after the other, and ends

The store is a stand-in that keeps khajana's promises in memory. A home that is kept runs khajana itself.
"""
import datetime
import grp
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import time
import typing
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "demo"), str(ROOT / "api"), str(ROOT / "tests-fixtures")]
WHERE = "127.0.0.1:18090"


def certificates(folder: typing.Any) -> None:
    """An authority, and the pair rakhwala shows to the proxy the demo does not have."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    now = datetime.datetime.now(datetime.UTC)

    def one(name: str, by: typing.Any = None, ca: bool = False) -> typing.Any:
        key = ec.generate_private_key(ec.SECP256R1())
        who = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, name)])
        cert = (x509.CertificateBuilder().subject_name(who).issuer_name(by[0] if by else who).public_key(key.public_key())
                .serial_number(x509.random_serial_number()).not_valid_before(now).not_valid_after(now + datetime.timedelta(days=1))
                .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True).sign(by[1] if by else key, hashes.SHA256()))
        return who, key, cert
    ca = one("demo authority", ca=True)
    _, key, cert = one("rakhwala", by=ca)
    pem = serialization.Encoding.PEM
    (folder / "ca.pem").write_bytes(ca[2].public_bytes(pem))
    (folder / "cert.pem").write_bytes(cert.public_bytes(pem))
    with open(os.open(folder / "key.pem", os.O_WRONLY | os.O_CREAT, 0o600), "wb") as f:
        f.write(key.private_bytes(pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))


def main() -> None:
    import house
    import khajana_stub
    folder = pathlib.Path(tempfile.mkdtemp(prefix="rakhwala-demo-"))
    server = None
    try:
        store, home = khajana_stub.Khajana(), house.House()
        store.env("development")
        certificates(folder)
        reaches = [r["key"] for r in json.loads((ROOT / "devices.json").read_text())["reaches"]]
        env = {**os.environ, "RAKHWALA_OWNS_REACHES": json.dumps(reaches), "RAKHWALA_REACH_DIRECTORY": "{}",
               "RAKHWALA_FRONT_URL": f"http://{WHERE}", "RAKHWALA_API_BIND": WHERE, "RAKHWALA_ENTRY_BIND": "127.0.0.1:18095",
               "RAKHWALA_API_SOCKET": str(folder / "socket"), "RAKHWALA_SOCKET_GROUP": grp.getgrgid(os.getgid()).gr_name,
               "RAKHWALA_ENTRY_IDENTITY": "proxy", "RAKHWALA_ENTRY_CA": str(folder / "ca.pem"), "ESTATE_IDENTITY_DIR": str(folder),
               "RAKHWALA_OIDC_ISSUER": home.issuer, "HUE_KEY": house.KEY, "RAKHWALA_READS": "closed"}
        with open(folder / "log", "w") as log:
            server = subprocess.Popen([sys.executable, str(ROOT / "rakhwala.py"), "api"], env=env, stdout=log, stderr=log)
        for _ in range(300):
            try:
                with urllib.request.urlopen(f"http://{WHERE}/actuator/health", timeout=5) as r:
                    seen = json.load(r)["reaches"]
                if seen and all(x["state"] == "held" for x in seen):          # every gateway was read once
                    break
            except OSError:
                pass   # not up yet; asked again until the time is over
            if server.poll() is not None:
                break
            time.sleep(0.2)
        else:
            server.terminate()
        if server.poll() is not None:
            sys.exit("rakhwala did not start:\n" + (folder / "log").read_text()[-3000:])
        print(f"rakhwala answers at http://{WHERE}/health, and demo/try.py asks it for the rest", flush=True)
        if "--try" in sys.argv[1:]:
            sys.exit(subprocess.run([sys.executable, str(ROOT / "demo" / "try.py")], check=False).returncode)
        print("now, in another terminal: python3 demo/try.py     Ctrl-C ends it", flush=True)
        server.wait()
    except KeyboardInterrupt:
        pass   # Ctrl-C is how a person ends it
    finally:
        if server is not None:
            server.terminate()
            server.wait(20)
        shutil.rmtree(folder, ignore_errors=True)


if __name__ == "__main__":
    main()
