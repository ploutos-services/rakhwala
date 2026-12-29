"""The Tizen local wire kind, `wire: http-samsung` — the set's JSON on port 8001, its DIAL door on 8080,
its remote-control websocket on 8002 and its Wake-on-LAN. One request per exchange; nothing is held. A set in standby drops its
NIC, so an unanswered read on this LAN route is the sleeping verdict, never the reach's red.

THREE TRANSPORTS IN ONE KIND, AND THEY ARE ONE SET'S. The driver (`samsung.py`) imports no network
client: the HTTP exchanges go through `HttpWire.send`, a remote key through `remote_key` (one TLS
websocket, the set's pairing token in its query) and the wake through `wake` (one magic packet, UDP).

THE SET'S CERTIFICATE ON 8002 IS ITS OWN, SELF-SIGNED, AND IS NOT VERIFIED: a LAN appliance names no
authority, and the threat model is honest error. The token is the
credential; it travels in the URL's query and nowhere else, and `secrets` substitutes it in every
refusal.
"""
import base64
import json
import os
import socket
import ssl
import struct
import sys
import typing
import urllib.parse

import web_address
import wire
import wire_http

KIND = "http-samsung"
SHAPE = "http"

TIMEOUTS = {'read': 30, 'write': 15}
EXCHANGES = {'read': 1, 'write': 2}
SIGN_IN_EXCHANGES = 0
SESSION_LOST = None
VOLATILES = ()

WS_PORT = 8002
WOL_PORT = 9
CLIENT_NAME = "rakhwala"     # the name the set paired; a token is the set's answer to THIS name


class SamsungWire(wire_http.HttpWire):
    """HttpWire, plus the set's remote key and its wake."""

    def remote_key(self, cls: str, address: str, token: str, key: str) -> typing.Any:
        """One remote key over the set's websocket: connect with the paired name and token, read the
        set's first event, send the key. Returns the event name; raises Unanswered on no answer."""
        web_address.host(address)      # it goes into the Host line below
        timeout = TIMEOUTS[cls]
        name = base64.b64encode(CLIENT_NAME.encode()).decode()
        query = urllib.parse.urlencode({"name": name, "token": token})
        path = "/api/v2/channels/samsung.remote.control?" + query
        self.sent.append((cls, "WS", self.safe(f"wss://{address}:{WS_PORT}{path}")))
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        try:
            raw = socket.create_connection((address, WS_PORT), timeout=timeout)
        except OSError as e:
            raise wire.Unanswered(f"{address}:{WS_PORT} did not answer: {e}") from e
        try:
            s = ctx.wrap_socket(raw, server_hostname=address)
            s.settimeout(timeout)
            nonce = base64.b64encode(os.urandom(16)).decode()
            s.sendall((f"GET {path} HTTP/1.1\r\nHost: {address}:{WS_PORT}\r\n"
                       f"Upgrade: websocket\r\nConnection: Upgrade\r\n"
                       f"Sec-WebSocket-Key: {nonce}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
            head = b""
            while b"\r\n\r\n" not in head:
                got = s.recv(1)
                if not got:
                    raise wire.Unanswered(f"{address}:{WS_PORT} closed during the upgrade")
                head += got
            status = head.split(b"\r\n", 1)[0].decode("latin-1")
            if " 101 " not in status + " ":
                raise wire.Unanswered(f"{address}:{WS_PORT} refused the upgrade: {status}")
            event = (json.loads(_recv_text(s)) or {}).get("event")
            if event == "ms.channel.connect":
                _send_text(s, json.dumps({"method": "ms.remote.control", "params": {
                    "Cmd": "Click", "DataOfCmd": key, "Option": "false",
                    "TypeOfRemote": "SendRemoteKey"}}))
            return event
        except (OSError, ValueError) as e:
            raise wire.Unanswered(f"{address}:{WS_PORT}: {self.secrets(str(e))}") from e
        finally:
            try:
                raw.close()
            except OSError:
                pass   # the exchange is over; a set that is gone cannot be closed

    def wake(self, cls: str, mac: str, address: str) -> typing.Any:
        """One magic packet for `mac`, to the /24's broadcast and to the set's own address. UDP
        carries no answer: the door's read-back is the proof."""
        packet = b"\xff" * 6 + bytes.fromhex(mac.replace(":", "")) * 16
        broadcast = ".".join(address.split(".")[:3] + ["255"])
        self.sent.append((cls, "WOL", f"udp://{broadcast}:{WOL_PORT}"))
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as u:
                u.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                for dest in (broadcast, address):
                    u.sendto(packet, (dest, WOL_PORT))
        except OSError as e:
            raise wire.Unanswered(f"the wake for {mac} could not be sent: {e}") from e
        return broadcast


def _recv_text(s: str | socket.socket) -> typing.Any:
    h = _exact(s, 2)
    n = h[1] & 127
    if n == 126:
        n = struct.unpack(">H", _exact(s, 2))[0]
    elif n == 127:
        n = struct.unpack(">Q", _exact(s, 8))[0]
    return _exact(s, n).decode("utf-8", "replace")


def _exact(s: typing.Any, n: int) -> typing.Any:
    b = b""
    while len(b) < n:
        got = s.recv(n - len(b))
        if not got:
            raise OSError("the set closed the channel")
        b += got
    return b


def _send_text(s: typing.Any, text: str) -> None:
    p = text.encode()
    mask = os.urandom(4)
    n = len(p)
    head = bytes([0x81]) + (bytes([0x80 | n]) if n < 126
                            else bytes([0x80 | 126]) + struct.pack(">H", n))
    s.sendall(head + mask + bytes(c ^ mask[i % 4] for i, c in enumerate(p)))


def new(recorder: 'wire.Recorder | None' = None) -> 'SamsungWire':
    return SamsungWire(sys.modules[__name__], recorder)
