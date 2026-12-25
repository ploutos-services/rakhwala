"""The logic — `presence`, `arrive`, `ups`, the scheduled `shades` and the jog, `command-check`
.

Each rule is read → decide → act, spoken only in device and verb, at its own ground's door. Its
outbound calls are the door client (logic/door.py), the alert post (logic/alert.py) and the
decision ledger's writer and reader (api/ledger.py, its one `api/` import, reached through
logic/memory.py). 7.9's scan grades that nothing else is reached from here.
"""
