"""The `cloud:alarm.com` reach's one holder: the owner's keep-alive, its mint and its stream.

The mint:
  * with the owner's keep-alive call stubbed to raise that an OTP is required, the mint runs on the
    reach's loop behind a counting stub at the mailbox seam, the mailbox read on a thread the mint
    awaits, the loop answering meanwhile
  * a mint that fails to its deadline is the reach's failure, and the process serves on
  * the library's own timer is never started
  * the keep-alive task ending is one unanswered cycle, and the next session restarts it
  * no per-call arm: the owner is the account's one signer

The stream:
  * a stream held past its bound is closed — the owner's own task cancelled and its end awaited —
    before the next is opened: one connection counted at the session stub's `ws_connect` before,
    during and after; the token exchange answered by the same stub; the library's own connect
    coroutine awaited by the owner's task; its starter never called
  * the callbacks registered name the partition, the sensor and the three doors it is handed
  * the forced re-open is counted
  * the cancel limit is above the HTTP library's socket close wait, read off the installed version
  * the two libraries import from the suite venv at the pinned versions

Nothing reaches alarm.com: the session and the controller are stubs.

    python3 tests-alarm-owner.py
"""
import asyncio
import pathlib
import re
import sys
import threading
import time

REPO = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(REPO / "api"))

import wire_adc as adc  # noqa: E402  (the kind's wire: the library-held session)
from pyalarmdotcomajax.exceptions import OtpRequired  # noqa: E402
from pyalarmdotcomajax.websockets.client import WebSocketClient  # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print(f"{'ok  ' if ok else 'FAIL'}  {label}" + (f"\n          {detail}" if detail and not ok
                                                    else ""))
    if not ok:
        FAILED.append(label)


class Device:
    def __init__(self, name, state="CLOSED"):
        self.name, self.id_ = name, name
        self.state = type("S", (), {"name": state})()
        self.callbacks = []

    def register_external_update_callback(self, cb, listener_name=None):
        self.callbacks.append(listener_name)


class Devices:
    def __init__(self):
        self.partitions = {"p": Device("Partition", "DISARMED")}
        self.sensors = {"s": Device("Back Door"), "x": Device("Other Sensor")}
        self.garage_doors = {n: Device(n) for n in ("Garage Door A", "Garage Door B",
                                                    "Garage Door C")}


class Controller:
    KEEP_ALIVE_SIGNAL_INTERVAL_S = 0.05

    def __init__(self):
        self.devices = Devices()
        self._ajax_headers = {"ajax": "x"}
        self.otp_next = False
        self.logins = 0
        self.timer_started = False
        self.requested = 0
        self.submitted = []
        self.two_factor_cookie = "minted-cookie"

    async def keep_alive(self):
        if self.otp_next:
            self.otp_next = False
            raise OtpRequired(["email"])

    async def async_request_otp(self, method):
        self.requested += 1

    async def async_submit_otp(self, code, method, device_name=None, remember_me=False):
        self.submitted.append((code, remember_me, device_name))

    async def async_login(self):
        self.logins += 1

    async def start_session_nudger(self):
        self.timer_started = True

    async def async_update(self):
        pass


class Session:
    """The aiohttp session stub: answers the token exchange, counts ws_connect, and holds a
    socket open until it is cancelled."""

    def __init__(self):
        self.open_now = 0
        self.max_open = 0
        self.connects = 0
        self.tokens = 0

    def get(self, url, headers=None, **k):
        session = self

        class Ctx:
            async def __aenter__(self):
                session.tokens += 1

                class R:
                    status = 200

                    async def json(self, *a, **k):
                        return {"value": "suite-token"}

                    def raise_for_status(self):
                        pass
                return R()

            async def __aexit__(self, *a):
                return False
        return Ctx()

    def ws_connect(self, url, headers=None, timeout=None, **k):
        session = self

        class WS:
            def __aiter__(self):
                return self

            async def __anext__(self):
                await asyncio.sleep(3600)

        class Ctx:
            async def __aenter__(self):
                session.connects += 1
                session.open_now += 1
                session.max_open = max(session.max_open, session.open_now)
                return WS()

            async def __aexit__(self, *a):
                session.open_now -= 1
                return False
        return Ctx()

    async def close(self):
        pass


MAILBOX = {"read_code": None}


def owner_with_stubs(tmpdir):
    # THE MINT'S INPUTS ARE HANDED IN BY THE OWNER: the mailbox read and the device name it enrols
    # under.
    o = adc.Owner("user", "pass", str(tmpdir / "cookie"),
                  read_code=lambda after, deadline: MAILBOX["read_code"](after, deadline),
                  device_name="suite-host")
    o.controller, o.session, o.lock = Controller(), Session(), asyncio.Lock()
    return o


# THE LIBRARY'S STARTER MUST NEVER BE CALLED: replaced by one that records it.
started = []
WebSocketClient.start = lambda self: started.append(1)


async def run(tmpdir):
    # ── the mint: on the reach's loop, the mailbox read on a thread the mint awaits ────────────
    o = owner_with_stubs(tmpdir)
    reads = []
    loop_ran = []

    def read_code(after, deadline):
        reads.append(threading.current_thread().name)
        time.sleep(0.3)
        return "123456"
    MAILBOX["read_code"] = read_code
    o.controller.otp_next = True
    ka = asyncio.get_running_loop().create_task(o._keep_alive())

    async def other():
        for _ in range(10):
            loop_ran.append(time.monotonic())
            await asyncio.sleep(0.03)
    await other()
    await asyncio.sleep(0.4)
    ka.cancel()
    check("an OTP demand at the owner's keep-alive runs the owner's mint",
          o.controller.requested == 1 and o.mints == 1, f"requested {o.controller.requested}, "
          f"mints {o.mints}")
    check("  ...the mailbox read at the seam, on a thread the mint awaits",
          reads and all(r.startswith("adc-mailbox") for r in reads), str(reads))
    check("  ...the loop answering meanwhile", len(loop_ran) == 10)
    check("  ...the code submitted with enrolment under the device name it was handed, and the "
          "cookie the owner keeps",
          o.controller.submitted == [("123456", True, "suite-host")]
          and (tmpdir / "cookie").read_text().strip() == "minted-cookie",
          str(o.controller.submitted))
    check("the library's own timer is never started", not o.controller.timer_started)

    # ── a mint that fails to its deadline is the reach's failure; the process serves on ───────
    o2 = owner_with_stubs(tmpdir)
    MAILBOX["read_code"] = lambda after, deadline: None
    real_deadline = adc.MINT_DEADLINE_SECONDS
    adc.MINT_DEADLINE_SECONDS = 0.2
    try:
        try:
            await o2.mint()
            failed = None
        except adc.WireError as e:
            failed = str(e)
    finally:
        adc.MINT_DEADLINE_SECONDS = real_deadline
    check("a mint that fails is refused by name, the reach's failure, never the process's exit",
          bool(failed) and "the owner's mint failed" in failed and o2.mint_error, str(failed))

    # ── the keep-alive task ending is an unanswered cycle; the next session restarts it ────────
    h = adc.Handle.__new__(adc.Handle)
    h.owner = o2
    o2.keepalive_task = asyncio.get_running_loop().create_task(asyncio.sleep(0))
    await asyncio.sleep(0.01)
    check("a keep-alive task that ended marks the held session expired — one unanswered cycle, "
          "and the next session starts a new one", h.expired())

    # ── the stream: one connection, the owner's own task, the bound ───────────────────────────
    o3 = owner_with_stubs(tmpdir)
    names = o3.subscribe({"sensor": ["Back Door"],
                          "door": ["Garage Door A", "Garage Door B", "Garage Door C"]})
    check("the callbacks registered name the partition, the sensor and the three doors",
          sorted(names) == sorted(["Partition", "Back Door", "Garage Door A",
                                   "Garage Door B", "Garage Door C"]), str(names))
    await o3.bound_stream()
    await asyncio.sleep(0.1)
    check("the owner's own task awaits the library's connect coroutine: one connection, the "
          "token exchange answered by the same stub",
          (o3.session.connects, o3.session.open_now, o3.session.tokens) == (1, 1, 1),
          f"{o3.session.connects} {o3.session.open_now} {o3.session.tokens}")
    real_bound = adc.SOCKET_MAX_SECONDS
    adc.SOCKET_MAX_SECONDS = 0.05
    await asyncio.sleep(0.1)
    try:
        reopened = await o3.bound_stream()
    finally:
        adc.SOCKET_MAX_SECONDS = real_bound
    await asyncio.sleep(0.1)
    check("a stream held past its bound is closed before the next opens: never two at once",
          reopened and o3.session.max_open == 1 and o3.session.open_now == 1
          and o3.session.connects == 2, f"max {o3.session.max_open} now {o3.session.open_now} "
                                        f"connects {o3.session.connects}")
    check("  ...and the forced re-open is counted", o3.stream_reopens == 1)
    check("the library's starter is never called", started == [])
    await o3.close_stream()


import tempfile  # noqa: E402

asyncio.run(run(pathlib.Path(tempfile.mkdtemp(prefix="adc-owner-"))))

# ── there is no per-call arm ─────────────────────────────────────────────────────────────────
src = (REPO / "api" / "wire_adc.py").read_text()
check("no process but the owner signs in: the per-call arm and its OTP refusal left with `arrive` "
      "and the walk", "def per_call(" not in src and "def refuse_mint(" not in src
      and "async def _session(" not in src)

# ── the numbers, and the pins ─────────────────────────────────────────────────────────────────
wait = adc.socket_close_wait()
check("the cancel limit is above the HTTP library's socket close wait, read off the installed "
      "version", wait is not None and adc.STREAM_CANCEL_LIMIT_SECONDS > wait,
      f"limit {adc.STREAM_CANCEL_LIMIT_SECONDS} wait {wait}")
check("the stream's bound is 1200s and the mint has a deadline",
      adc.SOCKET_MAX_SECONDS == 1200 and adc.MINT_DEADLINE_SECONDS > 0)
reqs = (REPO / "api" / "requirements.txt").read_text()
import importlib.metadata as md  # noqa: E402
for lib in ("pyalarmdotcomajax", "aiohttp"):
    m = re.search(rf"^{lib}==(\S+)$", reqs, re.M)
    check(f"{lib} is pinned in api/requirements.txt and the suite venv has that version",
          bool(m) and md.version(lib) == m.group(1),
          f"pinned {m.group(1) if m else None} installed {md.version(lib)}")

print("\nstatus:", "ok" if not FAILED else "FAILED")
sys.exit(1 if FAILED else 0)
