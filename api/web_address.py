"""The one place that joins a value into a web address. What comes from outside (a row of the register, a request, a
vendor's answer) fills a named place in a template that the code or a driver's row wrote, and can change nothing else.

    url("http", address, "/sony/{service}", port=80, service="system")
    path("/v1/appliance/{id}/erd/{erd}", id=found, erd="0x5009")

A value that cannot stand there is BadAddress: unanswered, like a box that is not there, and nothing is sent.
"""
import re
import typing
import urllib.parse

import wire

_LABEL = r"[A-Za-z0-9_](?:[A-Za-z0-9_-]{0,61}[A-Za-z0-9_])?"
_HOST = re.compile(rf"(?P<name>{_LABEL}(?:\.{_LABEL})*)(?::(?P<port>[0-9]{{1,5}}))?")
_PLACE = re.compile(r"\{(\w+)\}")
_WORDS = re.compile(r"(?:/[A-Za-z0-9._~:-]+)+")
_LOCATION = re.compile(r"/(?!/)[^\s\\\x00-\x1f\x7f]*")


class BadAddress(wire.Unanswered):
    """What was to be joined is no host, no path or no part of one."""


def host(address: int | str | None) -> str:
    """The address as it is, when it is a host name or an IPv4 address, with or without a port of its own."""
    if not isinstance(address, str) or not _HOST.fullmatch(address) or len(address) > 253:
        raise BadAddress(f"{address!r} is no host, so nothing was sent")
    return address


def path(template: str, /, **parts: bool | float | str | None) -> str:
    """The template with each {name} filled by the part of that name, percent-encoded. A ':' stays: a MAC is sent as it is."""
    def fill(m: re.Match[str]) -> str:
        value = parts.get(m.group(1))
        text = "" if value is None else str(value)
        if text in ("", ".", ".."):
            raise BadAddress(f"{text!r} cannot stand for {m.group(0)} in {template}, so nothing was sent")
        return urllib.parse.quote(text, safe=":")
    return _PLACE.sub(fill, template)


def url(scheme: str | None, address: str, template: str, /, *, port: int | None = None, **parts: int | str) -> str:
    """The whole address of one request to `address`."""
    if scheme not in ("http", "https"):
        raise BadAddress(f"{scheme!r} is no scheme of the web, so nothing was sent")
    if port is not None and ":" in host(address):
        raise BadAddress(f"{address!r} names a port of its own, and this device is reached at {port}")
    return f"{scheme}://{host(address)}{'' if port is None else f':{int(port)}'}{path(template, **parts)}"


def given_path(text: str | None) -> str:
    """A path the vendor gave for one of its devices, as it is, when it is plain words between slashes."""
    if not isinstance(text, str) or not _WORDS.fullmatch(text) or {".", ".."} & set(text.split("/")):
        raise BadAddress(f"{text!r} is no path to a device, so nothing was sent")
    return text


def on_host(base: str, given: typing.Any) -> str:
    """A whole address a vendor's own answer gave, as it is, when it is on the host of `base`: our key goes to no other."""
    if not isinstance(given, str) or not given.startswith(base + "/") or not _LOCATION.fullmatch(given[len(base):]):
        raise BadAddress(f"the answer points away from {base}, so nothing was sent")
    return given


def follow(base: str, location: str | None) -> str:
    """Where the vendor's own page sends us next on `base`: a path of that host, never another host."""
    if not isinstance(location, str) or not _LOCATION.fullmatch(location):
        raise BadAddress("the vendor's redirect is no path of its own host, so it was not followed")
    return base + location
