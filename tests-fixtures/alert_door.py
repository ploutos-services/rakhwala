"""The stub alert door the suite posts to.

A local HTTPS listener that REQUIRES a client certificate, both minted by the test with the
`openssl` CLI — a CA, the door's leaf for 127.0.0.1, and a client pair in a directory shaped as
ALERT_IDENTITY_DIR (cert.pem, key.pem). Its CA reaches the client by SSL_CERT_FILE: `env()` sets it
in this process, and `environ()` returns it for a subprocess. Every POST to /api/v2/alerts is
kept; the answer's status is the test's to set — one `status` for every post, or `answers`, a
list taken in order with the last repeated.

Nothing in the application imports this.

    import alert_door
    d = alert_door.AlertDoor(); d.env()     # ALERTS_API_URL, ALERT_IDENTITY_DIR, SSL_CERT_FILE
    ... d.alerts                            # every alert posted, in order
"""
import http.server
import json
import os
import ssl
import subprocess
import tempfile
import threading


def _openssl(*args, cwd):
    subprocess.run(["openssl", *args], cwd=cwd, check=True, capture_output=True)


def mint(where):
    """A CA, the door's leaf (127.0.0.1) and a client pair under `where`; returns their paths."""
    _openssl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", "/CN=suite-ca",
             "-addext", "basicConstraints=critical,CA:TRUE",
             "-addext", "keyUsage=critical,keyCertSign,cRLSign",
             "-keyout", "ca.key", "-out", "ca.pem", cwd=where)
    # PYTHON VERIFIES STRICTLY: the leaves carry key usage and both key identifiers.
    leaf = ("keyUsage=critical,digitalSignature,keyEncipherment\n"
            "subjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid\n")
    for name, cn, ext in (("door", "127.0.0.1", leaf + "subjectAltName=IP:127.0.0.1\n"
                                                       "extendedKeyUsage=serverAuth"),
                          ("client", "rakhwala-alert@suite", leaf + "extendedKeyUsage=clientAuth")):
        _openssl("req", "-newkey", "rsa:2048", "-nodes", "-subj", f"/CN={cn}",
                 "-keyout", f"{name}.key", "-out", f"{name}.csr", cwd=where)
        with open(os.path.join(where, f"{name}.ext"), "w") as fh:
            fh.write(ext + "\n")
        _openssl("x509", "-req", "-in", f"{name}.csr", "-CA", "ca.pem", "-CAkey", "ca.key",
                 "-CAcreateserial", "-days", "2", "-extfile", f"{name}.ext",
                 "-out", f"{name}.pem", cwd=where)
    ident = os.path.join(where, "identity")
    os.makedirs(ident)
    os.replace(os.path.join(where, "client.pem"), os.path.join(ident, "cert.pem"))
    os.replace(os.path.join(where, "client.key"), os.path.join(ident, "key.pem"))
    return {"ca": os.path.join(where, "ca.pem"), "cert": os.path.join(where, "door.pem"),
            "key": os.path.join(where, "door.key"), "identity": ident}


class _Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):                                      # noqa: N802
        rig = self.server.rig
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        peer = self.connection.getpeercert() or {}
        cn = dict(x[0] for x in peer.get("subject", ())).get("commonName")
        with rig.lock:
            rig.posts.append({"path": self.path, "cn": cn, "body": json.loads(body or b"null")})
            code = rig.answers.pop(0) if len(rig.answers) > 1 else (
                rig.answers[0] if rig.answers else rig.status)
        self.send_response(code)
        self.send_header("Content-Length", "0")
        self.end_headers()


class AlertDoor:
    def __init__(self):
        self.dir = tempfile.mkdtemp(prefix="alert-door-")
        self.paths = mint(self.dir)
        self.posts, self.status, self.lock = [], 200, threading.Lock()
        # A per-post answer list: statuses taken in order, the last repeated; empty
        # means every post answers `status`.
        self.answers = []
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(self.paths["cert"], self.paths["key"])
        ctx.load_verify_locations(self.paths["ca"])
        ctx.verify_mode = ssl.CERT_REQUIRED
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.srv.socket = ctx.wrap_socket(self.srv.socket, server_side=True)
        self.srv.rig = self
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"https://127.0.0.1:{self.srv.server_port}"

    def environ(self):
        return {"ALERTS_API_URL": self.url, "ALERT_IDENTITY_DIR": self.paths["identity"],
                "SSL_CERT_FILE": self.paths["ca"]}

    def env(self):
        os.environ.update(self.environ())

    @property
    def alerts(self):
        with self.lock:
            return [a for p in self.posts for a in (p["body"] or [])]

    def clear(self):
        with self.lock:
            self.posts.clear()

    def stop(self):
        self.srv.shutdown()
        self.srv.server_close()
