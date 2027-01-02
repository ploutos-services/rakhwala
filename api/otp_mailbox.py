"""The OTP mailbox the owner's alarm.com mint reads.

A NON-DRIVER CLIENT, IN A MODULE OF ITS OWN. Reading the mailbox is not a device exchange: it is
not recorded, and its answers — mail, the code — never reach `recording()`. The owner imports this
module and hands the mint `read_code` as a callable; the alarm.com driver and its wire import no
non-driver client, so the wire walk's rule stands unchanged. It is on the scan's list of
non-driver clients (api/clients.json).

A CODE COUNTS ONLY FROM THE VENDOR. Anyone can mail this mailbox, and anyone can type the vendor's
address as the sender. So a message is considered only when it is from SENDER and Google, which
received it, says that the sender's domain vouches for it (DMARC).

    read_code(after_epoch, deadline)   the first six-digit run in a message newer than
                                       `after_epoch`, polled until `deadline`; blocking — the mint
                                       awaits it on a thread of its own
    mailbox_row()                      `api --check`'s row: the newest message the matcher
                                       considers, by subject and age — never its code
"""
import time
import typing

import web_address

# The mailbox poll inside one mint, and its pace.
MAILBOX_POLL_SECONDS = 10


class NotConfigured(Exception):
    """The mailbox the mint reads is not handed to this process."""


SENDER = "notifications@alarm.com"
RECEIVER = "mx.google.com"          # whose verdict on a message is believed
OTP_QUERY = f"newer_than:1h from:{SENDER}"


def _gmail_blob() -> dict[str, str]:
    import json
    import os
    raw = os.environ.get("ADC_OTP_GMAIL_JSON") or ""
    if not raw:
        raise NotConfigured("ADC_OTP_GMAIL_JSON is not set — the owner's mint reads the code "
                            "from that mailbox")
    try:
        return json.loads(raw)
    except ValueError:
        if not os.path.exists(raw):
            raise NotConfigured("ADC_OTP_GMAIL_JSON is neither JSON nor a path to it")
        return json.load(open(raw))


def _gmail_token() -> typing.Any:
    import json
    import urllib.parse
    import urllib.request
    j = _gmail_blob()
    body = urllib.parse.urlencode({"client_id": j["client_id"],
                                   "client_secret": j["client_secret"],
                                   "refresh_token": j["refresh_token"],
                                   "grant_type": "refresh_token"}).encode()
    r = json.load(urllib.request.urlopen(urllib.request.Request(j["token_uri"], data=body),
                                         timeout=20))
    return r["access_token"]


def _gmail_get(url: str, token: str) -> typing.Any:
    import json
    import urllib.request
    return json.load(urllib.request.urlopen(
        urllib.request.Request(url, headers={"Authorization": "Bearer " + token}), timeout=20))


def is_the_vendors(headers: list[dict[str, str]]) -> bool:
    """Is this message from SENDER, by the receiver's own verdict? The receiver writes its verdict on top, so only
    the first one is read: one further down came with the message. A verdict that names DMARC twice is refused
    unless both pass, because a sender can write text into its other parts."""
    import email.utils
    said = [h["value"] for h in headers if h["name"].lower() == "from"]
    if [a.lower() for _, a in email.utils.getaddresses(said)] != [SENDER]:
        return False
    verdict = next((h["value"] for h in headers if h["name"].lower() == "authentication-results"), "")
    server, *parts = [" ".join(p.split()).lower() for p in verdict.split(";")]
    dmarc = [p.split() for p in parts if p.startswith("dmarc=")]
    domain = "header.from=" + SENDER.partition("@")[2]
    return server == RECEIVER and bool(dmarc) and all(p[0] == "dmarc=pass" and domain in p for p in dmarc)


def mailbox_messages(after_epoch: int = 0, limit: int = 10) -> typing.Any:
    """[(epoch, subject, from, text)] — the messages the matcher would consider, newest first."""
    token = _gmail_token()
    base = "https://gmail.googleapis.com/gmail/v1/users/me/messages"
    out = []
    lst = _gmail_get(base + web_address.path("?q={q}&maxResults={n}", q=OTP_QUERY, n=limit), token)
    for m in lst.get("messages", []):
        full = _gmail_get(base + web_address.path("/{id}?format=full", id=m["id"]), token)
        at = int(full.get("internalDate", 0)) / 1000
        if at < after_epoch:
            continue
        headers = full.get("payload", {}).get("headers", [])
        if not is_the_vendors(headers):
            continue
        hdrs = {h["name"].lower(): h["value"] for h in headers}
        out.append((at, hdrs.get("subject", ""), hdrs.get("from", ""),
                    full.get("snippet", "") + " " + hdrs.get("subject", "")))
    return out


def read_code(after_epoch: typing.Any, deadline: typing.Any) -> typing.Any:
    """THE MAILBOX SEAM: the first six-digit run in a message newer than `after_epoch`, polled
    until `deadline` (an epoch). Blocking; the mint awaits it on a thread of its own."""
    import re
    code = re.compile(r"\b(\d{6})\b")
    while time.time() < deadline:
        for _at, _subject, _from, text in mailbox_messages(after_epoch):
            hit = code.search(text)
            if hit:
                return hit.group(1)
        time.sleep(MAILBOX_POLL_SECONDS)
    return None


def mailbox_row() -> str:
    """`api --check`'s mailbox row: the newest message the matcher considers, by subject and
    age — never its code."""
    msgs = sorted(mailbox_messages(), reverse=True)
    if not msgs:
        return "no message the matcher considers in the last hour"
    at, subject, sender, _text = msgs[0]
    return f"newest {int(time.time() - at)}s old, subject {subject!r} from {sender!r}"
