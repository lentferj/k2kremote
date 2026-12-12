# SPDX-License-Identifier: GPL-2.0-or-later
"""Shared helpers for hardware probes (real K2000R)."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from k2kremote.midi_bridge import MidiBridge

def connect(device_id=0, timeout=5.0):
    # Auto-probe every port for the K2000 (matches ScreenReply, so a MIDI-thru
    # echo of the request isn't mistaken for the device — robust on any rig).
    # Generous operational timeout on purpose: GETGRAPHICS alone takes 962.7 ms,
    # so anything near 1 s cannot tell "slow" from "dead" and probes end up
    # reporting stalls that never happened.
    return MidiBridge.autodetect(device_id=device_id, timeout=timeout)


def parse_program_selection(reply: str):
    """Split a SysEx 0x16 ProgramMode reply into ``(idno, name)``.

    Two spellings have been recorded off the instrument, and a probe must not
    pick one of them:

    * ``'3 BriteGrand'`` -- id, **space**, name. Measured in plain ProgramMode
      on 2026-12-12 (``probes/p46_browser_select.py``, RESOLUTION_NOTES §94).
    * ``'200*Med. RainStick 1'`` -- id, ``*``, name. Recorded by ``p41`` and, in
      the notes, on the ``CHANLS`` page's ``Program`` row (§28).

    Whether the separator is a property of the value, of the page, or of some
    state neither probe controlled is not established; so both are accepted and
    the caller still has to compare id *and* name. Rejecting the space form is
    what made the first p46 run report the whole LCD as "the selection", and
    requiring ``*`` only would fail p41 on this unit.

    Raises ``ValueError`` when the reply is empty or does not begin with an id,
    which is what a non-ProgramMode page looks like.
    """
    text = (reply or "").strip()
    if not text:
        raise ValueError("empty ParameterValue reply")
    if "*" in text:
        id_part, _, name = text.partition("*")
    else:
        id_part, _, name = text.partition(" ")
    try:
        idno = int(id_part.strip())
    except ValueError as exc:
        raise ValueError(
            f"{reply!r} does not begin with a program id; the panel is probably "
            "not showing a program selection"
        ) from exc
    return idno, name.strip()
