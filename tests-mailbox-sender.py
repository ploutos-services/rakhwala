#!/usr/bin/env python3
"""The alarm's sign-in code is taken only from the vendor's own mail (api/otp_mailbox.py).

The mailbox takes mail from anyone. Through `read_code`, with Gmail's answers made here:

  * the vendor's mail, vouched for by the receiver, gives its code
  * another sender's code is never taken, whatever its subject says
  * the vendor's address typed by someone else is refused: no verdict, a failed one, another server's, or one the
    message brought with it

    python3 tests-mailbox-sender.py
"""
import pathlib
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent / "api"))
import otp_mailbox

FAILED = []


def check(label, ok, detail=""):
    print(f"{'ok  ' if ok else 'FAIL'}  {label}" + (f"\n          {detail}" if detail and not ok else ""))
    if not ok:
        FAILED.append(label)


VENDOR = f'"An Installer, Inc." <{otp_mailbox.SENDER}>'
PASS = ("mx.google.com;\r\n       dkim=pass header.i=@alarm.com header.s=s1;\r\n       spf=pass smtp.mailfrom=alarm.com;"
        "\r\n       dmarc=pass (p=QUARANTINE sp=QUARANTINE dis=NONE) header.from=alarm.com")
FAIL = PASS.replace("dmarc=pass", "dmarc=fail")
BOX = {}


def mail(sender, *verdicts, code="111111", subject="Verify Sign-in"):
    return {"internalDate": str(int(time.time() * 1000)), "snippet": f"Your code is {code}",
            "payload": {"headers": [{"name": "Authentication-Results", "value": v} for v in verdicts]
                        + [{"name": "From", "value": sender}, {"name": "Subject", "value": subject}]}}


def gmail(url, _token):
    if "?q=" in url:
        return {"messages": [{"id": k} for k in BOX]}
    return BOX[url.rsplit("/", 1)[1].partition("?")[0]]


otp_mailbox._gmail_token = lambda: "suite"   # pragma: allowlist secret
otp_mailbox._gmail_get = gmail
otp_mailbox.MAILBOX_POLL_SECONDS = 0.01


def code_of(*mails):
    """The code one poll takes from a mailbox holding these messages, newest first."""
    BOX.clear()
    BOX.update({f"m{i}": m for i, m in enumerate(mails)})
    return otp_mailbox.read_code(0, time.time() + 0.05)


check("the vendor's own mail gives its code", code_of(mail(VENDOR, PASS)) == "111111")
check("another sender's code is not taken",
      code_of(mail("x@example.com", PASS.replace("alarm.com", "example.com"), subject="verification code")) is None)
check("with both in the mailbox, the vendor's is the one taken",
      code_of(mail("x@example.com", PASS, code="222222"), mail(VENDOR, PASS)) == "111111")
check("the vendor's name on another address is refused",
      code_of(mail(f'"{otp_mailbox.SENDER}" <x@example.com>', PASS)) is None)
check("a second address beside the vendor's is refused", code_of(mail(VENDOR + ", x@example.com", PASS)) is None)
check("the vendor's address with a failed verdict is refused", code_of(mail(VENDOR, FAIL)) is None)
check("the vendor's address with no verdict is refused", code_of(mail(VENDOR)) is None)
check("another server's verdict is refused", code_of(mail(VENDOR, PASS.replace("mx.google.com", "mx.example.com"))) is None)
check("a verdict the message brought with it is refused", code_of(mail(VENDOR, FAIL, PASS)) is None)
check("a verdict about another domain is refused",
      code_of(mail(VENDOR, PASS.replace("header.from=alarm.com", "header.from=alarm.com.example.com"))) is None)
check("a pass written into another part of a failed verdict is refused",
      code_of(mail(VENDOR, FAIL.replace("spf=pass", "spf=pass x; dmarc=pass header.from=alarm.com"))) is None)
check("the check's row counts the vendor's mail alone",
      BOX.update({"m0": mail("x@example.com", PASS)}) is None and otp_mailbox.mailbox_row().startswith("no message"))
check("the search asks for the vendor's mail alone", otp_mailbox.OTP_QUERY.endswith("from:" + otp_mailbox.SENDER)
      and " OR " not in otp_mailbox.OTP_QUERY)

print("\nstatus:", "ok" if not FAILED else "FAILED")
sys.exit(1 if FAILED else 0)
