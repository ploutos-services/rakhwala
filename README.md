# rakhwala

*Rakhwala* (रखवाला) is Hindi for a keeper. rakhwala keeps a home: one API over the devices in it, whoever made them, and rules that run beside
it. It runs in the home, on your own machine.

By Umesh Mittal. Copyright Ploutos Services LLC, under the Apache License 2.0.

**This is an alpha, 0.1.0.** It has run two homes. **Each driver has been tried only on the devices of those homes:** another model or firmware may
answer differently. The API may still change. Those homes run the private repository this was taken from; they will move to this one.

## What a home gets

- **One list of devices.** Each with its room, its type, and how it is reached. A device that cannot be reached is listed, and says why.
- **One way to command.** You name a device and a verb. rakhwala finds the wire, the address and the vendor's own words for it.
- **The truth about a command.** `accepted`: the device took it. `verified`: the device was read again and did it. They are two answers, because vendors
  answer "success" for a lamp that is switched off at the wall.
- **A refusal with its reason.** Nothing is guessed: an unclear name, a value out of range, or a person who may not is refused by name, before anything is sent.
- **Every reading with its age.** Reading rakhwala costs a device nothing: one session for each device or gateway, read at a pace you set.
- **Rules that own up.** Each rule keeps what it saw, what it decided and what it did. A rule that fails or stops is reported.
- **Everything is kept.** Readings, commands and decisions, in [khajana](https://github.com/ploutos-services/khajana).

**What it does not have:** pages, a phone app, voice, or buttons to add a device. It is an API, and a home is set up in files.

## Try it

With Docker:

    git clone https://github.com/ploutos-services/rakhwala && cd rakhwala
    docker build -t rakhwala . && docker run --rm rakhwala

Or with Python 3.11.5 to 3.13, on Linux:

    pip install -r api/requirements.txt
    python3 demo/run.py --try

It starts a cottage that does not exist, with pretend lamps, shades, a music player and a car charger. It lists them, switches a lamp on, and is refused
twice. `python3 demo/run.py` alone leaves it running, and `demo/try.py` shows each request.

The demo's store and sign-in are pretend too. A home that is kept needs the real ones, below.

## Use it

    GET  /v1/register/devices         every device
    GET  /v1/state/Hall%20lamp        what it last said, each value with its age
    GET  /v1/attention                the devices that need a person, and why
    POST /v1/act                      {"device": "Hall lamp", "verb": "on"}

`/v1/act` wants to know who asks: a program by its certificate, a person by a token from your sign-in, with the role `operator` on the client `rakhwala`.
Who reads is asked the same way: a person with the role `viewer` may look and command nothing, and `homes.json` names the programs in `readers`. To add
that to a home that runs already, set `RAKHWALA_READS` to `watch` first: it answers everybody and writes down who has no name yet. Then `closed`. [api/ACT-API.md](api/ACT-API.md) has every field and every refusal.

## What it speaks to

| Kind | Drivers |
|---|---|
| Lights and shades | Philips Hue, Lutron RadioRA 2, Hunter Douglas PowerView (Gen 3), Somfy TaHoma |
| Climate and water | Honeywell Total Connect Comfort, Trane Nexia, Gree mini-splits, Rinnai, Pentair ScreenLogic |
| Kitchen and laundry | Miele, GE SmartHQ, LG ThinQ |
| Sound and pictures | BluOS, Integra and Onkyo receivers, Sony Bravia, Samsung |
| Security and doors | alarm.com, Ring |
| Power | Enphase, Tesla Wall Connector, UPSes by NUT, WattBox |
| Network and the rest | eero, MikroTik (the list of devices on the network), Tuya |

Lutron's protocol is Lutron's own document, *Lutron Integration Protocol* (040249), on their site; the repeater must have integration switched on.

**Three vendors ask for a key of their app,** which is theirs and is not here. Without it that driver is off, and the others run. You supply it in
`homes.json`, under `vendor_apps`:

| Vendor | Names |
|---|---|
| `rinnai` | `pool_id`, `client_id`, `api_key` |
| `thinq` | `api_key` |
| `smarthq` | `client_id`, `client_secret`, `redirect_uri` |

Miele and SmartThings want an application of your own, registered with them. Some of these clouds are not documented for the public: read the vendor's terms.

## Keep a home with it

**Around it** it needs:

| | |
|---|---|
| A store | [khajana](https://github.com/ploutos-services/khajana), with one key for the API, one for the rules and one for the jobs |
| A proxy | it ends the caller's TLS, and shows its own client certificate to rakhwala |
| Sign-in, for people | any OpenID Connect issuer. Without one, only programs command |
| Alerts | an Alertmanager. Without one, the rules run and nobody is told |

[neenv](https://github.com/ploutos-services/neenv) sets up such ground.

**The home is four files.** The ones here are the cottage's. Keep yours in a folder of your own, and name it in `RAKHWALA_SETTINGS`; this repository
then stays as it came, and an update is a `git pull`.

| File | Says |
|---|---|
| `homes.json` | the homes, their time zones, what you call them and where they are (two decimals tell the neighbourhood and not the door), the gateways, and the *names* of the variables that carry each login. Never a password |
| `devices.json` | the devices that no gateway lists, each with its address. With a MikroTik router, its leases list them |
| `rules.json` | the rules this home runs, and their settings. A rule that is not here does not run |
| `service.json` | every variable rakhwala reads, and what it is for |

Commands and rules of your own go in a folder `ours` there: its `COMMANDS` join rakhwala's.

A TaHoma or an Enphase gateway shows a certificate that no authority signed for you. rakhwala speaks to it only when you keep that certificate: on the
house's own network, `python3 rakhwala.py certificate <host> <port>` prints it (TaHoma 8443, Enphase 443); put it in `certificates/https-tahoma.pem` or
`certificates/http-enphase.pem` of that folder. A gateway that later shows another one is refused, and the reason says so.

**The programs:**

    python3 rakhwala.py api                    the server
    python3 rakhwala.py register --publish     saves the devices in the store; daily
    python3 rakhwala.py <rule> --watch         one process for each rule
    python3 rakhwala.py <any of them> --check  what it lacks, by name; changes nothing

**The rules:** `timed` (a device on and off by the clock), `arrive` (lights and garage door when a phone comes home), `presence` (thermostats follow the
alarm panel), `shades` (weak batteries), `ups` (weak batteries and lost power).

**Only one server commands.** Each path to a device belongs to one server, named in `RAKHWALA_OWNS_REACHES`. A copy you develop on owns none: it reads
through the first, and cannot switch anything.

## Safety

- **Start with a lamp.** Read a device for some days before you command it. Then try locks, doors, ovens and heaters while standing beside them.
- A command that cannot be undone wants `"confirm": true`.
- The garage rule opens the door only when the alarm panel says that nobody armed it. With `garage_answer_minutes` in `rules.json` it opens
  once, and not again until a person enables it from the chat (`logic/arrive.py`, `logic/once.py`).
- No smoke alarm, lock or medical device should depend on this.

## The tests

    pip install -r requirements-tests.txt
    python3 run-tests.py
    python3 seen_to_fail.py play .      # breaks the program in a copy, once for each test, and asks that the test goes red

They need git and this folder writable, and no device, no network and no store.
