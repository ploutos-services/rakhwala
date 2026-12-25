#!/usr/bin/env python3
"""The BluOS read serves `model`, which its driver row carries for an audio device.

  * a read returns /Status's fields and the model /SyncStatus names
  * /SyncStatus is asked once per held wire and address, not on every read
  * a /SyncStatus that does not answer leaves model null for that read and is asked again
"""
import pathlib
import sys

REPO = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(REPO / "api"))

import bluos  # noqa: E402
import wire   # noqa: E402

failures = []


def check(label, ok, detail=""):
    print(("ok    " if ok else "FAIL  ") + label + ("" if ok else f"\n          {detail}"))
    if not ok:
        failures.append(label)


STATUS = (b"<status><state>play</state><volume>40</volume><mute>0</mute><service>Spotify"
          b"</service><title1>Song</title1><title2>Artist</title2><secs>10</secs>"
          b"<totlen>200</totlen></status>")
SYNC = b'<SyncStatus brand="Bluesound" modelName="NODE" model="N130" />'


class Wire:
    def __init__(self, sync_answers=True):
        self.sent, self.sync_answers = [], sync_answers

    def send(self, cls, method, url):
        self.sent.append(url.rsplit(":11000", 1)[1])
        if url.endswith("/SyncStatus"):
            if not self.sync_answers:
                raise wire.Unanswered("timed out")
            return wire.Answer(200, {}, SYNC, url)
        return wire.Answer(200, {}, STATUS, url)


w = Wire()
got = bluos.read(w, "10.0.0.5")
check("a read serves the model /SyncStatus names", got.get("model") == "Bluesound NODE (N130)",
      str(got))
check("  ...beside /Status's fields", got.get("volume") == 0.4 and got.get("playing") is True,
      str(got))
bluos.read(w, "10.0.0.5")
check("/SyncStatus is asked once per held wire and address",
      w.sent.count("/SyncStatus") == 1 and w.sent.count("/Status") == 2, str(w.sent))
w = Wire(sync_answers=False)
got = bluos.read(w, "10.0.0.6")
check("a /SyncStatus that does not answer leaves model null and the read stands",
      got.get("model") is None and got.get("state") == "play", str(got))
w.sync_answers = True
check("  ...and the next read asks again", bluos.read(w, "10.0.0.6").get("model")
      == "Bluesound NODE (N130)", str(w.sent))

print("\nstatus:", "FAILED" if failures else "PASSED")
sys.exit(1 if failures else 0)
