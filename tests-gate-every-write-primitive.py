#!/usr/bin/env python3
"""EVERY OUTBOUND WRITE PRIMITIVE IN THE TREE, CLASSIFIED.

A name-based scan sees what its author thought of. This one sees what the code does: it enumerates,
from the AST and tree-wide, every call that can change something on the far end. A sign-in that
changes the vendor ACCOUNT counts, because an account mutation actuates. Every primitive it finds
must be either gated or CLASSIFIED below with a reason; a new one, gated by nobody and classified by
nobody, fails this file.

THE CLASSIFICATION IS THE WORK, and each entry states what the call actually does — a protocol
READ that happens to use a socket write, a transport that only a gated verb reaches, or a write
to the estate's own services rather than to a house. An entry nobody can justify should be
deleted and its call gated.

    python3 tests-gate-every-write-primitive.py
"""

import ast
import json
import pathlib
import sys

REPO = pathlib.Path(__file__).resolve().parent
FAILURES = []


def check(label, ok, detail=""):
    print(f"{'ok  ' if ok else 'FAIL'}  {label}" + (f"  — {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(label)


# ── the scanner ────────────────────────────────────────────────────────────────────────────────
OURS = pathlib.Path(__file__).resolve().parent / "ours" / "writers.json"
WRITE_METHODS = {"post", "put", "patch", "delete", "sendall", "sendto", "sendline"}
# THE SEAM: a driver's HTTP exchange is its kind's wire's `send(cls,
# method, url, ...)`, so a `send` whose method is one of these is a write primitive like a
# `requests.post` was — the scanner must see through the seam, or it stops seeing HTTP writes.
WIRE_SEND_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
TRANSPORT_HINTS = {"sock", "socket", "s", "conn", "tn", "telnet", "ser", "serial", "client",
                   "session", "sess", "requests", "httpx", "http", "child", "tel", "storage"}


def primitives(path):
    src = path.read_text()
    lines = src.splitlines()
    tree = ast.parse(src)
    parent_of = {}
    for node in ast.walk(tree):
        for kid in ast.iter_child_nodes(node):
            parent_of[kid] = node

    def enclosing(node):
        cur = node
        while cur in parent_of:
            cur = parent_of[cur]
            if isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef)):
                return cur
        return None

    out = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        attr = node.func.attr.lower()
        recv = getattr(node.func.value, "id", "") or getattr(node.func.value, "attr", "")
        if attr == "send" and any(isinstance(a, ast.Constant) and a.value in WIRE_SEND_METHODS
                                  for a in node.args):
            attr = "send-" + next(a.value for a in node.args if isinstance(a, ast.Constant)
                                  and a.value in WIRE_SEND_METHODS).lower()
        elif attr not in WRITE_METHODS:
            continue
        if attr in {"sendall", "sendto", "sendline"} and recv.lower() not in TRANSPORT_HINTS:
            continue
        fn = enclosing(node)
        if fn is None:
            continue
        body = "\n".join(lines[fn.lineno - 1:fn.end_lineno])
        out.append((f"{path.name}:{fn.name}", f"{recv}.{node.func.attr}",
                    # the write selector, or the environment gate it hands a logic
                    # writer — either is the gate in the function's own text
                    any(g in body for g in ("assert_may_act", "assert_may_write", ".select("))))
    return out


# ── the classification: every primitive that is NOT gated, and why that is correct ────────────
NOT_A_DEVICE_WRITE = {
    # THE WIRE KINDS: each sends what a driver hands it, and a driver
    # verb that writes is gated in its own body before it reaches its wire.
    "wire_telnet_lutron.py:send": "sends the line a driver hands it — a '?OUTPUT' or '?SYSTEM' "
                                  "query, the login, or the '#OUTPUT' of lutron.set_level, "
                                  "which is gated",
    "wire_telnet_lutron.py:_raw_send": "the held connection's send — the monitoring command at "
                                       "login, a query, or lutron.set_level_held's write, which "
                                       "is gated",
    "wire_tcp_tuya.py:talk": "the transport; DP_QUERY reads through it and CONTROL only via "
                             "tuya.set_dp, set_temperature_f and set_heater, each gated",
    "wire_tcp_tuya.py:_talk35": "talk's 3.5 exchange, reached only from talk; CONTROL "
                                "only via tuya.set_dp, set_temperature_f and set_heater, each "
                                "gated",
    "wire_http_samsung.py:remote_key": "the websocket's remote key; reached only from "
                                       "samsung.set_on, which is gated",
    "wire_http_samsung.py:_send_text": "the websocket's frame writer; reached only from "
                                       "remote_key",
    "wire_udp_gree.py:_exchange": "the datagram exchange; a command reaches it only through "
                                  "act's gated dispatcher",
    "wire_tcp_screenlogic.py:_ask": "the ScreenLogic framing; a write message reaches it only "
                                    "through pentair's set_circuit, set_heat_temp, "
                                    "set_heat_mode and set_color_lights, which are gated",
    "wire_tcp_screenlogic.py:__init__": "the connection handshake",
    "ring.py:_refresh": "refreshes rakhwala's own OAuth token — a credential rotation, "
                        "not a change to a doorbell",
    "miele.py:_refresh": "refreshes rakhwala's own OAuth token — a credential rotation",
    "smartthings.py:_refresh": "refreshes rakhwala's own OAuth token — a credential rotation",
    "nexia.py:session": "signs in — a credential exchange that changes nothing on the account",
    "rinnai.py:_cognito": "Cognito's SRP sign-in (InitiateAuth, RespondToAuthChallenge) — a "
                          "credential exchange that changes nothing on the account",
    "rinnai.py:device": "getDevice, a GraphQL read sent as a POST; the shadow PATCH is _patch's, "
                        "which is gated",
    "enphase.py:_login": "Enlighten's login for the gateway's token — a credential exchange, "
                         "under the one-per-refused-token bound",
    "enphase.py:_token": "the token exchange bound to the register's serial — a credential, not "
                         "a change to the gateway",
    "wire_https_tcc.py:login": "the portal's login POST — a credential exchange under the "
                               "sign-in floor; it changes nothing on the account",
    "miele.py:_put_action": "the action transport; it is reached only from set_power and "
                            "set_light, which are gated",
    "samsung.py:_call": "the read transport; GET /api/v2/ only — set_on and play are gated",
    "sony.py:_rpc": "the JSON-RPC transport; reads go through it, and each write only from a "
                    "verb of the driver, which is gated",
    "sony.py:_press": "one remote code over IRCC; reached only from set_on and key, which are gated",
    "sony.py:_ask": "a verb's call through _rpc; reached only from the verbs, which are gated",
    "sony.py:_setting": "a setting and its read-back; reached only from set_picture and set_sound, "
                        "which are gated",
    "somfy.py:_call": "the gateway transport; its POST is reached only from execute, which is "
                      "gated",
    "smarthq.py:_skip_mfa": "the sign-in's skip of MFA enrolment; reached only from session, which is gated",
    "smarthq.py:_exchange": "the sign-in's code for its bearer; reached only from session, which is gated",
    "smarthq.py:_erd_write": "the ERD write transport; it is reached only from set_cook, "
                             "oven_off and set_light, which are gated",
    "doors_state.py:do_act": "the FastAPI route decorator @app.post, not an outbound call at all — "
                      "the handler behind it reaches devices only through act's gated dispatcher",
    "wire_tcp_nut.py:list_var": "the NUT protocol: 'LIST VAR' and 'LOGOUT' are reads written to "
                                "a socket; the driver's commands go through `command`",
    "wire_tcp_apc_nis.py:status": "apcupsd's NIS protocol: the length prefix and the word "
                                  "'status' — a read the protocol spells by writing",
    "wire_tcp_nut.py:command": "the NUT command connection: USERNAME, PASSWORD, one INSTCMD and "
                               "LOGOUT — reached only from nut.instcmd, which calls "
                               "ownership.assert_may_write first",
    "wire_telnet_wattbox.py:converse": "the WattBox login, the driver's lines and '!Exit' — a "
                                       "'!OutletSet' is yielded only by wattbox.outlet_set, which "
                                       "calls ownership.assert_may_write first",
    "wire_telnet_wattbox.py:send": "the login's and the conversation's sends inside `converse`",
    "wire_tcp_eiscp.py:ask": "the eISCP lines a driver hands it: integra.read's questions, or one command of a "
                             "verb, each of which calls ownership.assert_may_write first",
    "command_check.py:save_rows": "a rule's own decision row, from the journal to the estate's own store",
    "memory.py:write_now": "a rule's own decision row to the estate's own store, before the act it allows",
    "ledger.py:_put": "the owner's command-ledger row to the estate's own store",
    "history.py:_put": "a reach cycle's history rows to the estate's own store",
    "door.py:act": "the logic's act at its own instance's door — the owner's "
                   "dispatcher behind it is the gate",
    "alert.py:_post": "the alert to Alertmanager's producers' door — a message, not a device",
    # A RULE'S `post` IS ITS ALERT: one POST through logic/alert.py, its one
    # outbound call beside the door; its acts are `door.act`, above.
    # What one household's own code writes, where there is some.
    **(json.loads(OURS.read_text()) if OURS.is_file() else {}),
    **{f"{m}:{fn}": "the rule's alert through logic/alert.py — a message, not a device"
       for m, fn in (("arrive_door.py", "announce"), ("arrive_door.py", "close"), ("arrive.py", "event"))},
    "presence_watch.py:watch": "a change handed to the evaluation's own queue — no wire",
    "store_phases.py:probe": "writes a GET request to measure the handshake",
    "register_publish.py:publish": "the estate's own store, guarded separately by the "
                                   "world check in _write_target",
    "register_publish.py:insert_row": "same store, same guard",
    "register_publish.py:upsert_row": "same store, same guard",
    "register_publish.py:patch_row": "same store, same guard",
    "register_publish.py:put_set": "same store, same guard",
    "estate_publish.py:publish": "the estate's own store",
    "storage.py:put": "the estate's storage service",
    "storage.py:delete": "the estate's storage service",
}

found, ungated, gated = [], [], []
for path in ([REPO / "rakhwala.py"] + sorted((REPO / "commands").glob("*.py")) + sorted((REPO / "api").glob("*.py"))
             + sorted((REPO / "logic").glob("*.py")) + sorted((REPO / "ours").glob("*.py"))):
    if "__pycache__" in str(path):
        continue
    for where, call, is_gated in primitives(path):
        found.append(where)
        (gated if is_gated else ungated).append((where, call))

unclassified = sorted({w for w, _ in ungated if w not in NOT_A_DEVICE_WRITE})

check("the scanner finds write primitives at all — an empty scan proves nothing",
      len(found) >= 20, f"{len(found)} found")
check("every ungated write primitive is classified, with a reason",
      not unclassified, f"unclassified: {unclassified}")
# A vendor sign-in can change the account: the one SmartHQ session is the owner's, gated at
# `session`, and the program itself holds no `login`.
check("the SmartHQ sign-in is gated, and the program holds no sign-in of its own",
      all(w in [g for g, _ in gated] for w in ("smarthq.py:session",))
      and "rakhwala.py:login" not in found,
      f"gated: {sorted({g for g, _ in gated})}")

# THE NEGATIVE CONTROL: the scanner must flag a new ungated write, or this file is decoration.
probe = REPO / "tests-gate-every-write-primitive.probe.py"
probe.write_text("import requests\n\n\ndef move_the_house():\n"
                 "    requests.post('http://device/act', json={'open': True})\n")
try:
    found_probe = primitives(probe)
    check("a new ungated write is caught by the scanner",
          found_probe and found_probe[0][0].endswith(":move_the_house")
          and not found_probe[0][2], str(found_probe))
finally:
    probe.unlink()

print(f"\n{len(found)} write primitive(s): {len(gated)} gated in their own function, "
      f"{len(ungated)} classified as not a device write")
if FAILURES:
    print(f"FAILED: {len(FAILURES)} — " + ", ".join(FAILURES))
    sys.exit(1)
print("no outbound write can change a house unless the write selector admits it — ownership for the owner, and a logic entry acts at its instance's door")
