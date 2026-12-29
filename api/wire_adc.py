"""The alarm.com wire kind, `wire: adc` — a library-held session.

THE THIRD SHAPE. alarm.com's aiohttp session is handed to `pyalarmdotcomajax` and its websocket
rides it; the raw answers are that session's HTTP exchanges, and a websocket frame is not an
answer. The library and its HTTP library are this module's — their imports, the session's
construction and the controller's; the driver (`adc.py`) maps what the library answers to
readings and imports no client library.

THE MINT IS HANDED ITS INPUTS. The OTP mailbox is a non-driver client (`otp_mailbox.py`) the owner
imports and hands the mint as `read_code`, and the host name the mint registers is read by the
owner and handed in as `device_name` — this module reads neither.
"""
import asyncio
import collections.abc
import concurrent.futures as _cf
import threading
import time as _time
import typing

import wire

import fault_log

logger = fault_log.logger
went_on_logger = fault_log.went_on_logger

KIND = "adc"
SHAPE = "library"

# TIMEOUTS PER VERB CLASS, the numbers in force: the session's total timeout, 45 s.
TIMEOUTS = {"sign-in": 45, "read": 45, "write": 45}
# The confirmation read is five exchanges on a reach's first cycle and three after; a write one.
EXCHANGES = {"read": 5, "write": 1}
# The login's four exchanges.
SIGN_IN_EXCHANGES = 4
SESSION_LOST = ("the library's NotAuthorized and SessionTimeout, and a keep-alive "
                "Handle.expired()")
# The keep-alive's `timestamp` query is volatile on this kind.
VOLATILES = ("timestamp",)
# The library's per-session header carries the session's `afg` cookie: a session value, off the
# key and substituted wherever it appears.
KEY_EXCLUDED_HEADERS = ("ajaxrequestuniquekey", "referrer")


class WireError(Exception):
    """The panel did not answer, or refused."""


def _trace(recorder: 'wire.Recorder', secrets: 'wire.Secrets') -> typing.Any:
    """THE LIBRARY SESSION'S HTTP EXCHANGES, RECORDED: the raw answers of the third shape
    are that session's exchanges — a websocket frame is not an answer. Each kept per key, its
    body as the library read it, substituted when served."""
    import sys

    import aiohttp
    import wire_http
    kind = sys.modules[__name__]
    tc = aiohttp.TraceConfig()

    async def start(_session: typing.Any, ctx: typing.Any, p: typing.Any) -> None:
        hdrs = dict(p.headers)
        for k, v in hdrs.items():
            if k.lower() == "ajaxrequestuniquekey" and v:
                secrets.add(v, "{afg}")
        ctx.request = (p.method, str(p.url), hdrs)
        ctx.answer = None

    async def end(_session: typing.Any, ctx: typing.Any, p: typing.Any) -> None:
        method, url, hdrs = ctx.request
        r = p.response
        ctx.answer = wire_http.record_answer(recorder, kind, secrets, method, url, hdrs,
                                             r.status, dict(r.headers), "")
        for c in r.cookies.values():
            secrets.add(c.value, "{cookie}")

    async def chunk(_session: typing.Any, ctx: typing.Any, p: typing.Any) -> None:
        if getattr(ctx, "answer", None) is not None:
            ctx.answer["body"] += p.chunk.decode("utf-8", "replace")

    hooks: typing.Any = tc        # aiohttp's own types refuse a plain coroutine here
    hooks.on_request_start.append(start)
    hooks.on_request_end.append(end)
    hooks.on_response_chunk_received.append(chunk)
    return tc


def _lib() -> typing.Any:
    try:
        import aiohttp
        from pyalarmdotcomajax import AlarmController
        from pyalarmdotcomajax.exceptions import AuthenticationFailed, OtpRequired
    except ImportError as e:
        raise WireError(
            f"pyalarmdotcomajax / aiohttp are not installed ({e}). alarm.com is cloud only "
            f"and has no local API, so there is no other way in.") from e
    return aiohttp, AlarmController, AuthenticationFailed, OtpRequired


# ══ THE OWNER'S ONE HOLDER OF THE REACH ═══════════════════════════
#
# The `cloud:alarm.com` reach's loop is the owner's one holder: one aiohttp session, one
# controller, one stream, all on the reach's own event loop. No read signs in: `doors`, the
# partition and the sensors are served by the held controller. The confirmation read is the
# library's one `async_update()`.
#
#   keep-alive   the owner's own task calls the library's keep-alive at the library's interval
#                (which also reloads the session context when the login's interval says so) and
#                catches what it raises; the library's own timer is never started, because a
#                re-login that raises inside the library's task reaches nobody.
#   the mint     when that call raises that an OTP is required, the cookie is dead: the owner
#                requests the code by email and reads it from the mailbox — the one blocking part,
#                on a thread the mint awaits — under MINT_DEADLINE_SECONDS. A failed mint is the
#                reach's `failed`, never the process's exit. The owner of the reach enrols; a
#                process that does not own it mints nothing.
#   the stream   the owner constructs the library's websocket client and creates the task that
#                awaits its connect coroutine; the library's starter is never called. Past
#                SOCKET_MAX_SECONDS (a lifetime from the open) the task is cancelled and its end
#                awaited under STREAM_CANCEL_LIMIT_SECONDS before the next opens.

# The stream's bound: a lifetime from the open, not an idle bound.
SOCKET_MAX_SECONDS = 1200
# The mint's deadline — the OTP request, the mailbox read and the submit together.
MINT_DEADLINE_SECONDS = 300
# How long the owner waits for a cancelled stream task to end. Above the HTTP library's own
# socket close wait (`socket_close_wait()`), which `--check` prints beside it.
STREAM_CANCEL_LIMIT_SECONDS = 15

# The mailbox read runs on a thread of its own — never the loop's default executor.
_MAILBOX = _cf.ThreadPoolExecutor(max_workers=1, thread_name_prefix="adc-mailbox")


def socket_close_wait() -> typing.Any:
    """The HTTP library's own websocket close wait, read off the installed version."""
    try:
        import aiohttp.client
        close = aiohttp.client.DEFAULT_WS_CLIENT_TIMEOUT.ws_close
        return None if close is None else float(close)
    except Exception:
        went_on_logger.exception("wire_adc: socket_close_wait")
        return None


# ── the owner ─────────────────────────────────────────────────────────────────────────────
class Owner:
    """The reach's held controller, its keep-alive task and its stream — all on one loop."""

    def __init__(self, user: str, password: str, cookie_path: str | None,
                 on_event: collections.abc.Callable[..., typing.Any] | None = None,
                 read_code: collections.abc.Callable[..., typing.Any] | None = None,
                 device_name: str | None = None, recorder: 'wire.Recorder | None' = None) -> None:
        self.user, self.password, self.cookie_path = user, password, cookie_path
        self.recorder = recorder
        self.secrets = wire.Secrets()
        self.secrets.add(user, "{user}")
        self.secrets.add(password, "{password}")
        # THE MINT'S TWO INPUTS, HANDED BY THE OWNER: the mailbox read, and the
        # device name it enrols under.
        self.read_code, self.device_name = read_code, device_name
        self.on_event = on_event
        self.session: typing.Any = None
        self.controller: typing.Any = None      # the vendor's library has no types
        self.keepalive_task: asyncio.Task[None] | None = None
        self.stream_task: typing.Any = None
        self.stream_opened_at = 0.0
        self.stream_reopens = 0
        self.mints = 0
        self.mint_error: str | None = None
        self.lock = asyncio.Lock()
        self.subscribed: list[typing.Any] = []

    # the cookie the owner minted, re-read at each open
    def _cookie(self) -> typing.Any:
        import os
        if self.cookie_path and os.path.exists(self.cookie_path):
            return open(self.cookie_path).read().strip() or None
        return None

    def _write_cookie(self, cookie: str) -> None:
        import os
        if not self.cookie_path or not cookie:
            return
        tmp = self.cookie_path + ".tmp"
        with open(tmp, "w") as fh:
            fh.write(cookie + "\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.cookie_path)

    async def open(self, timeout: int = 45) -> None:
        """Sign in once; an OTP demand is the owner's mint."""
        aiohttp, AlarmController, AuthFailed, OtpRequired = _lib()
        cookie = self._cookie()
        self.secrets.add(cookie, "{twofactor_cookie}")
        traces: list[typing.Any] = [_trace(self.recorder, self.secrets)] if self.recorder is not None else []
        self.session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout),
                                             trace_configs=traces)
        self.controller = AlarmController(username=self.user, password=self.password,
                                          websession=self.session,
                                          twofactorcookie=cookie)
        try:
            await self.controller.async_login()
        except OtpRequired:   # the portal asks for a code: sign in anew
            await self.mint()
        except AuthFailed as e:
            raise WireError("alarm.com refused the credentials — not a cookie problem") from e
        self.keepalive_task = asyncio.get_running_loop().create_task(self._keep_alive())

    async def close(self) -> None:
        for t in (self.keepalive_task, self.stream_task):
            if t is not None:
                t.cancel()
        await self.close_stream()
        if self.session is not None:
            await self.session.close()
        self.session = self.controller = self.keepalive_task = None

    async def mint(self) -> None:
        """The OTP, by email, read from the mailbox on a thread this awaits, under the deadline."""
        _a, _C, _AuthFailed, _Otp = _lib()
        from pyalarmdotcomajax import OtpType
        if self.read_code is None or not self.device_name:
            raise WireError("the mint was handed no mailbox read or no device name — the owner "
                            "hands both")
        started = _time.time() - 30
        deadline = _time.time() + MINT_DEADLINE_SECONDS
        try:
            await asyncio.wait_for(self.controller.async_request_otp(OtpType.email),
                                   timeout=MINT_DEADLINE_SECONDS)
            loop = asyncio.get_running_loop()
            code = await asyncio.wait_for(
                loop.run_in_executor(_MAILBOX, self.read_code, started, deadline),
                timeout=max(1.0, deadline - _time.time()))
            if not code:
                raise WireError("no code arrived in the mailbox before the mint's deadline")
            await asyncio.wait_for(
                self.controller.async_submit_otp(code=code, method=OtpType.email,
                                                 device_name=self.device_name,
                                                 remember_me=True),
                timeout=max(1.0, deadline - _time.time()))
            self._write_cookie(self.controller.two_factor_cookie)
            await self.controller.async_login()
            self.mints += 1
            self.mint_error = None
        except Exception as e:
            logger.exception("wire_adc: mint")
            self.mint_error = f"{type(e).__name__}: {e}"
            raise WireError(f"the owner's mint failed: {self.mint_error}") from e

    async def _keep_alive(self) -> None:
        """The owner's keep-alive. Its end is one unanswered cycle; the next session restarts it."""
        _a, _C, _AuthFailed, OtpRequired = _lib()
        interval = getattr(self.controller, "KEEP_ALIVE_SIGNAL_INTERVAL_S", 60)
        while True:
            await asyncio.sleep(interval)
            try:
                await self.controller.keep_alive()
            except OtpRequired:   # the portal asks for a code: sign in anew
                await self.mint()

    async def update(self) -> None:
        """The confirmation read — one `async_update()` — under the reach's lock."""
        async with self.lock:
            await self.controller.async_update()

    async def command(self, find: collections.abc.Callable[..., typing.Any], verb: str) -> str:
        """open or close one door: `find(controller)` is the driver's resolution of the door the
        register names. Under the reach's lock, one update before and one after."""
        # THE WRITE GATE, AT THE WIRE: ownership of the reach the call named.
        import ownership
        ownership.assert_may_write(f"adc: command {verb}")
        async with self.lock:
            await self.controller.async_update()
            door = find(self.controller)
            await (door.async_open() if verb == "open" else door.async_close())
            await self.controller.async_update()
            return door.name

    async def partition_command(self, call: collections.abc.Callable[..., typing.Any]) -> str:
        """Arm or disarm the partition: `call(controller)` is the driver's resolution of the
        partition, the library's coroutine and its options, made on the fresh update so a
        refusal is read off the panel as it stands. One update before and one after."""
        # THE WRITE GATE, AT THE WIRE: ownership of the reach the call named.
        import ownership
        ownership.assert_may_write("adc: partition command")
        async with self.lock:
            await self.controller.async_update()
            part, method, kwargs = call(self.controller)
            await getattr(part, method)(**kwargs)
            await self.controller.async_update()
            return part.name

    # the stream
    def subscribe(self, names: dict[str, list[str]]) -> list[str]:
        """Register the owner's callback on the partition, the watched sensor and the
        doors. `names` is {kind: [name, ...]} — kind one of partition, sensor, door."""
        devs = self.controller.devices
        picked = list(devs.partitions.values())
        picked += [d for d in devs.sensors.values() if d.name in names.get("sensor", [])]
        picked += [d for d in devs.garage_doors.values() if d.name in names.get("door", [])]
        for d in picked:
            d.register_external_update_callback(self._event(d), "rakhwala-owner")
        self.subscribed = [d.name for d in picked]
        return self.subscribed

    def _event(self, device: typing.Any) -> collections.abc.Callable[..., typing.Any]:
        def cb(*_a: object, **_k: object) -> None:
            if self.on_event is not None:
                self.on_event(device)
        return cb

    async def open_stream(self) -> None:
        """The owner's own stream task, awaiting the library's connect coroutine."""
        from pyalarmdotcomajax.websockets.client import WebSocketClient
        client = WebSocketClient(self.session, self.controller._ajax_headers,
                                 self.controller.devices, None)
        self.stream_client = client
        self.stream_task = asyncio.get_running_loop().create_task(client._connect())
        self.stream_opened_at = _time.time()

    async def close_stream(self) -> None:
        t = self.stream_task
        if t is None:
            return
        t.cancel()
        try:
            await asyncio.wait_for(asyncio.shield(t), timeout=STREAM_CANCEL_LIMIT_SECONDS)
        except asyncio.CancelledError:
            pass          # the stream's normal end
        except Exception:
            went_on_logger.exception("wire_adc: close_stream")
        self.stream_task = None

    async def bound_stream(self) -> bool:
        """Past the bound, close the stream and open the next — counted on health."""
        if self.stream_task is None or self.stream_task.done():
            await self.open_stream()
            return False
        if _time.time() - self.stream_opened_at >= SOCKET_MAX_SECONDS:
            await self.close_stream()
            await self.open_stream()
            self.stream_reopens += 1
            return True
        return False


class Handle:
    """The reach's held session for `cloud:alarm.com`: the Owner on an event loop of the reach's
    own, run forever on a thread of its own. Every call from a reach exchange or a handler's
    pool thread is a coroutine submitted to that loop and awaited there."""

    def __init__(self, user: str, password: str, cookie_path: str | None, timeout: int = TIMEOUTS["sign-in"], read_code: typing.Any = None,
                 device_name: str | None = None, recorder: 'wire.Recorder | None' = None) -> None:
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True,
                                       name="reach-cloud:alarm.com-loop")
        self.thread.start()
        self.owner = Owner(user, password, cookie_path, on_event=self._on_event,
                           read_code=read_code, device_name=device_name, recorder=recorder)
        self.events: list[typing.Any] = []
        self.event_sink: collections.abc.Callable[..., typing.Any] | None = None
        self.timeout = timeout
        try:
            self.run(self.owner.open(timeout))
        except Exception:
            self.close()
            raise

    def run(self, coro: typing.Any, timeout: int | None = None) -> dict[str, str] | None:
        fut = asyncio.run_coroutine_threadsafe(coro, self.loop)
        return fut.result(timeout or self.timeout + MINT_DEADLINE_SECONDS)

    def call(self, fn: collections.abc.Callable[..., typing.Any], *a: str) -> dict[str, str] | None:
        async def go() -> dict[str, str]:
            return fn(*a)
        return self.run(go())

    def _on_event(self, device: dict[str, typing.Any]) -> None:
        if self.event_sink is not None:
            self.event_sink(device)

    def expired(self) -> bool:
        t = self.owner.keepalive_task
        return t is not None and t.done()

    def close(self) -> None:
        try:
            self.run(self.owner.close(), timeout=STREAM_CANCEL_LIMIT_SECONDS + 5)
        except Exception:
            went_on_logger.exception("wire_adc: close")
        self.loop.call_soon_threadsafe(self.loop.stop)

