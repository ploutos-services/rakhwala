"""The phases of one store request."""
import socket
import ssl
import time
import urllib.parse

import fault_log

logger = fault_log.logger
went_on_logger = fault_log.went_on_logger


def probe(url: str, timeout: float = 30.0) -> str:
    """curl's five timers, from this process, against a door it already calls.

    Returns one line: dns/tcp/tls/ttfb/total and the status. Never raises — it is an
    instrument inside a check, and an instrument that can take the check down is worse than
    no instrument.
    """
    try:
        u = urllib.parse.urlsplit(url)
        host = u.hostname
        port = u.port or (443 if u.scheme == "https" else 80)
        path = u.path + (("?" + u.query) if u.query else "")
        t0 = time.monotonic()
        addrs = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
        t_dns = time.monotonic() - t0
        # EVERY ADDRESS THE NAME RESOLVES TO, in order, as a client library would: `localhost`
        # answers ::1 first on this box and the store listens on 127.0.0.1 alone.
        sock, t1, last = None, time.monotonic(), None
        for family, socktype, proto, _canon, sockaddr in addrs:
            try:
                sock = socket.socket(family, socktype, proto)
                sock.settimeout(timeout)
                t1 = time.monotonic()
                sock.connect(sockaddr)
                break
            except OSError as e:
                last, sock = e, None
        if sock is None:
            raise last or OSError("no address answered")
        t_tcp = time.monotonic() - t1
        t_tls = 0.0
        if u.scheme == "https":
            ctx = ssl.create_default_context()
            t2 = time.monotonic()
            sock = ctx.wrap_socket(sock, server_hostname=host)
            t_tls = time.monotonic() - t2
        req = (f"GET {path} HTTP/1.1\r\nHost: {host}\r\n"
               f"Accept: application/json\r\nConnection: close\r\n")
        sock.sendall((req + "\r\n").encode())
        t3 = time.monotonic()
        first = sock.recv(1)
        t_ttfb = time.monotonic() - t3
        rest = sock.recv(200)
        status = (first + rest).split(b"\r\n", 1)[0].decode(errors="replace")[:24]
        # Drain and close politely; the body's size is not what is being measured.
        try:
            while sock.recv(65536):
                pass
        except Exception:
            went_on_logger.exception("store_phases: probe")
        sock.close()
        total = time.monotonic() - t0
        where = ("tls" if t_tls > max(t_ttfb, t_dns, t_tcp)
                 else "ttfb" if t_ttfb > max(t_dns, t_tcp)
                 else "dns" if t_dns > t_tcp else "tcp")
        return (f"dns={t_dns:.3f} tcp={t_tcp:.3f} tls={t_tls:.3f} ttfb={t_ttfb:.3f} "
                f"total={total:.3f}  [{status}]  the seconds are mostly in: {where}")
    except Exception as e:
        logger.exception("store_phases: probe")
        return f"not measured: {type(e).__name__}: {str(e)[:120]}"
