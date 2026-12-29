"""The base of the small doors that are not the API: each door is a row that names who may use it, and no request reaches
a handler before its row's policy has answered.

    class Handler(door_server.Handler):
        doors = (Door("POST", any_path, signed, take, body=MAX), ...)

A policy is `policy(handler, body)` and answers None, or a Refused. A row that states a body size has its body read first,
because a signature is over the body; a row that states none never looks at one.
"""
import http.server
import typing


class Door(typing.NamedTuple):
    method: str
    fits: typing.Callable        # is this path the door's?
    policy: typing.Callable      # who may
    handler: typing.Callable     # handler(self, body)
    body: int | None = None      # the most bytes it reads


class Refused(typing.NamedTuple):
    code: int
    words: str
    announce: bool = False


def any_path(_path: str) -> bool:
    return True


def anyone(_handler: object, _body: bytes) -> None:
    """Every caller: said by the row, never by leaving the policy out."""


# What takes a request to its row: no door writes its own.
OWN = ("_serve", "handle", "handle_one_request")


class Handler(http.server.BaseHTTPRequestHandler):
    doors: tuple = ()

    def __init_subclass__(cls, **k: dict[str, typing.Any]) -> None:
        super().__init_subclass__(**k)
        for name in dir(cls):
            if (name.startswith("do_") or name in OWN) and getattr(cls, name) is not getattr(Handler, name, None):
                raise TypeError(f"{cls.__name__}.{name} goes around the policies: write a row in `doors`")
        for d in cls.doors:
            if not isinstance(d, Door) or d.method not in ("GET", "POST") or not callable(d.policy):
                raise TypeError(f"{cls.__name__}: {d!r} is no door that says who may use it")

    def refused(self, no: 'Refused', size: int | None) -> None:
        """Answers a refusal. `size` is the body's stated length, or None. A door that announces or counts does it here."""
        self.send_response(no.code)
        self.end_headers()
        self.wfile.write(no.words.encode())

    def _serve(self) -> None:
        for d in self.doors:
            if d.method != self.command or not d.fits(self.path):
                continue
            body, size = b"", None
            if d.body is not None:
                try:
                    size = int(self.headers.get("Content-Length") or 0)
                except ValueError:   # no number is no size: refused below
                    size = -1
                if not 0 <= size <= d.body:
                    return self.refused(Refused(413, "no"), size)
                body = self.rfile.read(size)
            no = d.policy(self, body)
            if no is not None:
                return self.refused(no, size)
            return d.handler(self, body)
        self.send_response(405)
        self.end_headers()

    def do_GET(self) -> None:
        self._serve()

    def do_POST(self) -> None:
        self._serve()
