"""One trace ID on every request rakhwala serves: in its answer, and on every line it logs.

    install(app)             the api: every request of the ASGI app is traced
    prefix_logging()         the api: every line its loggers write starts with the prefix
    begin(headers, method)   a plain http.server handler: trace this request; returns its ID
    headers()                {'traceparent': ...} for a call to another of the estate's services
    prefix()                 the line's prefix, for a line written with print
    carried(fn)              `fn`, run on another thread, under this request's ID

A request that brings a valid W3C `traceparent` keeps its trace ID; any other gets a new one. The
prefix has one field layout, shared with the estate's other applications, so one search reads
every application's lines. Region, host, process and thread go to the log and never into an answer.

Region and host are OpenTelemetry's own setting, OTEL_RESOURCE_ATTRIBUTES, read by its SDK. Without
it the host is the machine's own name and the region is `-`. No exporter is attached: a finished
trace is dropped, and the ID grants nothing.
"""
import collections.abc
import email.message
import logging
import os
import threading
import typing

from opentelemetry import context as otel_context
from opentelemetry import trace as otel_trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider, sampling
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

HEADER = "X-Request-ID"

_resource: typing.Any = Resource.create()
# RECORD ALWAYS (design section 4): the edge's traceparent says "do not keep", and by default a
# receiver attached later would then be handed nothing. Private, never the global provider: a
# framework that finds a global one opens a second span of its own.
PROVIDER = TracerProvider(resource=_resource, sampler=sampling.ALWAYS_ON)
_tracer = PROVIDER.get_tracer(__name__)
_w3c = TraceContextTextMapPropagator()


def _word(value: typing.Any) -> str:
    """One token of the prefix: no spaces, so a line can be split on them."""
    return "_".join(str(value or "").split()) or "-"


_REGION = _word(_resource.attributes.get("cloud.region"))
_HOST = _word(_resource.attributes.get("host.name") or os.uname().nodename)


def _span() -> typing.Any:
    return otel_trace.get_current_span().get_span_context()


def current() -> typing.Any:
    """The trace ID of the request being served, or None outside one."""
    s = _span()
    return otel_trace.format_trace_id(s.trace_id) if s.is_valid else None


def headers() -> dict[str, str]:
    """What a call to another of the estate's services carries; empty outside a request. Never
    handed to a vendor."""
    carrier: dict = {}
    _w3c.inject(carrier)
    return {"traceparent": carrier["traceparent"]} if "traceparent" in carrier else {}


def prefix(pid: int | None = None, thread: str | None = None) -> str:
    s = _span()
    trace_id = otel_trace.format_trace_id(s.trace_id) if s.is_valid else "-"
    span_id = otel_trace.format_span_id(s.span_id) if s.is_valid else "-"
    return (f"trace={trace_id} span={span_id} region={_REGION} host={_HOST} "
            f"pid={pid or os.getpid()} thread={_word(thread or threading.current_thread().name)} ")


def prefixed(text: str, pid: int | None = None, thread: str | None = None) -> str:
    """`text` with the prefix on each of its lines: the journal files a stack trace line by line."""
    p = prefix(pid, thread)
    return "\n".join(p + line for line in str(text).splitlines() or [""])


def carried(fn: collections.abc.Callable[..., typing.Any]) -> collections.abc.Callable[..., typing.Any]:
    """`fn` under this request's trace, for a thread or an executor, which carry none. The trace
    alone goes over: the write gate's own context variable (ownership.py) stays where it was set."""
    ctx = otel_context.get_current()

    def run(*args: typing.Any, **kwargs: typing.Any) -> dict[str, typing.Any] | tuple[typing.Any, list[typing.Any] | None] | None:
        token = otel_context.attach(ctx)
        try:
            return fn(*args, **kwargs)
        finally:
            otel_context.detach(token)
    return run


def _start(given: list[str], method: str) -> typing.Any:
    # Two traceparent headers are no traceparent.
    parent = _w3c.extract({"traceparent": given[0]} if len(given) == 1 else {},
                          context=otel_context.Context())
    span = _tracer.start_span(method, context=parent, kind=otel_trace.SpanKind.SERVER)
    otel_context.attach(otel_trace.set_span_in_context(span, parent))
    return span


def begin(headers_: email.message.Message, method: str) -> str | None:
    """Trace one request of an http.server handler; the next `begin` on the thread replaces it."""
    span = _start(headers_.get_all("traceparent") or [], method)
    # Ended at once: its length is not kept, and its context stays valid for the lines.
    span.end()
    return current()


class _Traced:
    """The outermost layer, around the finished middleware stack and not added to it: the framework
    answers an unhandled error from outside every middleware that was added."""

    def __init__(self, app: typing.Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, typing.Any], receive: collections.abc.Callable[..., typing.Any],
                       send: collections.abc.Callable[..., typing.Any]) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        # Attached and never detached: the server logs an unhandled error after this returns, in
        # the same task. Every request is a task of its own, so nothing leaks into the next.
        span = _start([v.decode("latin-1") for k, v in scope["headers"] if k == b"traceparent"],
                      scope["method"])
        name, value = HEADER.lower().encode(), current().encode()

        async def stamped(message: dict[str, typing.Any]) -> None:
            if message["type"] == "http.response.start":
                kept = [(k, v) for k, v in message.get("headers", ()) if k.lower() != name]
                message = {**message, "headers": [*kept, (name, value)]}
            await send(message)

        try:
            await self.app(scope, receive, stamped)
        finally:
            span.end()


class _TracedStack:
    """An application's middleware, traced once."""

    traced = True

    def __init__(self, build: collections.abc.Callable[..., typing.Any]) -> None:
        self.build = build

    def __call__(self) -> '_Traced':
        return _Traced(self.build())


def install(app: typing.Any) -> None:
    """Trace every request to `app`. Called before it serves its first; safe to call twice."""
    build = app.build_middleware_stack
    if getattr(build, "traced", False):
        return

    app.build_middleware_stack = _TracedStack(build)


class _Prefixed(logging.Formatter):
    """The handler's own format, with the prefix in front of every line of it."""

    def __init__(self, inner: typing.Any) -> None:
        super().__init__()
        self.inner = inner

    def format(self, record: typing.Any) -> str:
        return prefixed(self.inner.format(record), record.process, record.threadName)


def prefix_logging() -> None:
    """Prefix what the root's and uvicorn's handlers write. Safe to call twice; called after every
    uvicorn.Config is built, since each one replaces uvicorn's handlers."""
    for name in (None, "uvicorn", "uvicorn.error", "uvicorn.access"):
        for h in logging.getLogger(name).handlers:
            if not isinstance(h.formatter, _Prefixed):
                h.setFormatter(_Prefixed(h.formatter or logging.Formatter()))
