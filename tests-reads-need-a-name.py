#!/usr/bin/env python3
"""A read that says something of the homes is for a caller with a name (api/who_may.py `reader`, api/reads.py).

Each such door is asked by everybody who may read and by everybody who may not, once with the reads `closed` and once
with them `watch`ed. The sign-in door is a stand-in; the tokens are judged by person.py itself.

    python3 tests-reads-need-a-name.py
"""
import asyncio
import json
import logging
import os
import pathlib
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent
sys.path[:0] = [str(ROOT), str(ROOT / "api")]
os.environ.update(RAKHWALA_ENVIRONMENT="production", RAKHWALA_OWNS_REACHES="[]", RAKHWALA_REACH_DIRECTORY="{}",
                  RAKHWALA_READS="closed")

import httpx
import main
import owner
import ownership
import person
import reaches
import reads
import start
import who_may

import homes

FAILED = []


def check(what, ok, got=""):
    print(("ok    " if ok else "FAIL  ") + what + ("" if ok else f"   got {str(got)[:400]}"))
    if not ok:
        FAILED.append(what)


homes.SETTINGS["readers"] = ["viewer-page"]
ownership.OWNING_AGENT = "keeper"
DOORS = sorted(p for p, _m, f in who_may.every_door(main.app) if f is who_may.reader)
OPEN = sorted(p for p, _m, f in who_may.every_door(main.app) if f is who_may.anyone)
check("22 doors ask for a name, and four are open", (len(DOORS), OPEN) == (22, [
    "/actuator/health", "/health", "/v1/register/device_types", "/v1/register/schema"]), (len(DOORS), OPEN))


def judged(authorization, now=None, may=(person.ROLE,)):
    """The sign-in's part: a bearer here is `Bearer <role>`; the comparison with what the door asks is person.py's."""
    role = authorization.split()[-1]
    if role not in may:
        raise person.NotAdmitted(f"the person holds no {' or '.join(may)} role")
    return "person:" + role


def away(*_a, **_k):
    raise person.NotAdmitted("the issuer's keys could not be read")


person.admit = judged
said = []


class Kept(logging.Handler):
    def emit(self, record):
        said.append(record.getMessage())


reads.log.addHandler(Kept())
reads.log.setLevel(logging.INFO)

ENTRY, SOCKET, LOOPBACK = ("entry", 0), ("logic", 990), ("127.0.0.1", 5)
MAY = [("this application, from its own world", "CN=rakhwala@production", ENTRY, ""),
       ("  ...and from another, which owns no gateway", "CN=rakhwala@staging", ENTRY, ""),
       ("the program that reads any world", "CN=keeper@dev", ENTRY, ""),
       ("a program among the readers", "CN=viewer-page@production", ENTRY, ""),
       ("a rule at its socket", "", SOCKET, ""),
       ("a person who commands", "", ENTRY, "Bearer operator"),
       ("a person who only looks", "", ENTRY, "Bearer viewer")]
MAY_NOT = [("nobody", "", ENTRY, ""), ("a reader of another world", "CN=viewer-page@staging", ENTRY, ""),
           ("a program that is no reader", "CN=stranger@production", ENTRY, ""),
           ("a name that is not of this form", "CN=viewer-page", ENTRY, ""),
           ("a reader's name typed at the open listener", "CN=viewer-page@production", LOOPBACK, ""),
           ("a person with no role", "", ENTRY, "Bearer none"),
           ("a person with no role, beside a reader's certificate", "CN=viewer-page@production", ENTRY, "Bearer none")]
real = reads.unnamed


async def ask(path, identity, client, bearer, more=None):
    headers = {"X-Real-IP": "192.0.2.7", "X-Forwarded-Proto": "http", **({"X-Client-Identity": identity} if identity else {}),
               **({"Authorization": bearer} if bearer else {}), **(more or {})}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app, client=client, raise_app_exceptions=False),
                                 base_url="http://suite") as c:
        r = await c.get(path.replace("{key:path}", "k").replace("{device_name}", "lamp").replace("{kind}", "nothing"), headers=headers)
    return r


def refused(r):
    return r.status_code == 409 and r.json()["detail"].get("reason") == "not-admitted"


async def every():
    for word in ("closed", "watch"):
        os.environ["RAKHWALA_READS"] = word
        print(f"\nRAKHWALA_READS={word}")
        for who, identity, client, bearer in MAY:
            reads._said.clear()
            said.clear()
            wrong = [p for p in DOORS if refused(await ask(p, identity, client, bearer))]
            check(f"{who} reads at each of the 22 doors, and is not written down", not wrong and not said, wrong or said)
        for who, identity, client, bearer in MAY_NOT:
            reads._said.clear()
            said.clear()
            wrong = [p for p in DOORS if refused(await ask(p, identity, client, bearer)) is (word == "watch")]
            check(f"{who} is {'refused' if word == 'closed' else 'answered'} at each", not wrong, wrong)
            check("  ...and is " + ("not written down" if word == "closed" else "written down once for each door"),
                  len(said) == (0 if word == "closed" else 22), said[:3])
        for p in OPEN:
            check(f"{p} answers nobody in particular", not refused(await ask(p, "", LOOPBACK, "")))

    print("\nthe sign-in server is away")
    os.environ["RAKHWALA_READS"] = "closed"
    here, person.admit = person.admit, away
    wrong = [p for p in DOORS for _w, identity, client, bearer in MAY if refused(await ask(p, identity, client, bearer)) is not bool(bearer)]
    check("a rule and a program still read, and a person is told no", not wrong, wrong)
    person.admit = here
    os.environ["RAKHWALA_READS"] = "watch"

    print("\nwhat is written down")
    reads._said.clear()
    said.clear()
    for _ in range(3):
        await ask("/v1/state/{device_name}", "CN=stranger@production", ENTRY, "")
    check("one line for the hour, and it says from where, over what, which door, who and why",
          len(said) == 1 and all(w in said[0] for w in ("192.0.2.7", "over http ", "/v1/state/{device_name}", "stranger")), said)
    check("  ...and not which device was asked for", "lamp" not in said[0], said)
    await ask("/v1/state/{device_name}", "", LOOPBACK, "")
    check("at the open listener an address that is typed is not believed", len(said) == 2 and "192.0.2.7" not in said[1] and "this machine" in said[1], said)
    os.environ["RAKHWALA_READS"] = "open"
    check("a word that is neither refuses, in a process that runs", refused(await ask("/v1/state", "", ENTRY, "")))
    del os.environ["RAKHWALA_READS"]
    check("  ...and so does no word", refused(await ask("/v1/state", "", ENTRY, "")))
    os.environ["RAKHWALA_READS"] = "closed"
    r = await ask("/v1/state", "", ENTRY, "")
    check("a refusal says what was missing", "no certificate was shown" in r.text, r.text)


asyncio.run(every())

print("\nan hour")
reads._said.clear()
who = (("192.0.2.7", "http"), "/v1/state", "", "why")
check("the first is written, the next is not, and one an hour later is",
      [reads.unnamed(*who, now=t) for t in (10.0, 3609.0, 3611.0)] == [True, False, True])
check("  ...and an old caller is not kept", reads.unnamed(("192.0.2.8", "http"), "/v1/grid", "", "why", now=99999.0) and len(reads._said) == 1, reads._said)

print("\nthe start")
for word in (None, "", "open", "Watch"):
    env = {} if word is None else {"RAKHWALA_READS": word}
    check(f"{word!r} is refused by the setting's name", any("RAKHWALA_READS" in p for p in start._owners_own(env, [])))
for word in ("watch", "closed"):
    check(f"{word!r} is fine", not any("RAKHWALA_READS" in p for p in start._owners_own({"RAKHWALA_READS": word}, [])))

print("\nhomes.json")
whole = json.loads((ROOT / "homes.json").read_text())
for value, fine in ((["a"], True), ([], True), ("a", False), ([1], False), ([""], False)):
    with tempfile.TemporaryDirectory() as where:
        f = pathlib.Path(where, "homes.json")
        f.write_text(json.dumps({**whole, "readers": value}))
        try:
            homes.load(f)
            got = True
        except homes.BadSettings:
            got = False
    check(f"readers {value!r} is {'taken' if fine else 'refused'}", got is fine)

print("\nthe open health page names no device")
r = reaches.Reach("lan:cottage:hue", None)
r.readings[("porch:lamp 3", "hue")] = {}
r.meta["porch:lamp 3"] = {"answered": False}
r.asleep.add("mac:AA:BB:CC:00:11:22")
r.last_error = "porch:lamp 3: Refused: the bridge says 11:22:33:44:55:66 is away (402)"
told = json.dumps(r.health())
check("no key and no hardware address is on it", not any(w in told for w in ("porch", "AA:BB", "11:22:33")), told)
check("  ...the reason is", "the bridge says" in told and "(402)" in told, told)
check("  ...and how many sleep, and how many have not said what they are", (r.health()["asleep"], r.health()["meta_unanswered"]) == (1, 1), told)
turn = owner._Turn(reaches.Reach("lan:cottage:hue", None), None)
turn.failed(OSError("no answer"), "porch:lamp 9")
told = str(turn.reach.health()["last_error"])
check("a device that failed before it was ever read is not named either", "porch" not in told and "no answer" in told, told)
r.last_error = None
check("a gateway with no error says none", r.health()["last_error"] is None)

print(f"\n{len(FAILED)} failed" if FAILED else "\nall checks pass")
sys.exit(1 if FAILED else 0)
