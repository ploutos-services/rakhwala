"""The `api` entry's own process: `rakhwala.py api`.

One process, one event loop, three listeners; no worker count, since one process holds every reach
it owns. `RAKHWALA_API_BIND` is the anonymous listener; the entry listener and the identity
socket are listeners.py's needs. No default in code: unset refuses start by the need's name.

TWO SERVERS ON ONE APP. The server applies one `ssl` to every socket it is handed, so the entry
listener's TLS server follows a primary that serves the rest, runs the lifespan and takes the
signals; either stopping stops the other, so the process never serves without its entry.
"""
import asyncio
import collections.abc
import contextlib
import logging
import os
import socket
import typing

if typing.TYPE_CHECKING:
    import listeners



class NotConfigured(Exception):
    """The bind need, or one of the identity listener's, is unset or unusable."""


def bind() -> tuple[str, int]:
    """(host, port) from the one need, or NotConfigured naming it."""
    v = (os.environ.get("RAKHWALA_API_BIND") or "").strip()
    if not v:
        raise NotConfigured(
            "RAKHWALA_API_BIND is not set — the api's own loopback listener, `host:port`. "
            "There is no default: the process does not start.")
    import listeners
    hp = listeners.host_port(v)
    if hp is None:
        raise NotConfigured(f"RAKHWALA_API_BIND={v!r} is not `host:port` — the process does "
                            f"not start")
    return hp


def config(app: typing.Any, host: str, port: int, protocol: type | None = None) -> typing.Any:
    """The server's configuration: one loop, `http=` the H11Protocol subclass itself — never a
    string, so `auto` is never consulted — and no forwarded header rewrites `client`."""
    import listeners
    import uvicorn
    return uvicorn.Config(app, host=host, port=port, http=protocol or listeners.IdentityProtocol,
                          loop="asyncio", lifespan="on", proxy_headers=False)


def anonymous_socket(host: str, port: int, backlog: int = 2048) -> socket.socket:
    """The anonymous loopback listener, bound and listening."""
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    return socket.create_server((host, port), family=family, backlog=backlog)


def listeners_of() -> tuple[typing.Any, typing.Any, typing.Any, typing.Any, typing.Any, typing.Any, typing.Any]:
    """Every need resolved and the three sockets made, or NotConfigured naming the one that
    refuses."""
    import listeners
    host, port = bind()
    made = []
    try:
        adm = listeners.admission()
        ent = listeners.entry()
        made.append(listeners.make_entry_socket(ent))
        made.append(listeners.make_socket(adm))
    except listeners.NotConfigured as e:
        for s in made:
            s.close()
        raise NotConfigured(str(e)) from e
    try:
        tcp = anonymous_socket(host, port)
    except OSError as e:
        for s in made:
            s.close()
        raise NotConfigured(f"RAKHWALA_API_BIND={host}:{port} could not be bound: {e}") from e
    tls, unix = made
    return ent, adm, tls, unix, tcp, host, port


# The entry listener's own server, and the two run together.
def entry_config(app: typing.Any, ent: 'listeners.Entry') -> typing.Any:
    """The entry server's configuration: the same protocol shape, no lifespan (the primary runs
    it), and TLS from the entry's own context, set after load so the server never builds one."""
    import listeners
    cfg = config(app, ent.host, ent.port, protocol=listeners.bound(ent=ent))
    cfg.lifespan = "off"
    cfg.load()
    cfg.ssl = ent.context
    return cfg


def follower(cfg: typing.Any) -> typing.Any:
    """A server that takes no signals: the primary takes them and stops it."""
    import uvicorn

    class Follower(uvicorn.Server):
        @contextlib.contextmanager
        def capture_signals(self) -> collections.abc.Iterator[None]:
            yield

    return Follower(cfg)


async def serve_both(primary: typing.Any, primary_socks: list[socket.socket], entry_server: typing.Any,
                     entry_socks: list[socket.socket]) -> None:
    """The primary and the entry's server in one loop; either stopping stops the other."""
    def entry_stopped(_task: object) -> None:
        primary.should_exit = True

    task = asyncio.create_task(entry_server.serve(sockets=entry_socks))
    task.add_done_callback(entry_stopped)
    try:
        await primary.serve(sockets=primary_socks)
    finally:
        entry_server.should_exit = True
        await task


def run() -> None:
    """Resolve every need, make the three listeners, log them, and serve until stopped."""
    import listeners
    import main
    import uvicorn

    import request_trace
    ent, adm, tls, unix, tcp, host, port = listeners_of()
    # Each config configures uvicorn's logging anew, so both are built before a line is logged,
    # and the trace prefix goes on after the second.
    cfg = config(main.app, host, port, protocol=listeners.bound(adm))
    entry_cfg = entry_config(main.app, ent)
    request_trace.prefix_logging()
    say = logging.getLogger("uvicorn.error")
    say.info("rakhwala: entry listener on https://%s:%d (admits the certificate CN %s)",
             ent.host, ent.port, ent.identity)
    say.info("rakhwala: identity socket %s (mode %o, gid %d; logic uid %s)", adm.path,
             listeners.MODE, adm.gid, adm.logic if adm.logic is not None else "none — admits nobody")
    say.info("rakhwala: anonymous listener on http://%s:%d", host, port)
    asyncio.run(serve_both(uvicorn.Server(cfg), [unix, tcp], follower(entry_cfg), [tls]))
