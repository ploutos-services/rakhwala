"""Admission at the process: the entry listener, the identity socket and the anonymous listener.

THREE LISTENERS, ALL MADE BY THIS PROCESS. The entry listener is TLS on loopback at
`RAKHWALA_ENTRY_BIND`: the edge presents its own estate identity as a client certificate, chained to
the CA in `RAKHWALA_ENTRY_CA` with the CN in `RAKHWALA_ENTRY_IDENTITY`, and only there is a
forwarded `X-Client-Identity` honoured. THE ENTRY IS TOLD BY A KEY IT HOLDS, NEVER BY THE UID IT
RUNS AS: a uid means one program only on a ground where nothing else runs as it, and a ground that
serves other applications runs them as nginx's own user. The identity socket is a unix
socket whose peer uid the process verifies on every connection; it admits the logic role alone.
The anonymous listener is the loopback port at `RAKHWALA_API_BIND` (serve.py). The server touches no
mode of a socket it is handed and logs no listening line for one, so the process logs its
listeners itself.

THE VERDICT IS SET IN A PROTOCOL SUBCLASS. `IdentityProtocol` extends uvicorn's `H11Protocol` and,
after the parent's `connection_made`, sets `client` to the verdict and `server` to the listener.
On the entry listener it reads the peer certificate's CN from the TLS transport: the handshake
already refused a peer with no certificate or another chain, and a CN other than the entry's is
refused here. On an `AF_UNIX` connection it reads `SO_PEERCRED`. Each request's scope copies both.
The verdict is a `(str, int)` pair, `("entry", 0)` or `("logic", uid)`, because the access log
formats `client` as host and port. On the anonymous listener nothing is set, so no verdict there is
the entry's.

A PEER A LISTENER DOES NOT ADMIT IS REFUSED BEFORE ITS HEADER IS READ: a written HTTP answer whose
reason is `not-admitted`, `connection: close`, the server half-closing before it closes. Nothing
the peer sent is parsed.

THE SOCKET'S ONE PEER. The logic's uid, mapped to `rakhwala@<own world>` with every header ignored;
unset or equal to the door's own uid, the socket admits nobody, because a shared uid would admit
every job on the ground as `rakhwala@<world>`.

THE NEEDS, each read by its literal: `RAKHWALA_ENTRY_BIND`, `RAKHWALA_ENTRY_IDENTITY`,
`RAKHWALA_ENTRY_CA` and `ESTATE_IDENTITY_DIR` (the entry listener's own pair) for the entry;
`RAKHWALA_API_SOCKET` (the path), `RAKHWALA_SOCKET_GROUP` and `RAKHWALA_LOGIC_USER`
(`required: false`) for the socket. A user or group is handed by name and resolved to its number at
start; a name the box does not know refuses start by name.
"""
import grp
import json
import logging
import os
import pwd
import socket
import ssl
import stat
import struct
import typing

from uvicorn.protocols.http.h11_impl import H11Protocol

SOCKET_NEED = "RAKHWALA_API_SOCKET"
ENTRY_BIND_NEED = "RAKHWALA_ENTRY_BIND"
ENTRY_IDENTITY_NEED = "RAKHWALA_ENTRY_IDENTITY"
ENTRY_CA_NEED = "RAKHWALA_ENTRY_CA"
PAIR_NEED = "ESTATE_IDENTITY_DIR"
GROUP_NEED = "RAKHWALA_SOCKET_GROUP"
LOGIC_NEED = "RAKHWALA_LOGIC_USER"

# The socket's mode, set after bind: the umask applies at bind.
MODE = 0o660

ENTRY = "entry"
LOGIC = "logic"

# This application's own name, the identity a logic peer is admitted as (ownership.SELF).
SELF = "rakhwala"

log = logging.getLogger("rakhwala.listeners")


class NotConfigured(Exception):
    """A need the identity listener reads at start is unset, unknown or contradictory. Named."""


def own_uid() -> int:
    """The door's own uid. One function, so the suite — the door and the logic peer under one
    uid — replaces it under every proof at the identity socket."""
    return os.getuid()


def _need(name: str, value: str | None, why: str) -> str:
    v = (value or "").strip()
    if not v:
        raise NotConfigured(f"{name} is not set — {why}. There is no default: the "
                            f"process does not start.")
    return v


def _uid_of(name: str, user: str) -> int:
    try:
        return pwd.getpwnam(user).pw_uid
    except KeyError:
        raise NotConfigured(f"{name}={user!r} names a user this box does not know — the process "
                            f"does not start") from None


def socket_path() -> str:
    """The identity socket's path, or NotConfigured naming the need."""
    return _need(SOCKET_NEED, os.environ.get("RAKHWALA_API_SOCKET"),
                 "the identity socket's path")


def socket_group() -> int:
    """The socket's group number: a group this process is in, or NotConfigured naming the need.
    A non-root process gives a socket only a group it belongs to."""
    name = _need(GROUP_NEED, os.environ.get("RAKHWALA_SOCKET_GROUP"),
                 "the dedicated group holding the api's user and the logic's user")
    try:
        gid = grp.getgrnam(name).gr_gid
    except KeyError:
        raise NotConfigured(f"{GROUP_NEED}={name!r} names a group this box does not know — the "
                            f"process does not start") from None
    if gid != os.getgid() and gid not in os.getgroups():
        raise NotConfigured(f"{GROUP_NEED}={name!r} is a group this process is not in, so it "
                            f"cannot give the socket that group — the process does not start")
    return gid


class Admission:
    """Who the identity socket admits: the logic's uid, or nobody."""

    def __init__(self, path: str, gid: int, logic: int | None) -> None:
        self.path = path
        self.gid = gid
        self.logic = logic

    def verdict(self, uid: int) -> tuple[str, int] | None:
        """`("logic", uid)`, or None for a peer the socket refuses."""
        if self.logic is not None and uid == self.logic:
            return (LOGIC, uid)
        return None


def admission() -> 'Admission':
    """Every need the identity socket reads, resolved — or NotConfigured naming the one that
    refuses. Called before the server starts."""
    path = socket_path()
    gid = socket_group()
    logic = None
    logic_user = (os.environ.get("RAKHWALA_LOGIC_USER") or "").strip()
    if logic_user:
        logic = _uid_of(LOGIC_NEED, logic_user)
        if logic == own_uid():
            # A shared uid would admit every job on the ground as rakhwala@<world>: nobody.
            logic = None
    return Admission(path, gid, logic)


# The entry listener: admitted by the certificate the edge presents.
class Entry:
    """Who the entry listener admits: a peer presenting `identity` as its certificate's CN, chained
    to the CA the context trusts. `context` serves with the door's own pair."""

    def __init__(self, host: str, port: int, identity: str, context: ssl.SSLContext) -> None:
        self.host = host
        self.port = port
        self.identity = identity
        self.context = context

    def verdict(self, peercert: dict[str, typing.Any]) -> tuple[str, int] | None:
        """`("entry", 0)` for the entry's certificate, or None."""
        return (ENTRY, 0) if cn_of(peercert) == self.identity else None


def cn_of(peercert: dict[str, typing.Any]) -> str | None:
    """The subject CN of a certificate as `getpeercert()` returns it, or None."""
    for rdn in (peercert or {}).get("subject") or ():
        for k, v in rdn:
            if k == "commonName":
                return v
    return None


def entry_bind() -> tuple[str, int]:
    """(host, port) of the entry listener, or NotConfigured naming the need."""
    v = _need(ENTRY_BIND_NEED, os.environ.get("RAKHWALA_ENTRY_BIND"),
              "the entry listener's loopback `host:port`")
    hp = host_port(v)
    if hp is None:
        raise NotConfigured(f"{ENTRY_BIND_NEED}={v!r} is not `host:port` — the process does not "
                            f"start")
    return hp


def host_port(v: str) -> tuple[str, int] | None:
    """(host, port) from `host:port` (a bracketed IPv6 host allowed), or None."""
    host, sep, port = v.rpartition(":")
    host = host.strip("[]")
    if not sep or not host or not port.isdigit() or not 0 < int(port) < 65536:
        return None
    return host, int(port)


# Its TLS context: the door's own pair, and the one CA the entry chains to.
def entry_context() -> ssl.SSLContext:
    """The entry listener's TLS context: served with the door's own pair, a client certificate
    required and chained to the CA in RAKHWALA_ENTRY_CA alone — never the system store, which
    trusts public CAs. NotConfigured naming the need that refuses."""
    ca = _need(ENTRY_CA_NEED, os.environ.get("RAKHWALA_ENTRY_CA"),
               "the CA file the entry's certificate chains to, and only it")
    pair = _need(PAIR_NEED, os.environ.get("ESTATE_IDENTITY_DIR"),
                 "the directory holding this application's own cert.pem and key.pem")
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.verify_mode = ssl.CERT_REQUIRED
    try:
        ctx.load_verify_locations(cafile=ca)
    except (OSError, ssl.SSLError) as e:
        raise NotConfigured(f"{ENTRY_CA_NEED}={ca!r} could not be read as a CA file: {e} — the "
                            f"process does not start") from e
    if not ctx.get_ca_certs():
        raise NotConfigured(f"{ENTRY_CA_NEED}={ca!r} holds no CA certificate — the process does "
                            f"not start")
    cert, key = os.path.join(pair, "cert.pem"), os.path.join(pair, "key.pem")
    try:
        ctx.load_cert_chain(cert, key)
    except (OSError, ssl.SSLError) as e:
        raise NotConfigured(f"{PAIR_NEED}={pair!r}: its cert.pem and key.pem could not be loaded "
                            f"as this door's pair: {e} — the process does not start") from e
    return ctx


def entry() -> 'Entry':
    """The entry listener's needs, resolved before the server starts — or NotConfigured naming
    the first one missing or unusable."""
    host, port = entry_bind()
    identity = _need(ENTRY_IDENTITY_NEED, os.environ.get("RAKHWALA_ENTRY_IDENTITY"),
                     "the CN of the estate identity the edge presents, whose forwarded "
                     "X-Client-Identity the entry listener honours")
    return Entry(host, port, identity, entry_context())


def make_entry_socket(ent: 'Entry', backlog: int = 2048) -> socket.socket:
    """The entry listener's socket, bound and listening; TLS is the server's, from the context."""
    family = socket.AF_INET6 if ":" in ent.host else socket.AF_INET
    try:
        return socket.create_server((ent.host, ent.port), family=family, backlog=backlog)
    except OSError as e:
        raise NotConfigured(f"{ENTRY_BIND_NEED}={ent.host}:{ent.port} could not be bound: {e} — "
                            f"the process does not start") from e


def make_socket(adm: 'Admission', backlog: int = 2048) -> socket.socket:
    """The identity socket: bound at the path, mode 0660 and the group set AFTER bind, listening.
    A stale socket file at the path is replaced; anything else there refuses start by name."""
    path = adm.path
    try:
        st = os.lstat(path)
    except FileNotFoundError:   # nothing at the path, so nothing to replace
        st = None
    if st is not None:
        if not stat.S_ISSOCK(st.st_mode):
            raise NotConfigured(f"{SOCKET_NEED}={path!r} exists and is not a socket — the "
                                f"process does not start")
        os.unlink(path)
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        s.bind(path)
        os.chmod(path, MODE)
        os.chown(path, -1, adm.gid)
        s.listen(backlog)
    except OSError as e:
        s.close()
        raise NotConfigured(f"{SOCKET_NEED}={path!r} could not be made: {e} — the process does "
                            f"not start") from e
    return s


def peer_uid(sock: typing.Any) -> int:
    """The uid at the other end of a unix connection."""
    raw = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
    _pid, uid, _gid = struct.unpack("3i", raw)
    return uid


# Refusal and the verdict, on every listener.
def refusal_bytes(uid: int | None = None, cn: str | None = None) -> bytes:
    if cn is not None or uid is None:
        why = (f"the certificate {cn!r} is not the entry's — the entry listener admits the edge's "
               f"own identity alone, and refuses every other before its header is read")
    else:
        why = (f"uid {uid} is not a peer this socket admits — it admits the logic role by uid, "
               f"and refuses every other before its header is read")
    body = json.dumps({"detail": {
        "accepted": False, "reason": "not-admitted", "detail": why}}).encode()
    return (b"HTTP/1.1 403 not-admitted\r\ncontent-type: application/json\r\n"
            + f"content-length: {len(body)}\r\n".encode()
            + b"connection: close\r\n\r\n" + body)


class IdentityProtocol(H11Protocol):
    """uvicorn's h11 protocol, with the verdict set after the parent's `connection_made`. The
    server is built with `http=` this class itself (or its bound subclass), never a string."""

    admission: typing.Any = None
    entry: typing.Any = None
    _refused = False

    def connection_made(self, transport: typing.Any) -> None:
        super().connection_made(transport)
        tls = transport.get_extra_info("ssl_object")
        if tls is not None:
            ent = self.entry
            self.server = ("entry", ent.port if ent is not None else 0)
            cn = cn_of(tls.getpeercert())
            verdict = ent.verdict(tls.getpeercert()) if ent is not None else None
            if verdict is None:
                log.info("entry listener: refused certificate %r before its header", cn)
                self._refuse(transport, ("refused", 0), refusal_bytes(cn=cn or ""))
                return
            self.client = verdict
            return
        sock = transport.get_extra_info("socket")
        if sock is None or sock.family != socket.AF_UNIX:
            return
        uid = peer_uid(sock)
        adm = self.admission
        self.server = (adm.path if adm is not None else "identity", 0)
        verdict = adm.verdict(uid) if adm is not None else None
        if verdict is None:
            log.info("identity socket: refused uid %d before its header", uid)
            self._refuse(transport, ("refused", uid), refusal_bytes(uid))
            return
        self.client = verdict

    def _refuse(self, transport: typing.Any, client: tuple[str, int], answer: bytes) -> None:
        self._refused = True
        self.client = client
        transport.write(answer)
        if transport.can_write_eof():
            transport.write_eof()
        transport.close()

    def data_received(self, data: bytes) -> None:
        if self._refused:
            return
        super().data_received(data)


def bound(adm: 'Admission | None' = None, ent: 'Entry | None' = None) -> type:
    """The protocol class for one listener's admission — the subclass a server is built with."""
    return type("IdentityProtocol", (IdentityProtocol,), {"admission": adm, "entry": ent})


def identity_of(client: typing.Any, header: str, world: str) -> str | None:
    """The admitted identity a request carries, from its scope's `client` verdict: the entry's
    forwarded header, the logic's own name in its own world, or None — no verdict is the entry's
    on the anonymous listener, so every header typed there is ignored."""
    if not isinstance(client, (tuple, list)) or not client:
        return None
    if client[0] == ENTRY:
        return (header or "").strip() or None
    if client[0] == LOGIC:
        return f"{SELF}@{world}"
    return None
