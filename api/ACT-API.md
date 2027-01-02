# The command API

One door. The caller names a device and a verb; the register decides whether that is legal, how the device is reached, and what the wire
call is. The caller never sends an id, an address, a protocol or a URL.

    POST /v1/act
    {"device": "bedroom shade", "verb": "open"}

## From a name to a wire

    name -> device          the register is the naming authority
         -> type            does this verb exist, what params does it take, can it be undone
         -> routes[]        which driver reaches it; `preferred` decides when the caller does not
         -> driver.calls    the verb as a method, a path, a query and a body
         -> wait            the type says how long the thing physically takes
         -> read again      the type says which state field proves that it happened

Every step can refuse, and every refusal names its reason.

## Request

| Field | Type | Meaning |
|---|---|---|
| `device` | string, required | A name the register knows. An exact match wins; a unique part of a name also resolves; an ambiguous one is refused with the candidates |
| `verb` | string, required | A verb the device's type declares |
| `params` | object | The verb's declared params. One that is not declared is refused, not ignored |
| `route` | string | Force a kind of route. Default: the preferred one |
| `confirm` | boolean | Required for an action with `reversible: false` |
| `wait` | boolean | Default `true`: wait for the action to finish and read the device again. `false` returns when the device accepts, with `verify_error: "not-waited"` |
| `by` | string | The caller's own word for what it is, kept beside the admitted identity. It admits nobody |
| `deadline` | number | Seconds from now. A command that has not reached the device by then is dropped, unsent, as `deadline` |

**One queue for each reach.** A reach is one path to one or more devices: a gateway, a cloud account, a device's own API. Its commands and readings are sent
one at a time. When the queue is full the answer is `busy`, at once. A second command for the same device waits until the first was read back. A command that
has been sent runs to its end, also when the caller has gone.

## Who may

- **A program** comes through your proxy, which passes the name in its certificate: `<program>@<world>`, for example `rakhwala@production`. A command is
  taken from `rakhwala` of the server's own world alone. Any other is `wrong-world`.
- **The rules** come by a local socket, and are known by the user they run as.
- **A person** sends `Authorization: Bearer <token>`. The token must be signed (RS256) by the issuer in `RAKHWALA_OIDC_ISSUER`, be unexpired, have
  `rakhwala` in `aud`, and hold the role `operator` in `resource_access.rakhwala.roles`. The command is kept under `person:<preferred_username>`.
- **To read** what the homes hold, the same three, and more: `rakhwala` of any world, the programs that `homes.json` names in `readers`, each from the
  server's own world, and a person with the role `viewer`, who commands nothing.
- **Nobody else.** With no identity, or a token that fails a check, the answer is `not-admitted`, and says which check.

## Answer, 200

```json
{
  "device": "Bedroom shade",
  "verb": "open",
  "params": {},
  "route": {"kind": "direct", "driver": "powerview", "address": "192.0.2.72"},
  "accepted": true,
  "reason": null,
  "effect": "The shade travels fully open.",
  "wire": {"verb": "set_position", "http_status": 200, "response": {"err": 0}},
  "verified": true,
  "verify_error": null,
  "verify": {"field": "position", "expected": 1, "read": 1},
  "ledger_ref": "3f2c…",
  "requires": [],
  "state": {"position": 1, "battery": 3, "signal": -84}
}
```

- `accepted`: the device took the command.
- `verified`: the device was read again and agrees. `null`: not checked. `false`: checked, and it does not agree.
- `ledger_ref`: the row in the store of a command that was taken. The row is written behind the command, so a store that is away delays nothing.
- **Every command that may have reached a device leaves a row**, and its `outcome.accepted` says what came back: `true`, it was taken; `false`, the
  device or its vendor said no; `null`, no answer came, and the device may have acted. What this program refuses itself leaves none.
- `requires`: what was read before the command, and whether it was as it must be.

**A vendor's 200 is not a success.** PowerView answers a failed move with HTTP 200 and `{"err": 209}`. The door reads the vendor's own verdict, sets
`accepted: false`, and says in `reason_means` what the vendor's code means.

**A gateway that answers for a thing is not the thing.** A Hue bridge accepts a command for a lamp it cannot hear, and reads the requested value back. So
where a type has the field `reachable` and it reads false, `verified` is `false`, whatever the other fields say.

## Refusals, 409

| Reason | Means |
|---|---|
| `no-such-device`, `ambiguous` | No device has that name, or several do. The likeliest is never picked |
| `no-such-type`, `read-only-type`, `no-such-verb` | The type is not described, takes no verb, or not this one |
| `no-such-param`, `missing-param`, `bad-parameter`, `out-of-range` | Compared with what the type declares |
| `not-controllable`, `inventory-only` | It is marked so, and says why; or nothing can reach it |
| `no-such-route`, `not-implemented-route`, `no-such-driver`, `driver-cannot` | The device has no such route, or its driver has no such call |
| `confirmation-required` | It cannot be undone, and `confirm` was not sent |
| `precondition-unmet`, `stale-precondition`, `not-carried`, `unknown-precondition` | Something must be so before this command, and it is not, or could not be read |
| `not-admitted`, `wrong-world` | See "Who may" |
| `not-owner` | This server does not own the reach. Nothing was sent |
| `busy`, `warming`, `deadline` | The queue is full, the reach was not read yet, or the time ran out before it was sent |
| `family-lost` | Its gateway does not list its members now |
| `unreachable` | The address did not answer |

The full list is `api/refusals.py`. Other statuses: **401** nothing was presented where an identity is needed, **422** the request has not the right shape,
**503** something rakhwala needs did not answer.

## Reads

`/health`, `/actuator/health`, `/v1/register/device_types` and `/v1/register/schema` are open, and say nothing of a home. Every other read wants to know who
asks. `RAKHWALA_READS` says what happens to a caller without a name: `closed` refuses, `watch` answers and writes one line an hour that begins `reads:`.
It has no default.

    GET /v1/state                 every reading of every device, from memory: value, time and source
    GET /v1/state/{device}        one device, with how old each value may be
    GET /v1/act/{device}          one device read now, for a caller who may; the vendor is asked
    GET /v1/register              everything the register knows
    GET /v1/register/devices      the devices; `lost` names a gateway that did not answer, and its devices are then the last ones known
    GET /v1/register/device_types the verbs and state fields of each type
    GET /v1/register/drivers      each verb as a wire call, and the vendor's error codes
    GET /v1/attention             the devices that need a person, and why
    GET /v1/grid                  a row for each type of device, a column for each home

In the grid, `unknown_because` says that a cell is empty because a gateway did not answer. Show it: an empty cell alone reads as "there is none".

## Adding a vendor

1. A row in `api/data/register/drivers.json`: its verbs as wire calls, its read, its error codes.
2. A row in `api/data/register/device-types.json`, if the kind is new: verbs, params, how long it takes, what proves it.
3. Routes: in `devices.json`, or in a template of `homes.json`.
4. Where its answers need reading, an arm in `calls._accepted` and one in `readings._state`. "Did it work" is the vendor's own language, and is written once.
