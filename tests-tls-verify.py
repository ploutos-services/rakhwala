#!/usr/bin/env python3
"""A VENDOR'S CLOUD HOST HAS ITS CERTIFICATE CHECKED, also on a kind whose box in the house has none
a trust store knows.

  * enphase: the gateway is not checked, each host of the mint is;
  * a server with a certificate nobody vouches for is refused where it is checked, answered where not;
  * no kind turns the check off without naming a gateway of its own here.

    python3 tests-tls-verify.py
"""
import pathlib
import re
import sys
import urllib.parse

REPO = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(REPO / "api"))

import enphase  # noqa: E402
import wire_http_enphase  # noqa: E402

FAILURES = []


def check(label, ok, detail=""):
    print(f"{'ok  ' if ok else 'FAIL'}  {label}" + (f"  — {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(label)


w = wire_http_enphase.new()
check("the gateway in the house is not checked", w._verifies("https://192.0.2.7/info.xml") is False)
for name in ("LOGIN_URL", "TOKEN_URL"):
    url = getattr(enphase, name)
    check(f"{name} is checked", w._verifies(url) is True, urllib.parse.urlsplit(url).hostname)
check("a name that only ends like the cloud's is not taken for it",
      w._verifies("https://entrez.enphaseenergy.com.example.org/login") is False)

# WHAT IS SENT: the context each request is opened with, read as urllib is handed it.
import ssl  # noqa: E402
import urllib.request  # noqa: E402

seen = []


class Stop(Exception):
    pass


def opener(*handlers):
    seen.append([h._context.verify_mode for h in handlers if isinstance(h, urllib.request.HTTPSHandler)])
    raise Stop


was, urllib.request.build_opener = urllib.request.build_opener, opener
for url in ("https://192.0.2.7/info.xml", enphase.LOGIN_URL):
    try:
        w._send_urllib("GET", url, {}, None, 1, True)
    except Stop:
        pass
urllib.request.build_opener = was
check("the gateway's request carries the unchecked context, the cloud's carries none of its own",
      seen == [[ssl.CERT_NONE], []], repr(seen))

off = sorted(p.name for p in (REPO / "api").glob("wire*.py")
             if re.search(r"^TLS_VERIFY = False", p.read_text(), re.M))
check("only the two kinds with a box of their own turn it off",
      off == ["wire_http_enphase.py", "wire_https_tahoma.py"], repr(off))

print(f"\n{len(FAILURES)} failure(s)")
sys.exit(1 if FAILURES else 0)
