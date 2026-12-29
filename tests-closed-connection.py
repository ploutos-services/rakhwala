#!/usr/bin/env python3
"""A held connection that this side has closed says so: the next ask is `session lost`, and never a crash. The integration
report of a Lutron processor with an output that has no number is unanswered, by name.

    python3 tests-closed-connection.py
"""
import pathlib
import socket
import sys
import threading
import types

ROOT = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "api"))
import lutron
import wire
import wire_tcp_screenlogic
import wire_telnet_lutron

WRONG = []


def check(what, ok, detail=""):
    print(f"{'ok  ' if ok else 'FAIL'}  {what}" + (f"  — {detail}" if detail and not ok else ""))
    if not ok:
        WRONG.append(what)


def raised(fn, *args):
    try:
        fn(*args)
    except (AttributeError, TypeError, ValueError, OSError, wire.WireFailure) as e:
        return type(e).__name__
    return "nothing"


def processor(server):
    """Signs one caller in, turns the monitoring on, and reports a change of output 11."""
    s, _ = server.accept()
    asked = s.makefile("r", newline="\n")
    for prompt in (b"login: ", b"password: "):
        s.sendall(prompt)
        asked.readline()
    s.sendall(b"GNET> ")
    for line in asked:
        if line.startswith("?MONITORING"):
            s.sendall(f"~MONITORING,{line.strip().split(',')[1]},{wire_telnet_lutron.MONITORING_ENABLE}\r\n".encode())
        if line.startswith("?SYSTEM"):
            s.sendall(b"~OUTPUT,11,1,50.00\r\n")


server = socket.create_server(("127.0.0.1", 0))
threading.Thread(target=processor, args=(server,), daemon=True).start()
real = socket.create_connection
socket.create_connection = lambda address, *a, **k: real(server.getsockname(), *a, **k)
fell = []
threading.excepthook = lambda told: fell.append(told.exc_type.__name__)
in_event, closed = threading.Event(), threading.Event()
try:
    held = wire_telnet_lutron.new().hold("processor.example", "someone", "a word")
    before = held.expired()
    held.on_event = lambda *_: (in_event.set(), closed.wait(5))
    held.send("?SYSTEM,1")
    check("Lutron: a change that the processor reports is handed on", in_event.wait(5))
finally:
    socket.create_connection = real
held.close()
check("Lutron: closed, it is expired at once, while its reader is still at work", held.expired() and held.reader.is_alive())
closed.set()
held.reader.join(5)
check("Lutron: the connection is good until it is closed", before is False)
check("Lutron: its reader ends without a crash", fell == [] and not held.reader.is_alive(), fell)
check("Lutron: a write on it is the session lost", (got := raised(held.send, "#OUTPUT,11,1,0")) == "SessionLost", got)
check("Lutron: a query on it is the session lost",
      (got := raised(held.query, "?OUTPUT,11,1", "~OUTPUT,11")) == "SessionLost", got)

pool = wire_tcp_screenlogic.Session.__new__(wire_tcp_screenlogic.Session)
pool.address, pool.recorder, pool.messages = "adapter.example", None, 0
pool.sock, other = socket.socketpair()
pool.close()
other.close()
check("ScreenLogic: an ask on a closed connection is the session lost",
      (got := raised(pool.ask, 1, b"", 2)) == "SessionLost", got)


def report(body):
    answer = types.SimpleNamespace(status=200, body=body)
    return raised(lutron.members, types.SimpleNamespace(send=lambda *a, **k: answer), "processor.example")


check("Lutron's report with every output numbered is read",
      (got := report(b'<P><Area Name="a"><Output IntegrationID="11" Name="lamp"/></Area></P>')) == "nothing", got)
for what, attribute in {"no number": b"", "a word for a number": b' IntegrationID="x"'}.items():
    check(f"Lutron's report with an output that has {what} is unanswered",
          (got := report(b"<P><Output" + attribute + b' Name="lamp"/></P>')) == wire.Unanswered.__name__, got)

print(f"\n{len(WRONG)} failed: {WRONG}" if WRONG else "\nall checks pass")
sys.exit(1 if WRONG else 0)
