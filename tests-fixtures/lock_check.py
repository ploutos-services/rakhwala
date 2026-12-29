"""Does a made list of packages hold what we ask for, each package with its digests? It asks no network, so it cannot see a
package that another one brings and the list lacks: pip refuses that one where the list is installed in an empty environment."""
import re

_ASKED = re.compile(r"([A-Za-z0-9._-]+)==([^\s;\\]+)")


def _name(text):
    return re.sub(r"[-_.]+", "-", text).lower()


def asked(text):
    """{package: version} of the file a person writes, and [the lines that name no version]."""
    pins, loose = {}, []
    for line in (x.split(" #")[0].strip() for x in text.splitlines()):
        if not line or line.startswith(("#", "-c ")):
            continue
        m = _ASKED.fullmatch(line)
        if m:
            pins[_name(m.group(1))] = m.group(2)
        else:
            loose.append(line)
    return pins, loose


def held(text):
    """{package: (version, how many digests)} of the made list, and [the lines that are none of it]."""
    out, odd, last = {}, [], None
    for line in (x.strip() for x in text.splitlines()):
        if not line or line.startswith("#"):
            continue
        body = line.removesuffix("\\").strip()
        m = _ASKED.fullmatch(body)
        if m:
            last = _name(m.group(1))
            out[last] = (m.group(2), 0)
        elif re.fullmatch(r"--hash=sha256:[0-9a-f]{64}", body) and last:
            out[last] = (out[last][0], out[last][1] + 1)
        else:
            odd.append(line)
    return out, odd


def faults(asked_text, held_text, under=None):
    """[a sentence for each fault]. `under` is the made list this one is laid on: what both hold has one version."""
    pins, loose = asked(asked_text)
    have, odd = held(held_text)
    below = held(under)[0] if under else {}
    return ([f"{line!r} names no version" for line in loose] + [f"{line!r} is no package and no digest" for line in odd]
            + [f"{n} is asked for at {v} and the list has {have.get(n, ('none',))[0]}" for n, v in pins.items() if have.get(n, ("",))[0] != v]
            + [f"{n} has no digest" for n, (_v, digests) in have.items() if not digests]
            + [f"{n} is {have[n][0]} here and {below[n][0]} in the list below" for n in have if n in below and have[n][0] != below[n][0]])
