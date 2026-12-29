"""The demo's house: a Hue bridge, a PowerView gateway, a BluOS player and a Tesla wall connector that exist only
here, and a door where people sign in. Each answers as the real one does, for what rakhwala asks of it.

    house = House()            starts them on the loopback
    house.token('operator')    what the sign-in door gives a person who may command; House.token() one who may not
"""
import base64
import http.server
import json
import re
import threading
import time
import typing

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

KEY = "demo-bridge-key"


def lamp(name: str, on: typing.Any, bri: typing.Any) -> dict[str, typing.Any]:
    return {"name": name, "type": "Extended color light", "modelid": "DEMO1", "manufacturername": "Demo",
            "uniqueid": f"00:00:5e:00:53:{len(name):02x}:00:00-0b", "swversion": "1",
            "state": {"on": on, "bri": bri, "ct": 366, "hue": 8000, "sat": 120, "colormode": "ct", "reachable": True},
            "capabilities": {"control": {"ct": {"min": 153, "max": 500}, "colorgamuttype": "C"}}}


def shade(i: int, name: str, room: typing.Any, at: float) -> dict[str, typing.Any]:
    return {"id": i, "ptName": name, "name": base64.b64encode(name.encode()).decode(), "roomId": room, "type": 5,
            "capabilities": 0, "batteryStatus": 3, "signalStrength": -52, "bleName": f"DEMO:{i:04d}",
            "positions": {"primary": at, "secondary": 0, "tilt": 0, "velocity": 0},
            "firmware": {"revision": 3, "subRevision": 0, "build": 1}, "serialNumber": f"demo-{i}"}


class House:
    def __init__(self) -> None:
        self.lamps = {"1": lamp("Hall lamp", False, 120), "2": lamp("Kitchen lamp", True, 254), "3": lamp("Porch light", False, 200)}
        self.rooms = {"1": {"name": "Hall", "type": "Room", "lights": ["1"]}, "2": {"name": "Kitchen", "type": "Room", "lights": ["2"]},
                      "3": {"name": "Porch", "type": "Room", "lights": ["3"]}}
        self.shades = {11: shade(11, "Study shade", 1, 1.0), 12: shade(12, "Bedroom shade", 2, 0.0)}
        self.player = {"state": "pause", "volume": 30, "mute": 0}
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.started = time.monotonic()
        self.doors = [self._door(18091, self.hue), self._door(18092, self.powerview), self._door(11000, self.bluos),
                      self._door(18093, self.tesla), self._door(18094, self.sign_in)]
        self.issuer = "http://127.0.0.1:18094"

    @staticmethod
    def _door(port: int, answer: typing.Any) -> typing.Any:
        class Door(http.server.BaseHTTPRequestHandler):
            def _do(self) -> None:
                n = int(self.headers.get("content-length") or 0)
                body = json.loads(self.rfile.read(n) or b"null") if n else None
                said = answer(self.command, self.path, body)
                raw = said.encode() if isinstance(said, str) else json.dumps(said if said is not None else {}).encode()
                self.send_response(404 if said is None else 200)
                self.send_header("content-type", "text/xml" if isinstance(said, str) else "application/json")
                self.send_header("content-length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
            do_GET = do_PUT = do_POST = _do

            def log_message(self, *_a: object) -> None:
                pass
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", port), Door)
        srv.daemon_threads = True
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        return srv

    def stop(self) -> None:
        for d in self.doors:
            d.shutdown()
            d.server_close()

    # ── the devices ──
    def hue(self, method: str, path: str, body: typing.Any) -> typing.Any:
        parts = path.strip("/").split("/")
        if parts[:1] != ["api"] or len(parts) < 2 or parts[1] != KEY:
            return [{"error": {"type": 1, "address": "/", "description": "unauthorized user"}}]
        what = parts[2:]
        if what == ["config"]:
            return {"name": "Cottage bridge", "modelid": "BSB002", "apiversion": "1.60.0", "bridgeid": "DEMO"}
        if what == ["groups"]:
            return self.rooms
        if what == ["lights"]:
            return self.lamps
        if len(what) >= 2 and what[0] == "lights" and what[1] in self.lamps:
            one = self.lamps[what[1]]
            if method == "PUT" and what[2:] == ["state"]:
                one["state"].update(body)
                if "ct" in body:
                    one["state"]["colormode"] = "ct"
                if "hue" in body or "sat" in body:
                    one["state"]["colormode"] = "hs"
                return [{"success": {f"/lights/{what[1]}/state/{k}": v}} for k, v in body.items()]
            return one
        return None

    def powerview(self, method: str, path: str, body: typing.Any) -> typing.Any:
        path, _, asked = path.partition("?")
        if path == "/home/shades":
            return list(self.shades.values())
        if path == "/home/rooms":
            return [{"id": 1, "ptName": "Study"}, {"id": 2, "ptName": "Bedroom"}]
        if method == "PUT" and path in ("/home/shades/positions", "/home/shades/stop"):
            ids = [int(i) for i in re.findall(r"\d+", asked)]
            for i in ids:
                self.shades[i]["positions"].update((body or {}).get("positions") or {})
            return {"err": 0, "responses": [{"id": i, "err": 0} for i in ids]}
        m = re.fullmatch(r"/home/shades/(\d+)", path)
        return self.shades.get(int(m[1])) if m else None

    def bluos(self, _method: object, path: str, _body: bytes) -> str | None:
        where, _, asked = path.partition("?")
        p = self.player
        if where in ("/Play", "/Pause", "/Stop"):
            p["state"] = {"/Play": "play", "/Pause": "pause", "/Stop": "stop"}[where]
            return f"<state>{p['state']}</state>"
        if where == "/Volume":
            for k, v in re.findall(r"(level|mute)=(\d+)", asked):
                p["volume" if k == "level" else "mute"] = int(v)
            return f"<volume mute=\"{p['mute']}\">{p['volume']}</volume>"
        if where == "/Status":
            return (f"<status><state>{p['state']}</state><volume>{p['volume']}</volume><mute>{p['mute']}</mute>"
                    f"<service>Radio</service><title1>Morning radio</title1><title2>The Invented Quartet</title2>"
                    f"<title3>First Light</title3><secs>42</secs><totlen>300</totlen></status>")
        if where == "/SyncStatus":
            return '<SyncStatus name="Kitchen player" modelName="Demo Node" model="DEMO" brand="Demo" mac="00:00:5E:00:53:0A"/>'
        return None

    def tesla(self, _method: object, path: str, _body: bytes) -> typing.Any:
        return {"/api/1/vitals": {"vehicle_connected": True, "contactor_closed": False, "evse_state": 4, "vehicle_current_a": 0.0,
                                  "grid_v": 231.0, "grid_hz": 50.0, "session_energy_wh": 0.0, "session_s": 900,
                                  "handle_temp_c": 18.0, "current_alerts": [], "uptime_s": int(time.monotonic() - self.started)},
                "/api/1/lifetime": {"energy_wh": 1234567, "charge_starts": 210},
                "/api/1/version": {"part_number": "DEMO-WC3", "serial_number": "DEMO0001", "firmware_version": "1.0"}}.get(path)

    # ── the sign-in door ──
    @staticmethod
    def _b64(b: typing.Any) -> typing.Any:
        return base64.urlsafe_b64encode(b).rstrip(b"=").decode()

    def sign_in(self, _method: object, path: str, _body: bytes) -> typing.Any:
        n = self.key.public_key().public_numbers()
        return {"/.well-known/openid-configuration": {"issuer": self.issuer, "jwks_uri": self.issuer + "/keys"},
                "/keys": {"keys": [{"kty": "RSA", "kid": "demo", "n": self._b64(n.n.to_bytes(256, "big")),
                                    "e": self._b64(n.e.to_bytes(3, "big"))}]},
                "/token/resident": {"token": self.token("operator")}, "/token/visitor": {"token": self.token()}}.get(path)

    def token(self, *roles: typing.Any) -> typing.Any:
        """What a person is given; `roles` is what they may do at rakhwala."""
        claims = {"iss": self.issuer, "aud": ["rakhwala"], "exp": time.time() + 600,
                  "preferred_username": "resident" if roles else "visitor", "resource_access": {"rakhwala": {"roles": list(roles)}}}
        body = ".".join(self._b64(json.dumps(x).encode()) for x in ({"alg": "RS256", "kid": "demo"}, claims))
        return body + "." + self._b64(self.key.sign(body.encode(), padding.PKCS1v15(), hashes.SHA256()))
