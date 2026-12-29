"""The GREE wire kind, `wire: udp-gree` — JSON over UDP 7000 under AES-GCM, one key per unit
.

THE CIPHER IS THE WIRE'S. The driver (`gree.py`) builds a plaintext pack and reads a plaintext
answer; this module seals it, sends one datagram, receives one and opens it. So the seam — what is
recorded, and what the suite's stand-in answers — is the plaintext, and the device key never
leaves this module. No connection: one datagram each way on a socket per exchange.

V2 IS AES-GCM. The older ECB form still answers a SCAN, which is why an ECB bind attempt times out
and reads as a dead unit rather than as a wrong protocol.
"""
import base64
import json
import socket
import typing

import wire
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

import fault_log

logger = fault_log.logger

KIND = "udp-gree"
SHAPE = "socket"
PORT = 7000

TIMEOUTS = {"read": 30, "write": 30}
EXCHANGES = {"read": 1, "write": 1}
SIGN_IN_EXCHANGES = 0
SESSION_LOST = None
VOLATILES = ()

# The generic key every unit answers a scan with, before it knows you. It is in the vendor's own
# firmware and in every open-source client; it unlocks discovery and nothing else. A constant of
# the kind, not a credential.
GENERIC_KEY = b"a3K8Bx%2r8Y7#xDh"
CONSTANTS = ("GENERIC_KEY",)

# Fixed by the protocol, not chosen by us: the same nonce and additional data on every message.
# Reusing a GCM nonce across messages is a real weakness and it is the vendor's, not ours —
# recorded so the next reader does not "fix" it and lose the ability to talk to the units.
NONCE = bytes.fromhex("5440784449675a516c5e6313")
AAD = b"qualcomm-test"


class UnitFault(wire.Unanswered):
    """The unit answered something this key cannot open, or no pack at all."""


def seal(key: bytes, obj: dict[str, typing.Any]) -> tuple[str, str]:
    enc = AESGCM(key).encrypt(NONCE, json.dumps(obj).encode(), AAD)
    body, tag = enc[:-16], enc[-16:]
    return base64.b64encode(body).decode(), base64.b64encode(tag).decode()


def open_(key: bytes, pack: str, tag: str) -> dict[str, typing.Any]:
    raw = base64.b64decode(pack) + base64.b64decode(tag)
    return json.loads(AESGCM(key).decrypt(NONCE, raw, AAD).decode())


class GreeWire:
    """One unit kind's wire: a plaintext pack in, a plaintext answer out."""

    def __init__(self, recorder: 'wire.Recorder | None' = None) -> None:
        self.recorder = recorder
        self.secrets = wire.Secrets()
        self.sent: list[typing.Any] = []

    def close(self) -> None:
        pass

    def talk(self, cls: str, address: str, key: bytes, pack: dict[str, typing.Any]) -> dict[str, list[typing.Any]]:
        """Seal `pack` under `key`, one datagram each way, the answer opened."""
        timeout = TIMEOUTS[cls]
        self.sent.append((cls, address, dict(pack)))
        body, tag = seal(key, pack)
        envelope = {"cid": "app", "i": 0, "t": "pack", "uid": 0, "tid": pack.get("mac", ""),
                    "pack": body, "tag": tag}
        reply = self._exchange(address, envelope, timeout)
        if "pack" not in reply:
            raise UnitFault(f"{address} answered without a pack")
        try:
            got = open_(key, reply["pack"], reply.get("tag", ""))
        except Exception as e:
            logger.exception("wire_udp_gree: talk")
            raise UnitFault(
                f"{address} answered a pack this key cannot open ({type(e).__name__}). The "
                f"keys are per-device and permanent; a re-bind issues fresh ones.") from e
        if self.recorder is not None:
            self.recorder.keep(json.dumps([KIND, [self.secrets(json.dumps(pack,
                                                                          sort_keys=True))]],
                                          separators=(",", ":")),
                               [{"sent": self.secrets(json.dumps(pack, sort_keys=True)),
                                 "received": self.secrets(json.dumps(got, sort_keys=True))}])
        return got

    def _exchange(self, address: str, envelope: dict[str, typing.Any], timeout: int) -> dict[str, str]:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(timeout)
        try:
            s.sendto(json.dumps(envelope).encode(), (address, PORT))
            raw, _ = s.recvfrom(8192)
        except TimeoutError as e:
            raise wire.Unanswered(
                f"{address}:{PORT} did not answer in {timeout}s. These units are reachable "
                f"only from their own LAN at Layer 2 — a route through a gateway will "
                f"time out exactly like a unit that is switched off.") from e
        except OSError as e:
            raise wire.Unanswered(f"{address}:{PORT}: {e}") from e
        finally:
            s.close()
        try:
            return json.loads(raw.decode())
        except ValueError as e:
            raise wire.Unanswered(f"{address} answered something that is not a GREE "
                                  f"envelope") from e


def new(recorder: 'wire.Recorder | None' = None) -> 'GreeWire':
    return GreeWire(recorder)

