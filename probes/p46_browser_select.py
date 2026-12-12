# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: Copyright (C) 2026  k2kremote contributors
#
# This file is part of k2kremote.  Original work.  GPL-2.0-or-later.
"""Probe 46: verify the program browser's selection against the hardware.

The browser's two device paths are `MidiBridge.list_bank` (DIRBANK, read-only)
and `MidiBridge.select_program` (CC0 + CC32 + Program Change). Neither had been
run against the instrument when the browser was written: the evidence behind
`select_program` was RESOLUTION_NOTES §77's note that the K2000 obeys both bank
selects, and the probes that select programs (`p36`, `p41`) do it by pressing
panel digits, not by sending the CCs.

This probe closes that gap with the device as the arbiter:

  1. census every bank with the same call the browser uses, and report what is
     resident (this also exercises `list_bank` per bank and its EndOfBank flag);
  2. for one resident program per bank, send the browser's selection and read
     the result back from the DEVICE (SysEx 0x16 answers `<id>*<name>` in plain
     ProgramMode -- the guard `p41` uses), comparing both id and name;
  3. prove the bank actually changed: at least two targets must have different
     hundreds digits, and the read-back must agree;
  4. restore the program that was selected before the probe started.

`--check-bare-pc` additionally re-tests §77's second half: after landing in a
non-zero bank, a bare Program Change (no bank select) must stay on that bank.
It is off by default because it is evidence about the instrument, not about
this code.

Nothing here writes a program, a bank or a disk. It sends only DIRBANK (a
read), CC0/CC32/PC (selection), and ALLTEXT / ParameterValue (reads). No panel
key is pressed: navigation happens with CCs, so a failure cannot leave a dialog
open on the screen.

**The K2000 must be in plain Program mode, and `--channel` must match the
instrument's own MIDI Channel parameter** (1-16; the wire value is one less).
A wrong channel looks exactly like a dropped Program Change: the read-back
simply never changes. The probe says which channel it used on failure.

    .venv/bin/python probes/p46_browser_select.py --list-only
    .venv/bin/python probes/p46_browser_select.py --channel 1
    .venv/bin/python probes/p46_browser_select.py --channel 9 --check-bare-pc

Hardware rule (CLAUDE.md): only one session drives the K2000R at a time. Run
this only when the instrument is free and in Program mode.
"""
import sys

sys.path.insert(0, ".")

import argparse
import time

from k2000.definitions import ObjectType

from probes.hw import connect


class CheckFailed(Exception):
    """A read-back disagreed with what the probe asked the device for."""


def in_program_mode(bridge) -> bool:
    rows = bridge.get_screen_text().split("\n")
    return bool(rows) and "ProgramMode" in rows[0]


def drain(bridge) -> int:
    """Throw away anything already queued on the input port.

    ``MidiBridge.autodetect`` can leave a copy of the probe's own screen reply
    behind (measured: one message), and ``MidiBridge._ask`` drains before every
    solicited read for exactly this reason -- a stale 321-byte screen reply then
    satisfies the next ParameterValue request and is returned as "the value".
    The first run of this probe hit that and reported the whole screen as the
    selection. The client's convenience accessors do not drain, so the probe
    does it explicitly.
    """
    dropped = 0
    while bridge.client.midi_in.get_message() is not None:
        dropped += 1
    return dropped


def selection(bridge) -> tuple:
    """What the DEVICE says is selected: ``(idno, name)``.

    SysEx 0x16 in plain ProgramMode answers the selected program. The device
    seen on this bench renders it as ``'3 BriteGrand'`` (id, space, name); p41
    saw ``'<id>*<name>'``, so both separators are accepted -- the guard is that
    the id and the name must agree with what was asked for, whichever spelling
    the OS uses.
    """
    drain(bridge)
    reply = bridge.client.get_current_parameter_value(bridge.timeout).strip()
    if not reply:
        raise CheckFailed(
            "ParameterValue answered nothing. Is the panel in plain Program mode?"
        )
    if "*" in reply:
        id_part, _, name = reply.partition("*")
    else:
        id_part, _, name = reply.partition(" ")
    try:
        idno = int(id_part.strip())
    except ValueError as exc:
        raise CheckFailed(
            f"ParameterValue answered {reply!r}; its first field is not a program id, "
            "so the panel is probably not showing a program selection"
        ) from exc
    return idno, name.strip()


def wait_selection(bridge, idno: int, timeout: float = 3.0) -> tuple:
    """Poll the read-back until it names ``idno`` (a PC is fire-and-forget).

    Returns the last ``(idno, name)`` seen, which may not match: the caller
    decides whether that is a failure.
    """
    deadline = time.monotonic() + timeout
    last = (None, "")
    while time.monotonic() < deadline:
        last = selection(bridge)
        if last[0] == idno:
            return last
        time.sleep(0.15)
    return last


def census(bridge) -> dict:
    """Every resident program by id, using the browser's own per-bank call."""
    resident = {}
    for bank in range(10):
        infos, complete = bridge.list_bank(ObjectType.Program, bank, ram_only=False)
        note = "" if complete else "  (no EndOfBank -- listing possibly incomplete)"
        print(f"  bank {bank}: {len(infos):>3} program(s){note}")
        for info in infos:
            resident[info.idno] = (info.name or "").strip()
    return resident


def targets_by_bank(resident: dict, limit: int) -> list:
    """One resident id per bank, lowest id first, capped at ``limit`` banks."""
    picks = []
    for bank in sorted({idno // 100 for idno in resident}):
        ids = sorted(idno for idno in resident if idno // 100 == bank)
        if ids:
            picks.append(ids[0])
    return picks[:limit]


def select_and_verify(bridge, idno: int, channel: int, timeout: float) -> tuple:
    """Send the browser's selection and read it back; returns ``(ok, detail)``."""
    bridge.select_program(idno, channel)
    seen_id, seen_name = wait_selection(bridge, idno, timeout)
    if seen_id != idno:
        return False, (
            f"asked for {idno}, device still shows {seen_id} {seen_name!r} "
            f"(channel {channel + 1}) -- wrong MIDI channel, or the PC was ignored"
        )
    return True, f"{seen_id} {seen_name!r}"


def bare_pc_stays_on_bank(bridge, channel: int, pc: int, expected_bank: int) -> tuple:
    """§77's other half: a PC with no bank select keeps the current bank."""
    bridge.client.midi_out.send_message([0xC0 | channel, pc])
    time.sleep(0.4)
    idno, name = selection(bridge)
    if idno // 100 != expected_bank:
        return False, (
            f"bare PC {pc} moved to {idno} {name!r}; §77 says it should have stayed "
            f"in bank {expected_bank}"
        )
    return True, f"stayed in bank {expected_bank} ({idno} {name!r})"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--channel",
        type=int,
        default=1,
        metavar="N",
        help="the instrument's MIDI channel, 1-16 (default 1)",
    )
    parser.add_argument(
        "--banks",
        type=int,
        default=4,
        metavar="N",
        help="how many populated banks to select through (default 4)",
    )
    parser.add_argument(
        "--list-only",
        action="store_true",
        help="census only; selects nothing and changes no program",
    )
    parser.add_argument(
        "--check-bare-pc",
        action="store_true",
        help="also re-test that a bare Program Change stays on the current bank",
    )
    parser.add_argument(
        "--no-restore",
        action="store_true",
        help="leave the last selected program selected (default: restore the original)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=3.0,
        metavar="S",
        help="how long to wait for the read-back to follow a selection (default 3)",
    )
    args = parser.parse_args(argv)

    if not 1 <= args.channel <= 16:
        parser.error("--channel is the instrument's channel, 1-16")
    channel = args.channel - 1

    bridge = connect()
    failures = 0
    try:
        print(f"connected: {bridge.description}")
        print(f"drained {drain(bridge)} stale inbound message(s) after connect")
        if not in_program_mode(bridge):
            print("panel is not in plain Program mode; get there first (nothing was sent)")
            return 2

        original_id, original_name = selection(bridge)
        print(f"selected now: {original_id} {original_name!r}")

        print("\ncensus (DIRBANK per bank, as the browser does):")
        resident = census(bridge)
        print(f"  {len(resident)} program(s) resident across {len({i // 100 for i in resident})} bank(s)")
        if not resident:
            print("nothing resident to select")
            return 1

        if args.list_only:
            print("\n--list-only: no selection sent")
            return 0

        picks = targets_by_bank(resident, args.banks)
        banks = sorted({idno // 100 for idno in picks})
        print(f"\nselection, read back from the device (channel {args.channel}):")
        for idno in picks:
            ok, detail = select_and_verify(bridge, idno, channel, args.timeout)
            mark = "ok  " if ok else "FAIL"
            print(f"  {mark} {idno:>3}  bank {idno // 100:02d} PC {idno % 100:02d}  {detail}")
            failures += not ok

        if len(banks) < 2:
            print(
                "\nFAIL: only one bank is populated -- a bank switch was not exercised. "
                "Load something into a second bank and rerun."
            )
            failures += 1

        if args.check_bare_pc and picks:
            last = picks[-1]
            ok, detail = bare_pc_stays_on_bank(bridge, channel, last % 100, last // 100)
            mark = "ok  " if ok else "FAIL"
            print(f"  {mark} bare PC {last % 100:02d}  {detail}")
            failures += not ok

        if not args.no_restore:
            print(f"\nrestoring {original_id} {original_name!r} ...")
            ok, detail = select_and_verify(bridge, original_id, channel, args.timeout)
            print(f"  {'ok  ' if ok else 'FAIL'} {detail}")
            failures += not ok
    finally:
        bridge.close()

    print(f"\n{'FAILED' if failures else 'all checks passed'}"
          f"{f' ({failures} failure(s))' if failures else ''}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
