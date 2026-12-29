"""The proof of `command-check --save-rows`, over whatever khajana the caller started: a rule's process
ends with khajana itself away and leaves its rows in the journal, and the command saves them from there.
(With only the database away khajana takes the row, so nothing is left behind.) Nothing in the
application imports this."""
import json
import os
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent


def scenario(check):
    here = os.environ["KHAJANA_URL"]

    def cut():
        os.environ["KHAJANA_URL"] = "http://127.0.0.1:9"

    def back():
        os.environ["KHAJANA_URL"] = here
    from logic import memory
    ledger = memory.ledger
    rule = memory.Rule("suite-journal", converges=False)
    said = []
    book = memory.Book(rule, say=said.append)
    owed = {"device": "somfy:1", "verb": "off", "params": {}, "day": "2026-12-24", "due": "2026-12-24T13:00:00+00:00"}

    def row(subject, **k):
        return book.row(subject, memory.on("schedule"), readings=[{"key": subject, "value": 0.1}],
                        decision={"decision": "on-sent", "words": "a \"quoted\" é"}, **k)
    first = row("led")
    book.write(first)
    check("a row saved while the store answers", book.finish(20) == 0, said)
    cut()
    lost = [row("led", owed=owed, complete=False, retry=memory.CLOCK), row("lamp")]
    [book.write(r) for r in lost]
    left = book.finish(2)
    check("khajana away at a rule's end: two rows stay in the journal", left == 2 and
          sum("ledger-unwritten {" in s for s in said) == 2, said)
    host = "Dec 24 05:44:29 cottage python[2722408]: "
    journal = "".join(host + s + "\n" for s in ["the rule's other words", *said])

    def command(text):
        r = subprocess.run([sys.executable, str(ROOT / "rakhwala.py"), "command-check", "--save-rows"],
                           input=text, capture_output=True, text=True, timeout=120, check=False)
        return r.returncode, r.stdout + r.stderr

    rc, out = command(journal)
    check("the command while the store is away saves nothing and ends red", rc == 1 and "0 saved" in out, (rc, out[-900:]))
    back()
    rc, out = command(journal)
    check("the store back: both rows are saved from the journal's lines and read back equal",
          rc == 0 and "2 saved" in out and out.count("read back equal") == 2, (rc, out[-900:]))
    newest = ledger.read_newest(rule.name, "led")
    check("  ...the row that owes an act is the newest the rule reads, whole",
          newest and newest["owed"] == owed and memory.is_owed_unpaid(newest)
          and newest["decision"] == lost[0]["decision"], newest)
    rc, out = command(journal + journal)
    check("a second run saves nothing", rc == 0 and "0 saved" in out and out.count("not saved again") == 2, (rc, out[-900:]))
    changed = dict(lost[1], reason="changed by hand")
    rc, out = command("ledger-lost " + json.dumps(changed))
    check("a row that is there and differs is named and left as it is", rc == 1 and "differs in reason" in out
          and ledger.read_newest(rule.name, "lamp")["reason"] is None, (rc, out[-900:]))
    whole = next(s for s in said if "ledger-unwritten {" in s)
    for what, text in (("a line cut short", whole[:-9]), ("another table's row", 'ledger-lost {"ledger_ref": "x"}'),
                       ("no such line", "nothing here\nledger-unwritten 2\n")):
        rc, out = command(text)
        check(f"{what}: red, and nothing saved", rc == 1 and "0 saved" in out, (rc, out[-500:]))
