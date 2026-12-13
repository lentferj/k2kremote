# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: Copyright (C) 2026  k2kremote contributors
#
# This file is part of k2kremote.  Original work.  GPL-2.0-or-later.

import pytest

textual = pytest.importorskip("textual", reason="textual not installed")

from textual.app import App, ComposeResult
from textual.widgets import Static

from k2000.definitions import ObjectType
from k2000.messages import Info

from k2kremote.app import ProgramBrowserScreen, WorkerDelivery


# --- fake host / bridge -----------------------------------------------------


class FakeBridge:
    def __init__(self, banks=None, incomplete=None, exc=None):
        self.banks = banks or {}
        self.incomplete = set(incomplete or ())
        self.exc = exc or {}
        self.list_calls = []
        self.select_calls = []

    def list_bank(self, obj_type, bank, *, ram_only=True, quiet_for=2.0):
        self.list_calls.append((obj_type, bank, ram_only, quiet_for))
        if bank in self.exc:
            raise self.exc[bank]
        found = list(self.banks.get(bank, []))
        complete = bank not in self.incomplete
        return found, complete

    def select_program(self, idno, channel):
        self.select_calls.append((idno, channel))


class Harness(WorkerDelivery, App):
    def __init__(self, bridge=None, worker_present=True, channel=0):
        super().__init__()
        self._worker = object() if worker_present else None
        self.bridge = bridge if bridge is not None else FakeBridge()
        self.channel = channel
        self.resumed = 0
        self.paused_for = []
        #: Set to a reason to make the host refuse the wire, as the real app
        #: does for a user-held pause or a confirm screen.
        self.refusal = None

    def compose(self) -> ComposeResult:
        yield Static("", id="titlebar")

    def browser_wire_refusal(self):
        return self.refusal

    def set_program_channel(self, channel):
        self.channel = channel

    def master_apply(self, summary, thunk, on_result):
        self.paused_for.append(summary)
        try:
            result = thunk(self.bridge)
            error = None
        except Exception as e:  # noqa: BLE001
            result = None
            error = e
        self.call_later(on_result, result, error)

    def resume_mirror(self):
        self.resumed += 1


async def _open(app, channel=None):
    if channel is None:
        channel = app.channel
    screen = ProgramBrowserScreen(app, channel)
    app.push_screen(screen)
    return screen


async def _wait_census(pilot, screen, tries=300):
    for _ in range(tries):
        await pilot.pause(0.02)
        if screen._is_closed:
            return False
        if "listed" in screen._status_text:
            return True
    return False


def _cell(screen, row, col):
    return str(screen._table.get_cell_at((row, col)))


# --- 1. rows ----------------------------------------------------------------


@pytest.mark.asyncio
async def test_rows_display_cells():
    rom = Info(ObjectType.Program, 100, 512, False, "ROMPROG        ")
    ram = Info(ObjectType.Program, 300, 512, True, "RAMPROG        ")
    banks = {1: [rom], 3: [ram]}
    bridge = FakeBridge(banks=banks)
    app = Harness(bridge=bridge, channel=2)
    async with app.run_test() as pilot:
        screen = await _open(app)
        assert await _wait_census(pilot, screen)
        assert screen._table.row_count == 2
        # default sort bank/ID -> 100 then 300
        assert _cell(screen, 0, 0) == "1"  # Bank
        assert _cell(screen, 0, 1) == "100"  # ID
        assert _cell(screen, 0, 2) == "ROMPROG"  # Name stripped
        assert _cell(screen, 0, 3) == "0"  # PC
        assert _cell(screen, 0, 4) == "1"  # LSB
        assert _cell(screen, 0, 5) == "1"  # MSB
        assert _cell(screen, 0, 6) == "ROM"  # Loc

        assert _cell(screen, 1, 0) == "3"
        assert _cell(screen, 1, 1) == "300"
        assert _cell(screen, 1, 2) == "RAMPROG"
        assert _cell(screen, 1, 3) == "0"
        assert _cell(screen, 1, 4) == "3"
        assert _cell(screen, 1, 5) == "3"
        assert _cell(screen, 1, 6) == "RAM"


# --- 2. list_bank args ------------------------------------------------------


@pytest.mark.asyncio
async def test_list_bank_called_with_ram_only_false_banks_0_9():
    bridge = FakeBridge()
    app = Harness(bridge=bridge)
    async with app.run_test() as pilot:
        screen = await _open(app)
        assert await _wait_census(pilot, screen)
    assert len(bridge.list_calls) == 10
    for i, call in enumerate(bridge.list_calls):
        obj_type, bank, ram_only, quiet_for = call
        assert obj_type is ObjectType.Program
        assert bank == i
        assert ram_only is False
        assert quiet_for == 2.0


# --- 3. progress / notes ----------------------------------------------------


@pytest.mark.asyncio
async def test_progress_and_notes(monkeypatch):
    banks = {
        1: [Info(ObjectType.Program, 100, 512, False, "ROMPROG        ")],
        2: [Info(ObjectType.Program, 200, 512, True, "RAMPROG        ")],
    }
    bridge = FakeBridge(banks=banks, incomplete={2}, exc={5: ValueError("boom")})
    app = Harness(bridge=bridge)
    updates = []
    original = ProgramBrowserScreen._set_status

    def recording(self, text):
        updates.append(text)
        original(self, text)

    monkeypatch.setattr(ProgramBrowserScreen, "_set_status", recording)

    async with app.run_test() as pilot:
        screen = await _open(app)
        assert await _wait_census(pilot, screen)

    status = screen._status_text
    assert "bank 2 listing possibly incomplete" in status
    assert "bank 5 listing failed: ValueError: boom" in status
    # rows from the incomplete bank are kept, not discarded
    assert 200 in [p.idno for p in screen._programs_by_id.values()]
    # per-bank progress is shown while the sweep runs, not only at the end
    assert any(u.startswith("listing programs: bank") for u in updates)
    assert any("listed" in u for u in updates)


# --- 4. filter --------------------------------------------------------------


@pytest.mark.asyncio
async def test_filter_matching():
    programs = [
        Info(ObjectType.Program, 7, 100, True, "Gamma          "),
        Info(ObjectType.Program, 100, 512, False, "Alpha          "),
        Info(ObjectType.Program, 207, 256, True, "Beta           "),
    ]
    banks = {0: [programs[0]], 1: [programs[1]], 2: [programs[2]]}
    bridge = FakeBridge(banks=banks)
    app = Harness(bridge=bridge)
    async with app.run_test() as pilot:
        screen = await _open(app)
        assert await _wait_census(pilot, screen)
        assert len(screen._visible) == 3

        # full name
        screen._filter_input.value = "alpha"
        await pilot.pause()
        assert len(screen._visible) == 1
        assert screen._visible[0].idno == 100

        # ID digits
        screen._filter_input.value = "207"
        await pilot.pause()
        assert len(screen._visible) == 1
        assert screen._visible[0].idno == 207

        # PC digits (zero-padded form "07") -> programs with pc 7
        screen._filter_input.value = "07"
        await pilot.pause()
        assert len(screen._visible) == 2
        assert {p.idno for p in screen._visible} == {7, 207}

        # zero-padded ID form "007"
        screen._filter_input.value = "007"
        await pilot.pause()
        assert len(screen._visible) == 1
        assert screen._visible[0].idno == 7

        # non-matching
        screen._filter_input.value = "zzz"
        await pilot.pause()
        assert len(screen._visible) == 0

        # clearing restores
        screen._filter_input.value = ""
        await pilot.pause()
        assert len(screen._visible) == 3


# --- 5. sort ----------------------------------------------------------------


@pytest.mark.asyncio
async def test_sort_cycle():
    programs = [
        Info(ObjectType.Program, 100, 512, False, "Zeta           "),
        Info(ObjectType.Program, 200, 512, True, "Alpha          "),
        Info(ObjectType.Program, 300, 512, False, "Beta           "),
    ]
    banks = {1: [programs[0]], 2: [programs[1]], 3: [programs[2]]}
    bridge = FakeBridge(banks=banks)
    app = Harness(bridge=bridge)
    async with app.run_test() as pilot:
        screen = await _open(app)
        assert await _wait_census(pilot, screen)
        # bank/ID order
        assert [p.idno for p in screen._visible] == [100, 200, 300]

        # name
        screen.action_cycle_sort()
        await pilot.pause()
        assert [p.idno for p in screen._visible] == [200, 300, 100]

        # RAM/ROM: RAM (200) first, then ROM by id (100, 300)
        screen.action_cycle_sort()
        await pilot.pause()
        assert [p.idno for p in screen._visible] == [200, 100, 300]


# --- 6. selection -----------------------------------------------------------


@pytest.mark.asyncio
async def test_selection_enter():
    rom = Info(ObjectType.Program, 100, 512, False, "ROMPROG        ")
    banks = {1: [rom]}
    bridge = FakeBridge(banks=banks)
    app = Harness(bridge=bridge, channel=2)
    async with app.run_test() as pilot:
        screen = await _open(app)
        assert await _wait_census(pilot, screen)
        # ensure cursor on first row
        screen._table.move_cursor(row=0, animate=False)
        await pilot.pause()

        screen.action_select()
        await pilot.pause()
        await pilot.pause()

        assert bridge.select_calls == [(100, 2)]
        assert app.screen is screen  # stays open
        status = screen._status_text
        assert status == "selected 100 — bank 01, PC 00, LSB/MSB 01, channel 3"


@pytest.mark.asyncio
async def test_c_changes_the_channel_and_the_next_select_uses_it():
    """A multi-timbral audition needs another channel without a restart."""
    rom = Info(ObjectType.Program, 100, 512, False, "ROMPROG        ")
    bridge = FakeBridge(banks={1: [rom]})
    app = Harness(bridge=bridge, channel=2)
    async with app.run_test() as pilot:
        screen = await _open(app)
        assert await _wait_census(pilot, screen)
        screen._table.move_cursor(row=0, animate=False)
        await pilot.pause()

        await pilot.press("c")
        await pilot.pause()
        assert screen._channel_input.display
        assert screen._channel_input.value == "3"  # displayed 1-based

        screen._channel_input.value = "7"
        await pilot.press("enter")
        await pilot.pause()
        assert not screen._channel_input.display
        assert screen._channel == 6  # stored 0-based
        assert app.channel == 6
        assert "channel 7" in str(screen._title.content)

        screen.action_select()
        await pilot.pause()
        await pilot.pause()
        assert bridge.select_calls == [(100, 6)]


@pytest.mark.asyncio
async def test_a_bad_channel_keeps_asking_and_escape_cancels():
    rom = Info(ObjectType.Program, 100, 512, False, "ROMPROG        ")
    app = Harness(bridge=FakeBridge(banks={1: [rom]}), channel=2)
    async with app.run_test() as pilot:
        screen = await _open(app)
        assert await _wait_census(pilot, screen)

        await pilot.press("c")
        await pilot.pause()
        screen._channel_input.value = "17"
        await pilot.press("enter")
        await pilot.pause()
        assert screen._channel_input.display
        assert "1-16" in screen._status_text
        assert screen._channel == 2

        screen._channel_input.value = "9"
        await pilot.press("escape")
        await pilot.pause()
        assert not screen._channel_input.display
        assert screen._channel == 2
        assert "unchanged" in screen._status_text


@pytest.mark.asyncio
async def test_c_while_the_filter_has_focus_is_typed_into_it():
    """The plain-letter binding must not steal a character from the filter."""
    app = Harness(bridge=FakeBridge())
    async with app.run_test() as pilot:
        screen = await _open(app)
        assert await _wait_census(pilot, screen)
        await pilot.press("/")
        await pilot.pause()
        await pilot.press("c")
        await pilot.pause()
        assert screen._channel_input.display is False
        assert screen._filter_input.value == "c"


# --- 7. enter with filter focus --------------------------------------------


@pytest.mark.asyncio
async def test_enter_with_filter_focus_does_not_select():
    rom = Info(ObjectType.Program, 100, 512, False, "ROMPROG        ")
    banks = {1: [rom]}
    bridge = FakeBridge(banks=banks)
    app = Harness(bridge=bridge)
    async with app.run_test() as pilot:
        screen = await _open(app)
        assert await _wait_census(pilot, screen)
        screen._filter_input.focus()
        await pilot.pause()
        before = list(bridge.select_calls)
        screen.action_select()
        await pilot.pause()
        assert bridge.select_calls == before
        assert app.focused is screen._table


# --- 8. esc closes ----------------------------------------------------------


@pytest.mark.asyncio
async def test_esc_closes_and_discards_queued():
    class GatedHarness(Harness):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            self.pending = []

        def master_apply(self, summary, thunk, on_result):
            self.paused_for.append(summary)
            try:
                result = thunk(self.bridge)
                error = None
            except Exception as e:  # noqa: BLE001
                result = None
                error = e
            self.pending.append((result, error, on_result))

    banks = {1: [Info(ObjectType.Program, 100, 512, False, "ROMPROG        ")]}
    bridge = FakeBridge(banks=banks)
    app = GatedHarness(bridge=bridge)
    async with app.run_test() as pilot:
        screen = await _open(app)
        await pilot.pause()
        assert len(bridge.list_calls) == 1
        # close while the first (and only) result is still queued
        await pilot.press("escape")
        await pilot.pause()
        assert app.resumed == 1
        assert app.screen is not screen
        # deliver the queued result after close: must be discarded, no crash,
        # and no further list_bank calls
        for result, error, on_result in list(app.pending):
            on_result(result, error)
        await pilot.pause()
        assert len(bridge.list_calls) == 1


# --- 9. no-worker -----------------------------------------------------------


@pytest.mark.asyncio
async def test_no_worker_host():
    app = Harness(worker_present=False)
    async with app.run_test() as pilot:
        screen = await _open(app)
        await pilot.pause()
        await pilot.pause()
        assert screen._is_closed
        assert app.resumed == 0
        assert "program browser needs a connected K2000" in screen._status_text


# --- 10. stale census -------------------------------------------------------


@pytest.mark.asyncio
async def test_r_reruns_census():
    bridge = FakeBridge()
    app = Harness(bridge=bridge)
    async with app.run_test() as pilot:
        screen = await _open(app)
        assert await _wait_census(pilot, screen)
        before = len(bridge.list_calls)
        await pilot.press("r")
        assert await _wait_census(pilot, screen)
        assert len(bridge.list_calls) == before + 10


@pytest.mark.asyncio
async def test_stale_generation_guard():
    bridge = FakeBridge()
    app = Harness(bridge=bridge)
    async with app.run_test() as pilot:
        screen = await _open(app)
        assert await _wait_census(pilot, screen)
        old_gen = screen._generation - 1
        before = len(bridge.list_calls)
        # a callback queued under an old generation must not drive the wire
        screen._census_bank(0, old_gen)
        await pilot.pause()
        assert len(bridge.list_calls) == before


@pytest.mark.asyncio
async def test_final_count_states_the_filtered_subset():
    """The tally must not contradict the rows on screen while a filter is on."""
    programs = [
        Info(ObjectType.Program, 100, 512, False, "Alpha          "),
        Info(ObjectType.Program, 200, 512, True, "Beta           "),
    ]
    banks = {1: [programs[0]], 2: [programs[1]]}
    app = Harness(bridge=FakeBridge(banks=banks))
    async with app.run_test() as pilot:
        screen = await _open(app)
        assert await _wait_census(pilot, screen)
        assert "2 program(s) listed" in screen._status_text

        screen._filter_input.value = "alpha"
        await pilot.pause()
        screen.action_refresh()
        assert await _wait_census(pilot, screen)

    status = screen._status_text
    assert "2 program(s) listed (1 shown)" in status


@pytest.mark.asyncio
async def test_bracket_names_render_literally():
    """`[` and `]` are on the K2000's naming pad, so they occur in real names.

    A plain str cell is parsed as Rich markup: `Pad[/x]` raised MarkupError and
    took the browser down, and `[b]Pad` silently lost its first three chars.
    """
    names = ["Pad[/x]", "[b]Bold", "Square [A]"]
    banks = {
        i: [Info(ObjectType.Program, 100 + i, 512, False, f"{name:<16}")]
        for i, name in enumerate(names)
    }
    app = Harness(bridge=FakeBridge(banks=banks))
    async with app.run_test() as pilot:
        screen = await _open(app)
        assert await _wait_census(pilot, screen)
        assert screen._table.row_count == 3
        assert [_cell(screen, row, 2) for row in range(3)] == names


@pytest.mark.asyncio
async def test_tally_follows_the_filter_after_the_census():
    """Changing the filter must restate the row count, not leave it stale."""
    programs = [
        Info(ObjectType.Program, 100, 512, False, "Alpha          "),
        Info(ObjectType.Program, 200, 512, True, "Beta           "),
    ]
    app = Harness(bridge=FakeBridge(banks={1: [programs[0]], 2: [programs[1]]}))
    async with app.run_test() as pilot:
        screen = await _open(app)
        assert await _wait_census(pilot, screen)

        screen._filter_input.value = "alpha"
        await pilot.pause()
        assert "2 program(s) listed (1 shown)" in screen._status_text

        screen._filter_input.value = ""
        await pilot.pause()
        status = screen._status_text
        assert "2 program(s) listed" in status
        assert "(1 shown)" not in status


@pytest.mark.asyncio
async def test_tally_does_not_overwrite_a_selection_message():
    """The count may update a count, never a confirmation the user asked for."""
    rom = Info(ObjectType.Program, 100, 512, False, "Alpha          ")
    app = Harness(bridge=FakeBridge(banks={1: [rom]}), channel=0)
    async with app.run_test() as pilot:
        screen = await _open(app)
        assert await _wait_census(pilot, screen)
        screen._table.move_cursor(row=0, animate=False)
        await pilot.pause()
        screen.action_select()
        await pilot.pause()
        await pilot.pause()
        selected = screen._status_text
        assert selected.startswith("selected 100")

        screen._filter_input.value = "zzz"
        await pilot.pause()
        assert screen._status_text == selected


# --- 12. the host's pause / danger guard ------------------------------------


@pytest.mark.asyncio
async def test_census_stops_at_the_first_bank_when_the_host_refuses():
    """A pause that appears before the first DIRBANK must stop the sweep.

    ``device_op`` runs even while the mirror is paused, so the screen has to
    ask the host rather than assume the state it was pushed in still holds.
    """
    bridge = FakeBridge()
    app = Harness(bridge=bridge)
    app.refusal = "the mirror is paused"
    async with app.run_test() as pilot:
        screen = await _open(app)
        await pilot.pause()
        await pilot.pause()

    assert bridge.list_calls == []
    assert "stopped at bank 1/10" in screen._status_text
    assert "the mirror is paused" in screen._status_text


@pytest.mark.asyncio
async def test_relist_refuses_while_the_host_holds_the_wire():
    bridge = FakeBridge()
    app = Harness(bridge=bridge)
    async with app.run_test() as pilot:
        screen = await _open(app)
        assert await _wait_census(pilot, screen)
        before = len(bridge.list_calls)
        app.refusal = "a confirmation screen is up"
        screen.action_refresh()
        await pilot.pause()
        assert len(bridge.list_calls) == before
        assert "cannot re-list" in screen._status_text
        assert not screen._is_closed


@pytest.mark.asyncio
async def test_selection_refuses_while_the_host_holds_the_wire():
    rom = Info(ObjectType.Program, 100, 512, False, "Alpha          ")
    bridge = FakeBridge(banks={1: [rom]})
    app = Harness(bridge=bridge)
    async with app.run_test() as pilot:
        screen = await _open(app)
        assert await _wait_census(pilot, screen)
        screen._table.move_cursor(row=0, animate=False)
        app.refusal = "the mirror is paused"
        screen.action_select()
        await pilot.pause()
        assert bridge.select_calls == []
        assert "cannot select" in screen._status_text
        assert screen.is_mounted


@pytest.mark.asyncio
async def test_p_does_not_resume_the_mirror_under_the_browser():
    """`p` must not restart the heartbeat next to the census/PC traffic."""
    app = Harness(bridge=FakeBridge())
    async with app.run_test() as pilot:
        screen = await _open(app)
        assert await _wait_census(pilot, screen)
        await pilot.press("p")
        await pilot.pause()
        assert screen.is_mounted
        assert "stays paused" in screen._status_text
