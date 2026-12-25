"""The ScreenLogic decoders, against a controller's own message layout.

WHY THIS FILE EXISTS AND THE OTHER DRIVERS HAVE NO EQUIVALENT: every other driver here reads
a vendor's JSON or XML, where a renamed field arrives as a missing key and something breaks
loudly. This one is an OFFSET TABLE over a binary message, and an offset that is one word
wrong does not break — it returns a setpoint where a temperature belongs, and the number
still looks like a number. So the three structures are pinned byte by byte.

The fixtures below have a real controller's layout, and invented names and readings.
Nothing here touches the network, so it runs anywhere.

    python3 tests-pentair-parse.py
"""

import sys

sys.path.insert(0, "api")

import pentair  # noqa: E402

# Controller config, 12533 — the whole 728 bytes.
CONFIG = bytes.fromhex(
    "6400000028682868000d00201c0000000e0000005761746572204665617475726573000010000000"
    "f401000003000000537061004701010100000001d0020000f5010000080000004361736361646573"
    "2200020000000002d0020000f601000004000000417578312d00050000000003d0020000f7010000"
    "0a000000506f6f6c204c6967687400003e10030000000004d0020000f901000004000000506f6f6c"
    "3c02000100000006d0020000fa010000080000004c616e7465726e736500020000000007d0020000"
    "fb0100000500000041757820360000000700050000000008d0020000fc0100000500000041757820"
    "370000000800050000000009d0020000fe010000090000004665617475726520310000005d000500"
    "0000000bd0020000ff010000090000004665617475726520320000005e0005000000000cd0020000"
    "00020000090000004665617475726520330000005f0005000000000dd00200000102000009000000"
    "466561747572652034000000600005000000000ed002000002020000090000004665617475726520"
    "35000000610005000000000fd0020000030200000900000046656174757265203600000062000500"
    "00000010d002000004020000090000004665617475726520370000006300050000000011d0020000"
    "05020000090000004665617475726520380000006400050000000012d00200000800000005000000"
    "5768697465000000ff000000ff000000ff0000000b0000004c6967687420477265656e00a0000000"
    "ff000000a000000005000000477265656e00000000000000ff00000050000000040000004379616e"
    "00000000ff000000c800000004000000426c7565640000008c000000ff000000080000004c617665"
    "6e646572e600000082000000ff000000070000004d6167656e746100ff0000000000000080000000"
    "0d0000004c69676874204d6167656e7461000000ff000000b4000000d20000004600000000000000"
    "7f00000000000000"
)

# Pool status, 12527 — the whole 292 bytes.
STATUS = bytes.fromhex(
    "0100000000200000000000004600000002000000000000004b000000000000004e00000000000000"
    "00000000010000004c0000000000000064000000470000000300000010000000f401000000000000"
    "00000000f50100000000000000000000f60100000000000000000000f70100000100000000000000"
    "f90100000000000000000000fa0100000000000000000000fb0100000000000000000000fc010000"
    "0000000000000000fe0100000000000000000000ff01000000000000000000000002000000000000"
    "00000000010200000000000000000000020200000000000000000000030200000000000000000000"
    "0402000000000000000000000502000000000000000000000000000000000000000000003c000000"
    "000000000000000000000000"
)

# Pump status, 12585 — the whole 124 bytes: the pump's own `state`
# flag says 1 while watts and rpm are 0 and the Pool circuit is off.
PUMP = bytes.fromhex(
    "030000000100000000000000000000000000000000000000ff000000060000009808000001000000"
    "01000000b80b000001000000000000000f0000000000000003000000b80b00000100000000000000"
    "1e00000000000000000000001e00000000000000000000001e00000000000000000000001e000000"
    "00000000"
)

failures = []


def check(what, got, want):
    if got != want:
        failures.append(f"{what}: got {got!r}, want {want!r}")


circuits = pentair._circuits(CONFIG)
check("sixteen circuits are named", len(circuits), 16)
check("circuit 500 carries its wall-panel name", circuits.get(500), "Spa")
check("circuit 503", circuits.get(503), "Pool Light")
check("circuit 517", circuits.get(517), "Feature 8")

st = pentair._status(STATUS)
check("air temperature", st["air_temperature_f"], 70)
check("pool temperature", st["bodies"]["pool"]["temperature_f"], 75)
check("pool setpoint", st["bodies"]["pool"]["setpoint_f"], 78)
check("spa temperature", st["bodies"]["spa"]["temperature_f"], 76)
check("spa setpoint", st["bodies"]["spa"]["setpoint_f"], 100)
check("neither body is calling for heat", st["bodies"]["pool"]["heating"], False)
check("sixteen circuit states", len(st["circuits"]), 16)
check("Pool Light is the only circuit on",
      [c["id"] for c in st["circuits"] if c["on"]], [503])
check("salt scales by 50", st["salt_ppm"], 3000)
# The two that MUST be null. A pH of 0.0 is not a measurement, it is an absent IntelliChem —
# this is the assertion that stops a strong acid appearing on somebody's dashboard.
check("pH is null with no chemistry controller fitted", st["ph"], None)
check("ORP is null with no chemistry controller fitted", st["orp"], None)

pump = pentair._pump(PUMP)
check("watts", pump["watts"], 0)
check("rpm", pump["rpm"], 0)
# THE WHOLE REASON `running` IS DERIVED. This message is the flag lying in its more dangerous
# direction: it reads 1 — which anyone would take for "on" — with the pump stopped.
check("the pump's own state flag says 1", pump["state_raw"], 1)
check("and the derived answer is still NOT running", pump["running"], False)
check("the Pool circuit's preset speed", pump["presets"][0],
      {"circuit_device_id": 6, "setpoint": 2200, "unit": "rpm"})

# A short message must RAISE rather than return a partial record. This is the guard that
# makes every offset above evidence instead of a hope: a controller with different equipment
# refuses loudly instead of serving half a document as a whole one.
for name, fn, buf in (("status", pentair._status, STATUS), ("pump", pentair._pump, PUMP)):
    try:
        fn(buf[:-4])
        failures.append(f"a truncated {name} decoded without complaint")
    except pentair.WireError:
        pass

if failures:
    print("FAIL")
    for f in failures:
        print("  " + f)
    sys.exit(1)
print(f"ok    {len(circuits)} circuits named; status and pump decode to their last byte")
