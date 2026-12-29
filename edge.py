"""The listener for a door the public edge calls, such as `arrive`.

It binds RAKHWALA_EDGE_BIND, an address on one leg of its ground. That leg may come up after
the unit starts, and a plain
bind raises EADDRNOTAVAIL until it does: the unit then exhausts its restart limit and the door
stays down until someone starts it by hand.

IP_FREEBIND lets the bind succeed before the address exists. The listener answers as soon as the
address appears, and keeps its socket through a leg that drops and returns. Nothing about who is
admitted changes: the address bound is the one handed in, and no other.
"""
import http.server
import socket
import socketserver

# Linux's value; the socket module names it only on some builds.
IP_FREEBIND = getattr(socket, "IP_FREEBIND", 15)


class _FreeBind(http.server.HTTPServer):
    def server_bind(self) -> None:
        self.socket.setsockopt(socket.IPPROTO_IP, IP_FREEBIND, 1)
        super().server_bind()


class Server(_FreeBind):
    """`arrive`'s listener: one request at a time."""


class ThreadingServer(socketserver.ThreadingMixIn, _FreeBind):
    """A listener that takes several requests at a time."""

    daemon_threads = True
