# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: Copyright (C) 2026  k2kremote contributors
#
# This file is part of k2kremote.
# Original work. No third-party source code used.
# Built on Textual (MIT, Textualize) and wraps psobot/k2000 (MIT, Peter Sobot)
# via k2kremote.midi_bridge -- both runtime dependencies, not copied.
#
# k2kremote is free software: you can redistribute it and/or modify it
# under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 2 of the License, or
# (at your option) any later version.
#
# k2kremote is distributed in the hope that it will be useful, but
# WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program. If not, see <https://www.gnu.org/licenses/>.

"""Live program browser — a read-only census of whatever the K2000 holds now.

This is deliberately *not* a library: RAM contents do not survive a power
cycle, so there is nothing worth persisting and no file to keep in sync. The
screen asks the running instrument what programs it currently has (``DIRBANK``
per bank, names/sizes/location only — no object data is read), shows the Bank
Select / Program Change values that would select each one, and can fire that
selection while staying open so another program can be auditioned at once.

Two traps shape the census:

* ``ram_only=False`` is essential. ``MidiBridge.list_bank`` defaults to
  ``ram_only=True``, which hides the fixed ROM programs 000-199 — a browser
  built on the default quietly omits half the instrument. The location column
  comes from ``Info.in_ram`` rather than from assuming ROM is 000-199, so
  additional ROM cards show up naturally.
* One chained ``master_apply`` per bank, not one thunk for all ten. A bank
  that never sends ``EndOfBank`` costs the full ``quiet_for`` wait in
  ``list_bank`` (2.0 s by default) before the listing is given up on, so ten
  banks can take tens of seconds; chaining makes per-bank progress and
  partial rows visible while the sweep runs, and keeps rows already gathered
  if a later bank fails or is left incomplete.

The device paths were verified on the K2000R on 2026-12-12
(``probes/p46_browser_select.py``, RESOLUTION_NOTES §94): 641 programs across
eight banks censused with this call, and four banks selected by
:meth:`~k2kremote.midi_bridge.MidiBridge.select_program` and read back with
SysEx 0x16. The screen itself — filtering, sorting, the pause refusals — remains
synthetic-only, as does the ``DIRBANK 127`` sweep this does not use.

Every device call goes through the host app's ``master_apply`` — the same
op-borrow ``MacroScreen`` uses — so the mirror heartbeat is paused while
SysEx replies are in flight and no traffic races the census or a selection.
Closing is the mirror image: pending results are invalidated, the app's
``resume_mirror()`` hands the wire back (and force-refreshes, so the mirror
shows the newly selected program), and the screen dismisses. The app's own
pause bookkeeping is untouched: a user's manual ``p`` pause survives closing
this screen, because ``resume_mirror()`` refuses to lift it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, ClassVar

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Container
from textual.screen import ModalScreen
from textual.widgets import DataTable, Input, Static

from k2000.definitions import ObjectType

if TYPE_CHECKING:
    from k2kremote.app import K2KRemoteApp
    from k2000.messages import Info

#: The census always covers the K2000's ten program banks (hundreds digits
#: 0-9). DIRBANK 127 is documented as an all-bank sweep, but it is not used
#: here: it is unverified on hardware, and per-bank calls are what make
#: progress and partial results visible.
_BANK_COUNT = 10

#: MIDI channels are 1-16 on screen and 0-15 on the wire.
_CHANNEL_COUNT = 16

#: Sort modes in cycle order, for ``s`` and for labelling the cycle.
_SORT_LABELS = ("bank/ID", "name", "RAM/ROM")
_SORT_BANK_ID = 0
_SORT_NAME = 1
_SORT_RAM_ROM = 2

#: Sentinel distinguishing "the host has no ``_worker`` attribute at all"
#: (a stand-in host that still offers ``master_apply``) from "the host's
#: worker is present-but-None", which is the demo/no-device case.
_MISSING = object()


def _error_text(error: Any) -> str:
    """Name an error for the status line.

    Worker results deliver the exception itself (see ``refresh.py``), so a
    failure that says only ``str(exc)`` would hide *what kind* of failure it
    was. String errors (the synchronous "no device connected" path in
    ``master_apply``) pass through unchanged.
    """
    if isinstance(error, Exception):
        return f"{type(error).__name__}: {error}"
    return str(error)


class ProgramBrowserScreen(ModalScreen):
    """Browse the K2000's resident programs and select one by PC + Bank Select.

    ``Enter`` on a highlighted row selects it and the screen **stays open**
    (audition another immediately); ``Esc`` closes and resumes the mirror.
    The constructor takes the host app (for ``master_apply`` /
    ``resume_mirror``, with the worker borrowed through them) and the
    effective 0-based wire channel; the channel is only ever displayed
    1-based, because that is what a user setting ``--channel`` typed.
    """

    # Escape and Enter carry priority=True so they are resolved at the screen
    # before the focused widget (table or filter Input) sees them. For Escape
    # that is what lets one binding mean "clear the filter" while the Input
    # has focus and "close" otherwise; for Enter it keeps the table's own
    # select_cursor binding from also firing a RowSelected on top of ours.
    # The plain-letter bindings stay non-priority, so while the filter has
    # focus ``r``/``s``/``/`` are just typed characters.
    BINDINGS: ClassVar[list[Binding | tuple[str, str] | tuple[str, str, str]]] = [
        Binding("escape", "close", "Close", priority=True),
        Binding("enter", "select", "Select program", priority=True),
        ("/", "focus_filter", "Filter"),
        ("c", "edit_channel", "Channel"),
        ("r", "refresh", "Re-list programs"),
        ("s", "cycle_sort", "Cycle sort"),
        # Shadows the app's pause binding while this screen is up: resuming the
        # mirror here would put a heartbeat back on the wire next to the
        # census/PC traffic, which is the race the borrowed pause exists to
        # prevent. Esc is the way out, and it resumes.
        ("p", "hold_pause", "Mirror stays paused"),
    ]

    DEFAULT_CSS = """
    ProgramBrowserScreen { align: center middle; }
    #programbrowserbox { width: 84; max-height: 90%; padding: 1 2;
                         border: round $accent; background: $surface; }
    #programtitle { text-style: bold; }
    #programfilter { margin: 1 0; }
    #programchannel { margin: 1 0; }
    #programtable { height: 1fr; min-height: 10; }
    #programdetail { color: $text-muted; margin-top: 1; }
    #programstatus { color: $warning; }
    """

    def __init__(self, app: K2KRemoteApp, channel: int) -> None:
        super().__init__()
        # Stored under our own name, never as ``self.app``: Textual owns that
        # property, and the host passed here is the one whose worker and
        # pause bookkeeping this screen must borrow.
        self._host_app = app
        #: 0-based wire channel for ``select_program``; displayed as +1.
        self._channel = channel
        # Widgets are built and held here, not queried in on_mount: querying
        # children before compose has settled is a race this project has
        # already lost once (see MacroScreen), and census callbacks can land
        # the moment the first op is queued.
        self._title = Static(self._title_text(), id="programtitle")
        self._filter_input = Input(
            placeholder="filter by name, ID or PC  (esc clears)",
            id="programfilter",
        )
        self._channel_input = Input(
            placeholder="MIDI channel 1-16  (enter applies · esc cancels)",
            id="programchannel",
        )
        self._channel_input.display = False
        self._table: DataTable[Any] = DataTable(id="programtable")
        self._table.cursor_type = "row"
        self._table.add_columns("Bank", "ID", "Name", "PC", "LSB", "MSB", "Loc")
        self._detail = Static("", id="programdetail")
        self._status = Static("", id="programstatus")
        #: The text currently in the status widget, tracked here rather than
        #: read back from it: ``Static.content`` is not in the oldest Textual
        #: this project allows (``textual>=0.80``), and the tally check below
        #: only needs the string.
        self._status_text = ""
        #: Census result, keyed by id so a bank re-reported mid-refresh
        #: replaces rather than duplicates its row.
        self._programs_by_id: dict[int, Info] = {}
        #: The rows currently in the table, in display order. The table is a
        #: rendering of this list, so cursor row *n* is ``_visible[n]``.
        self._visible: list[Info] = []
        self._sort_index = _SORT_BANK_ID
        #: Program id to restore the cursor to once its bank is re-listed
        #: during a refresh. It has to outlive the intermediate rebuilds:
        #: a census clears the result set up front, so capturing the
        #: highlighted row at rebuild time would lose the place to the
        #: first bank back (usually bank 0) long before the preserved
        #: program's own bank arrives. Cleared when the census finishes.
        self._refresh_anchor: int | None = None
        #: True once the chained census has reached its last bank.
        self._census_complete = False
        #: The exact status text the last tally wrote. A filter change may
        #: restate the row count only while that tally is still what is shown,
        #: so a selection confirmation or an error is never overwritten by it.
        self._last_tally: str | None = None
        #: Per-bank problem notes ("bank 3 listing possibly incomplete",
        #: "bank 4 listing failed: ..."), kept in the status until the next
        #: census replaces them. A note is shown, never swallowed.
        self._notes: list[str] = []
        #: Bumped when a census starts and again when the screen closes.
        #: Every worker callback captures the generation it was queued
        #: under and discards itself if the counter has moved on, so a
        #: result posted just before Esc (or just before ``r``) cannot
        #: repaint a closed screen or resurrect a superseded census.
        self._generation = 0
        # Named ``_is_closed``, never ``_closed``: the latter is
        # MessagePump's own flag for "my queue is shut", and setting it
        # here made _close_messages() return early on our Esc path -- the
        # pump task then never ended and screen.remove() waited forever.
        self._is_closed = False
        #: True only while ``on_mount`` itself is running. Textual sets
        #: ``Widget.is_mounted`` in a ``finally`` *after* the Mount dispatch
        #: (and therefore after ``on_mount``) returns, so a host that
        #: delivers a result synchronously -- the real app's no-worker error
        #: path does, and test doubles copying ``master_apply`` may -- would
        #: otherwise have its first bank discarded as "stale" while the
        #: screen is in fact mounting. ``_is_current`` accepts either flag.
        self._mounting = False

    def _title_text(self) -> str:
        return (
            f"Programs — channel {self._channel + 1}"
            "  (/ filter · c channel · s sort · r re-list · enter select · esc close)"
        )

    def compose(self) -> ComposeResult:
        with Container(id="programbrowserbox"):
            yield self._title
            yield self._filter_input
            yield self._channel_input
            yield self._table
            yield self._detail
            yield self._status

    def on_mount(self) -> None:
        self._mounting = True
        try:
            worker = getattr(self._host_app, "_worker", _MISSING)
            if worker is None:
                # No device (demo mode, or the app owns no worker): say so on
                # the screen and leave, rather than chaining ten
                # master_apply calls that can only fail.
                # ``_is_closed``/generation make sure nothing queued against
                # this screen can land after the dismiss.
                self._is_closed = True
                self._generation += 1
                self._set_status("program browser needs a connected K2000")
                self.dismiss()
                return
            self._table.focus()
            self._start_census()
        finally:
            self._mounting = False

    def on_unmount(self) -> None:
        # Invalidate queued results if the host app removes this screen by
        # any path other than our own Esc handling. Deliberately no
        # resume_mirror() here: action_close owns that call, and doing it in
        # both places would count twice for one close.
        self._mounting = False
        self._is_closed = True
        self._generation += 1

    # -- bindings ------------------------------------------------------------

    def action_focus_filter(self) -> None:
        """``/`` — move keyboard focus into the filter Input."""
        if not self._is_closed:
            self._filter_input.focus()

    def action_edit_channel(self) -> None:
        """``c`` — type the 1-based MIDI channel for Bank Select + PC.

        The browser can outlive many auditions, and a multi-timbral setup can
        need a different channel between them. Refusing that without a restart
        is why this exists; the value is applied by Enter and remembered by
        the host app, exactly like ``--channel``.
        """
        if self._is_closed:
            return
        self._channel_input.value = str(self._channel + 1)
        self._channel_input.display = True
        self._channel_input.focus()
        self._channel_input.cursor_position = len(self._channel_input.value)
        self._set_status(f"MIDI channel for Bank Select + PC (1-16), currently {self._channel + 1}")

    def _apply_channel(self) -> None:
        """Validate and apply the typed 1-based channel, or keep asking."""
        text = self._channel_input.value.strip()
        if not text.isdigit() or not 1 <= int(text) <= _CHANNEL_COUNT:
            self._set_status(f"channel must be 1-{_CHANNEL_COUNT}, not {text!r}")
            return
        channel = int(text) - 1
        if channel != self._channel:
            self._channel = channel
            setter = getattr(self._host_app, "set_program_channel", None)
            if callable(setter):
                setter(channel)
            else:
                # A stand-in host in a test still gets the new value, so a
                # later selection made through it cannot use the old one.
                self._host_app.channel = channel
            self._title.update(self._title_text())
            self._update_detail()
        self._channel_input.display = False
        self._table.focus()
        self._set_status(f"program change channel {channel + 1}")

    def _cancel_channel(self) -> None:
        self._channel_input.display = False
        self._table.focus()
        self._set_status(f"channel unchanged — still {self._channel + 1}")

    def action_cycle_sort(self) -> None:
        """``s`` — cycle bank/ID -> name -> RAM/ROM, keeping the cursor put."""
        if self._is_closed:
            return
        self._sort_index = (self._sort_index + 1) % len(_SORT_LABELS)
        self._rebuild_table()

    def action_refresh(self) -> None:
        """``r`` — re-run the census, preserving the highlighted program."""
        if self._is_closed:
            return
        refusal = self._wire_refusal()
        if refusal is not None:
            self._set_status(f"cannot re-list: {refusal}")
            return
        current = self._highlighted_info()
        self._start_census(current.idno if current is not None else None)

    def action_select(self) -> None:
        """``enter`` — select the highlighted program; the screen stays open.

        Enter while the filter has focus is the filter's "done" key, not a
        selection: cursor movement belongs to the table, so it simply hands
        focus back. Selection itself is fire-and-forget (the K2000 does not
        acknowledge a PC) and goes through ``master_apply`` like the census,
        so the paused mirror cannot race the Bank Select / PC messages.
        """
        if self._is_closed:
            return
        if self._channel_input.display:
            self._apply_channel()
            return
        if self._filter_input.has_focus:
            self._table.focus()
            return
        # The host's pause/danger state can change while the browser is open
        # (a `p` press, a confirm screen reached before it opened), and the
        # mirror is not polled here, so ask again rather than trusting the
        # state the screen was opened in.
        refusal = self._wire_refusal()
        if refusal is not None:
            self._set_status(f"cannot select: {refusal}")
            return
        info = self._highlighted_info()
        if info is None:
            self._set_status("no program highlighted")
            return
        idno = info.idno
        generation = self._generation

        def thunk(bridge: Any, target: int = idno, channel: int = self._channel) -> None:
            bridge.select_program(target, channel)

        def on_result(result: Any, error: Any) -> None:
            if not self._is_current(generation):
                return
            if error is not None:
                self._set_status(f"could not select {idno}: {_error_text(error)}")
                return
            bank, pc = divmod(idno, 100)
            self._set_status(
                f"selected {idno} — bank {bank:02d}, PC {pc:02d}, "
                f"LSB/MSB {bank:02d}, channel {self._channel + 1}"
            )

        self._host_app.master_apply("program browser", thunk, on_result)

    def action_hold_pause(self) -> None:
        """``p`` — refused while the browser holds the wire.

        Resuming the mirror here would restart the heartbeat next to the
        census and PC traffic -- exactly the race the borrowed pause exists to
        prevent -- and it would also mean a user's "send nothing" pause no
        longer holds. Escape closes and resumes, which is the documented way
        back.
        """
        if self._is_closed:
            return
        self._set_status("the mirror stays paused while this browser is open; esc resumes it")

    def action_close(self) -> None:
        """``esc`` — clear the filter if it has focus, else close for real.

        Closing invalidates every queued result first, resumes the mirror
        exactly once (which force-refreshes, so the mirror then shows
        whatever was selected), and only then dismisses.
        """
        if self._is_closed:
            return
        if self._channel_input.display:
            self._cancel_channel()
            return
        if self._filter_input.has_focus:
            # Assigning the value fires Input.Changed, which rebuilds; the
            # explicit rebuild keeps this correct even if that changes.
            self._filter_input.value = ""
            self._rebuild_table()
            self._table.focus()
            return
        self._is_closed = True
        self._generation += 1
        self._host_app.resume_mirror()
        self.dismiss()

    # -- filter input --------------------------------------------------------

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input is self._filter_input:
            self._rebuild_table()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        # Enter in either input returns focus to the table (see action_select,
        # which normally intercepts the key first at priority). Stop the
        # event either way so the host app's own input handling never runs.
        event.stop()
        if event.input is self._channel_input:
            self._apply_channel()
        elif event.input is self._filter_input:
            self._table.focus()

    # -- table cursor --------------------------------------------------------

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        if event.data_table is self._table:
            self._update_detail(event.cursor_row)

    # -- census --------------------------------------------------------------

    def _is_current(self, generation: int) -> bool:
        """True while a callback queued under ``generation`` is still live.

        ``is_mounted`` alone is not that test during ``on_mount`` (see
        ``_mounting``), and after an unmount it stays True, so the closed
        flag and generation counter carry the post-close case; a late
        result from a closed screen fails all three ways at once.
        """
        return (
            not self._is_closed
            and generation == self._generation
            and (self.is_mounted or self._mounting)
        )

    def _wire_refusal(self) -> str | None:
        """Ask the host whether the wire may be used now (``None`` = yes).

        The host owns the pause and danger bookkeeping; the census and a
        selection must not be queued when it says no. A stand-in host in a
        test may not expose the hook, and then there is nothing to consult.
        """
        check = getattr(self._host_app, "browser_wire_refusal", None)
        return None if check is None else check()

    def _start_census(self, preserve_idno: int | None = None) -> None:
        """Reset the result set and queue bank 0 of a fresh chained census."""
        self._generation += 1
        generation = self._generation
        self._refresh_anchor = preserve_idno
        self._programs_by_id.clear()
        self._notes.clear()
        self._census_complete = False
        self._last_tally = None
        self._rebuild_table(preserve_idno)
        self._census_bank(0, generation)

    def _census_bank(self, bank: int, generation: int) -> None:
        """Queue one bank's listing; its result queues the next bank.

        Chaining from ``on_result`` (rather than queueing all ten ops up
        front) is what bounds the sweep to one DIRBANK on the wire at a
        time and lets progress show bank by bank.
        """
        if not self._is_current(generation):
            return
        refusal = self._wire_refusal()
        if refusal is not None:
            # A pause (or confirm screen) appeared mid-sweep. Stop chaining
            # instead of sending the remaining banks: rows already gathered
            # stay on screen, and the note says why the census is short.
            self._notes.append(f"census stopped: {refusal}")
            self._set_status(
                self._with_notes(f"program listing stopped at bank {bank + 1}/{_BANK_COUNT}")
            )
            return
        progress = f"listing programs: bank {bank + 1}/{_BANK_COUNT} …"
        self._set_status(self._with_notes(progress))

        def thunk(bridge: Any, number: int = bank) -> tuple[list[Info], bool]:
            return bridge.list_bank(ObjectType.Program, number, ram_only=False)

        def on_result(result: Any, error: Any, number: int = bank) -> None:
            # Runs on the UI thread (master_apply marshals it). A result
            # from a closed screen or a superseded census is dropped here
            # and the chain stops with it.
            if not self._is_current(generation):
                return
            self._handle_bank(number, result, error)
            self._advance(number, generation)

        self._host_app.master_apply("program browser", thunk, on_result)

    def _handle_bank(self, bank: int, result: Any, error: Any) -> None:
        """Merge one bank's rows, recording (never hiding) any problem."""
        if error is not None:
            self._notes.append(f"bank {bank} listing failed: {_error_text(error)}")
            self._rebuild_table()
            return
        try:
            found, complete = result
        except (TypeError, ValueError) as exc:
            self._notes.append(f"bank {bank} listing failed: {_error_text(exc)}")
            self._rebuild_table()
            return
        for info in found or []:
            self._programs_by_id[info.idno] = info
        if not complete:
            # Rows gathered before the quiet timeout are kept: an unconfirmed
            # listing is possibly incomplete, not necessarily wrong.
            self._notes.append(f"bank {bank} listing possibly incomplete")
        self._rebuild_table()

    def _advance(self, bank: int, generation: int) -> None:
        """Continue the chain to the next bank, or finish the census."""
        if not self._is_current(generation):
            return
        next_bank = bank + 1
        if next_bank < _BANK_COUNT:
            self._census_bank(next_bank, generation)
        else:
            self._census_complete = True
            tally = self._tally_text()
            self._last_tally = tally
            self._set_status(tally)
            # The last rebuild has already restored the anchor if the
            # program is still there; either way it must not leak into the
            # next ordinary rebuild (a filter change, say) as a stale
            # instruction to jump the cursor back.
            self._refresh_anchor = None

    def _tally_text(self) -> str:
        """The census tally, stating the filtered subset when one is active.

        The table may be filtered, so the count in the status must not
        contradict the rows on screen.
        """
        count = len(self._programs_by_id)
        shown = len(self._visible_programs())
        tally = f"{count} program(s) listed"
        if shown != count:
            tally += f" ({shown} shown)"
        return self._with_notes(tally)

    def _refresh_tally(self) -> None:
        """Restate the tally after a filter edit, if that is what is on screen.

        Only when the visible status is still the tally: replacing a selection
        confirmation or an error with a row count would answer a question the
        user did not ask.
        """
        if not self._census_complete or self._last_tally is None:
            return
        if self._status_text != self._last_tally:
            return
        tally = self._tally_text()
        self._last_tally = tally
        self._set_status(tally)

    # -- rows ----------------------------------------------------------------

    def _rebuild_table(self, preserve_idno: int | None = None) -> None:
        """Re-render the table from the census, filtered and sorted.

        Cursor preservation is by program id, so filtering, sorting and a
        re-census all keep the user's place when the highlighted program is
        still visible; otherwise the cursor lands where Textual puts it
        after a clear and the detail line follows it.
        """
        visible = self._visible_programs()
        # Mid-refresh: restore the anchor as soon as its bank is back,
        # rather than tracking whatever row bank 0 happened to leave the
        # cursor on.
        if (
            preserve_idno is None
            and self._refresh_anchor is not None
            and any(info.idno == self._refresh_anchor for info in visible)
        ):
            preserve_idno = self._refresh_anchor
        if preserve_idno is None:
            current = self._highlighted_info()
            preserve_idno = current.idno if current is not None else None
        self._visible = visible
        self._table.clear()
        for info in self._visible:
            bank, pc = divmod(info.idno, 100)
            self._table.add_row(
                str(bank),
                str(info.idno),
                # A name is arbitrary printable ASCII, and `[` `]` are on the
                # K2000's own naming pad. A plain str is parsed as Rich markup,
                # so a name like `Pad[/x]` raised MarkupError and took the app
                # down; Text renders the characters literally.
                Text((info.name or "").rstrip(), no_wrap=True),
                str(pc),
                str(bank),
                str(bank),
                "RAM" if info.in_ram else "ROM",
            )
        if preserve_idno is not None:
            for row, info in enumerate(self._visible):
                if info.idno == preserve_idno:
                    self._table.move_cursor(row=row, animate=False)
                    break
        self._update_detail()
        self._refresh_tally()

    def _visible_programs(self) -> list[Info]:
        """Census rows in the current sort order, matching the filter text."""
        programs = list(self._programs_by_id.values())
        if self._sort_index == _SORT_NAME:
            programs.sort(key=lambda i: ((i.name or "").rstrip().casefold(), i.idno))
        elif self._sort_index == _SORT_RAM_ROM:
            # RAM before ROM (the "RAM/ROM" mode), then by id within each.
            programs.sort(key=lambda i: (0 if i.in_ram else 1, i.idno))
        else:
            programs.sort(key=lambda i: i.idno)
        query = self._filter_input.value.strip().casefold()
        if query:
            programs = [info for info in programs if self._matches(info, query)]
        return programs

    @staticmethod
    def _matches(info: Info, query: str) -> bool:
        """Case-insensitive match on stripped name, ID digits, PC digits.

        ID and PC are tried in both plain and zero-padded form, so ``7``,
        ``07``, ``207`` and ``007`` all find program 207 / PC 7 — names are
        not unique on this instrument, and the numbers are how its own
        browser is addressed.
        """
        if query in (info.name or "").rstrip().casefold():
            return True
        pc = info.idno % 100
        return (
            query in str(info.idno)
            or query in f"{info.idno:03d}"
            or (query in str(pc) or query in f"{pc:02d}")
        )

    def _highlighted_info(self) -> Info | None:
        row = self._table.cursor_row
        if 0 <= row < len(self._visible):
            return self._visible[row]
        return None

    # -- detail / status -----------------------------------------------------

    def _update_detail(self, row: int | None = None) -> None:
        info = self._highlighted_info() if row is None else None
        if row is not None and 0 <= row < len(self._visible):
            info = self._visible[row]
        self._detail.update(self._detail_text(info) if info is not None else "")

    def _detail_text(self, info: Info) -> str:
        bank, pc = divmod(info.idno, 100)
        location = "RAM" if info.in_ram else "ROM"
        return (
            f"Bank {bank:02d}  ID {info.idno}  PC {pc:02d}  "
            f"LSB {bank:02d}  MSB {bank:02d}  {location}  ch {self._channel + 1}"
        )

    def _set_status(self, text: str) -> None:
        # Tracked locally instead of read back from the widget: see the
        # `_status_text` note in __init__ (Textual floor).
        self._status_text = text
        self._status.update(text)

    def _with_notes(self, text: str) -> str:
        """Append accumulated per-bank notes to a progress/final status."""
        if not self._notes:
            return text
        return f"{text}; " + "; ".join(self._notes)
