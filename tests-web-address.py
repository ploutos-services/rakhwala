#!/usr/bin/env python3
"""A value from outside fills its place in a web address and changes nothing else (api/web_address.py).

    python3 tests-web-address.py
"""
import ast
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "api"))

import calls
import readings
import refusals
import smarthq
import tesla
import validate_rules
import web_address as wa
import wire

FAILED = []


def check(what, ok, got=""):
    print(("ok    " if ok else "FAIL  ") + what + ("" if ok else f"   got {str(got)[:4000]}"))
    if not ok:
        FAILED.append(what)


def refused(fn, *a, **k):
    try:
        return fn(*a, **k) and False
    except wire.Unanswered as e:
        return isinstance(e, wa.BadAddress)


print("a whole address from the vendor's answer")
V = "https://v.example"
check("one on the vendor's own host is used as it is", wa.on_host(V, V + "/mobile/houses/1?a=b") == V + "/mobile/houses/1?a=b")
for bad in ("https://w.example/a", "http://v.example/a", V + ".w.example/a", V + "@w.example/a", V + ":8443/a", V, V + "//w.example", V + "/a b", "/a", None, 7):
    check(f"{bad!r} is not", refused(wa.on_host, V, bad))
print("a host")
for good in ("192.0.2.7", "192.0.2.7:8080", "lamps.home.example", "wattbox-fl.fl.example", "a_b.example"):
    check(f"{good} is one", wa.host(good) == good)
BAD = ("", None, 7, "a/b", "a?b", "a#b", "me@evil.example", "a b", "a\n", "a\r\nHost: b", "a..b", ".a", "a:", "a:x", "a:1:2", "[::1]",
       "http://a", "-a", "x" * 64, "a\\b", "a%2fb")
for bad in BAD:
    check(f"{bad!r} is not", refused(wa.host, bad))

print("\na path")
for raw, sent in (("7", "7"), (7, "7"), ("a/b", "a%2Fb"), ("a?b", "a%3Fb"), ("a#b", "a%23b"), ("a b", "a%20b"), ("a\r\nb", "a%0D%0Ab"),
                  ("{x}", "%7Bx%7D"), ("aa:bb", "aa:bb"), ("%2e", "%252e"), ("é", "%C3%A9")):
    got = wa.path("/one/{id}/two", id=raw)
    check(f"{raw!r} is sent as {sent}", got == f"/one/{sent}/two", got)
for bad in ("", None, ".", ".."):
    check(f"{bad!r} cannot stand there", refused(wa.path, "/one/{id}", id=bad))
check("a place with no part is refused", refused(wa.path, "/one/{id}"))
check("a part is filled once: a value that looks like a place stays a value", wa.path("/{a}/{b}", a="{b}", b="x") == "/%7Bb%7D/x")

print("\na whole address")
check("scheme, host, port and path", wa.url("http", "192.0.2.7", "/s/{x}", port=80, x="a/b") == "http://192.0.2.7:80/s/a%2Fb")
check("a host with a port of its own", wa.url("https", "192.0.2.7:99", "") == "https://192.0.2.7:99")
check("two ports are refused", refused(wa.url, "http", "192.0.2.7:99", "/", port=80))
for scheme in ("file", "ftp", "", None, "http://x"):
    check(f"the scheme {scheme!r} is refused", refused(wa.url, scheme, "192.0.2.7", "/"))

print("\nwhat a vendor gave")
for good in ("/2.2/eeros/9", "/device/WB.XE-000598", "/devices/0a1b"):
    check(f"{good} is a path", wa.given_path(good) == good)
for bad in ("", None, "a", "//evil.example", "/a/../b", "/a/./b", "/a?b", "/a b", "/a\n", "/a/"):
    check(f"{bad!r} is not", refused(wa.given_path, bad))
check("a redirect on the vendor's own host is followed",
      wa.follow("https://v.example", "/a/b?c=%20d&e=f") == "https://v.example/a/b?c=%20d&e=f")
check("  ...with the odd letters a vendor uses", wa.follow("https://v.example", "/a?b=[c|d]#e") == "https://v.example/a?b=[c|d]#e")
for bad in ("", None, "//evil.example/a", ".evil.example/a", "@evil.example", "https://evil.example", "/a\r\nb", "/a b", "/\\evil.example", ":80/"):
    check(f"{bad!r} is not", refused(wa.follow, smarthq.LOGIN, bad))

print("\nthe drivers")


class Wire:
    """Takes any request and keeps it."""

    def __init__(self):
        self.sent = []
        self.secrets = self

    def add(self, *_a):
        return None

    def send(self, cls, method, url, **k):
        self.sent.append((method, url, k.get("query"), k.get("json")))
        return wire.Answer(200, {}, b"{}", url)


SHADE = {"driver": "powerview", "transport": "http", "wire": "http"}
MOVE = {"method": "PUT", "path": "/home/shades/positions", "query": {"ids": "{gateway_id}"},
        "body": {"positions": {"primary": "{primary}"}}}
w = Wire()
calls._http("set_position", "192.0.2.7", {"session": w, "gateway_id": 5, "primary": 0.2}, spec=MOVE, driver=SHADE)
check("a shade's query and body are filled, and a number stays one",
      w.sent == [("PUT", "http://192.0.2.7/home/shades/positions", {"ids": 5}, {"positions": {"primary": 0.2}})], w.sent)
READ = {"method": "GET", "path": "/home/shades/{gateway_id}"}
for what, address, shade in (("a host that is none", "192.0.2.7/x?", 5), ("an id that climbs", "192.0.2.7", "..")):
    w = Wire()
    try:
        calls._http("read", address, {"session": w, "gateway_id": shade}, spec=READ, driver=SHADE)
        why = None
    except refusals.Refused as e:
        why = e
    check(f"{what} is `unreachable` with its reason, and nothing is sent",
          why is not None and why.reason == "unreachable" and "nothing was sent" in str(why) and w.sent == [], (why, w.sent))
w = Wire()
check("a driver module refuses one too", refused(tesla.read, w, "192.0.2.7@evil.example") and w.sent == [], w.sent)

before = set(sys.modules)
for fn in (lambda: readings.member_reading("this", {}, "k"), lambda: readings.gateway_of_members("antigravity", {}),
           lambda: readings.gateway_reread("../x")):
    try:
        fn()
        why = None
    except refusals.Refused as e:
        why = e.reason
    check("a driver that is not in the table is `no-such-driver`", why == "no-such-driver", why)
check("  ...and nothing was imported", set(sys.modules) == before, set(sys.modules) - before)

print("\nthe register's grade")
import json

schema = json.loads((ROOT / "api/data/register/schema.json").read_text())
pattern = re.compile(schema["$defs"]["route"]["properties"]["address"]["pattern"])
for good in ("", "192.0.2.7", "192.0.2.7:80", "api.example.com", "/2.2/eeros/9", "https://192.0.2.7"):
    check(f"{good!r} is an address", pattern.search(good))
for bad in ("a b", "a\n", "a/b", "me@evil", "//evil", "/a?b", "a..b", "ftp://a"):
    check(f"{bad!r} is not", not pattern.search(bad))
inside = [dict(SHADE, calls=[dict(MOVE, verb="set_position", query={"ids": "x{gateway_id}"})])]
check("a value inside a text of a query is a fault", any("whole value" in why for _n, why in validate_rules.template_refusals(inside, [])),
      validate_rules.template_refusals(inside, []))

print("\nnowhere else")


def pieces(node):
    """What a text is made of, in order: a str for each fixed piece, the node for each value."""
    if isinstance(node, ast.Constant):
        return [str(node.value)]
    if isinstance(node, ast.JoinedStr):
        return [v.value for v in node.values]
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return pieces(node.left) + pieces(node.right)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod) and isinstance(node.left, ast.Constant) and isinstance(node.left.value, str):
        return [node.left.value, node.right]
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "format":
        return [*pieces(node.func.value), *node.args, *(k.value for k in node.keywords)]
    return [node]


def ours(node):
    """A piece that needs no look: a constant of the module, or what web_address.py made."""
    name = node.attr if isinstance(node, ast.Attribute) else getattr(node, "id", "")
    return name.isupper() or (isinstance(node, ast.Call) and ast.unparse(node.func).startswith(("web_address.", "_path", "_base")))


def joins(source):
    """[(line, text)] of every web address or path that is made by joining a value: a fixed piece that ends a scheme, or that
    starts like a path at the front (behind a base), with a value of any other origin in the text."""
    out, inside = [], set()
    for node in ast.walk(ast.parse(source)):
        got = [] if id(node) in inside else pieces(node)
        if len(got) < 2 and not (isinstance(node, ast.Call) and got and isinstance(got[0], ast.AST) and got[0] is not node):
            continue
        inside.update(id(n) for n in ast.walk(node))
        values = [g for g in got if isinstance(g, ast.AST) and not ours(g)]
        fixed = [g for g in got if isinstance(g, str)]
        front = next((g for g in got if isinstance(g, str) and g), "")
        base = got[0] if isinstance(got[0], ast.AST) else None
        scheme = any(re.search(r"https?://", g) for g in fixed) or any(g.startswith("://") for g in fixed)
        route = re.match(r"^(/[\w.-]*[/?\w]|\?\w+=)", front) and not re.search(r"\s", front) and (base is None or ours(base) or "/" in front)
        shadow = isinstance(node, ast.Call) and base is not None and base is not node and ours(base)
        if values and (shadow or fixed and (scheme or route)):
            out.append((node.lineno, ast.unparse(node)[:110]))
    return out


for planted in ('w.send("read", "GET", f"http://{a}/x")', 'w.send("read", "GET", BASE + f"/x/{i}")', 'url = "http://%s/x" % a',
                'path = "/x/{}".format(i)', 'w.send("w", "PUT", SHADOW.format(thing=t))', 'def f(a):\n    return f"http://{a}/x"',
                'urlopen(f"{BASE}/x/{i}")', 'x = "http://" + a', 'x = BASE + "/x/" + i', '_command(w, a, f"/Preset?id={i}")',
                '_unit(w, f"/2.2/x/{i}")', 'href = f"/x/{i}"', 'self.url = f"http://{a}"', 'get(url=f"/x/{i}")',
                'def f():\n    return BASE + f"/x/{i}"', 'x = f"{scheme}://{a}"'):
    check(f"the scan sees {planted!r}", joins(planted) != [], planted)
check("  ...and passes the module's own", joins('w.send("read", "GET", BASE + web_address.path("/x/{id}", id=i))') == [])
check("  ...and a sentence", joins('say(f"the set at {a} did not answer / was off")') == [])

# Each join that is left, and why it is none of a value from outside. A new one fails here and is read.
LEFT = {
    # words for a person or the journal: nothing is sent to them
    "api/calls.py": ["f\"{driver['transport']}://{address}{spec['path']}\""],
    "api/tesla.py": ["f'GET http://{address}/api/1/version'"],
    "api/wire_http.py": ["f'{p.scheme}://{p.netloc}{p.path}'"],
    "api/estate.py": ["f\"/v1/register/devices#{d['key']}\""],
    # a body, in XML and escaped for it
    "api/sony.py": ["_IRCC_BODY.format(code=html.escape(str(code)))"],
    # checked as a whole by given_path; a query that urlencode made
    "api/eero.py": ["address + '/led'"],
    "api/wire_http_samsung.py": ["'/api/v2/channels/samsung.remote.control?' + query"],
    # the home's own servers, whose addresses are settings, and the schema's own words
    "api/keep.py": ["f'/v1/kinds/{kind_of(t)}'"],
    "api/person.py": ["f'{iss}/.well-known/openid-configuration'"],
    "logic/alert.py": ["url.rstrip('/') + '/api/v2/alerts'"],
    "commands/api_check_health.py": ["base + '/health'"],
    "sweep_feed.py": ["vals[u_name].rstrip('/') + '/rest/ip/dhcp-server/lease'"],
}
OWN = {"logic/door.py", "api/front.py", "api/grid.py", "api/catalog.py", "api/web_address.py"}      # the API's own doors
found = {}
for d in ("api", "commands", "logic", "."):
    for f in sorted((ROOT / d).glob("*.py")):
        name = str(f.relative_to(ROOT))
        if not f.name.startswith("tests-") and name not in OWN:
            found |= {name: [text for _line, text in joins(f.read_text())]}
check("no other module joins a value into an address", {k: v for k, v in found.items() if v} == LEFT,
      {k: v for k, v in found.items() if v != LEFT.get(k, [])})

print(f"\n{len(FAILED)} failed" if FAILED else "\nall checks pass")
sys.exit(1 if FAILED else 0)
