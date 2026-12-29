"""The sign-in of each kind that holds a session, and the held session handed to a call."""
import typing

import adc
import enphase
import lutron
import miele
import nexia
import pentair
import ring
import rinnai
import seam
import smarthq
import smartthings
import somfy
import tcc
import wire

SIGN_IN = {
    "adc": adc.sign_in,
    "telnet-lutron": lutron.sign_in,
    "https-nexia": nexia.sign_in,
    "https-rinnai": rinnai.sign_in,
    "https-tcc": tcc.sign_in,
    "https-miele": miele.sign_in,
    "https-ring": ring.sign_in,
    "https-smartthings": smartthings.sign_in,
    "https-smarthq": smarthq.sign_in,
    "https-tahoma": somfy.sign_in,
    "tcp-screenlogic": pentair.sign_in,
    "http-enphase": enphase.sign_in,
}


def _session_for(kind: typing.Any, values: dict[str, typing.Any]) -> dict[str, typing.Any]:
    provider = getattr(seam._SESSION, "provider", None)
    sign_in = SIGN_IN.get(kind)
    if provider is None or sign_in is None:
        return values
    try:
        return dict(values, session=provider(sign_in, values))
    except wire.WireFailure as e:
        # A SIGN-IN'S VERDICT IS NAMED LIKE ANY EXCHANGE'S: the token's wait, its refusal,
        # a lockout, an unanswered refresh.
        raise seam._refuse(e) from e
