# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: Copyright (C) 2026  k2kremote contributors
#
# This file is part of k2kremote.  Original work.  GPL-2.0-or-later.
#
# Synthetic only: no MIDI hardware is ever opened; the editor never opens one
# at all. The macro is the checked-in BOOT.MAC fixture.

import shutil
from pathlib import Path

import threading

import pytest

from k2kmaced.macfile import BANK_EVERYTHING, PramFile
from k2kmaced.app import (
    BANK_VALUES,
    DIR_UP,
    MacroEditor,
    browse_rows,
    build_editor,
    LetterJumpState,
    cycle,
    dir_of,
    letter_jump_index,
    main,
    missing_files,
    parent_dir,
    path_tree,
    remember_path,
    remembered_path,
)

from test_k2image import build_image  # tests/ is on sys.path under pytest

FIXTURE = Path(__file__).parent / "fixtures" / "BOOT.MAC"


@pytest.fixture
def boot(tmp_path) -> Path:
    target = tmp_path / "BOOT.MAC"
    shutil.copy(FIXTURE, target)
    return target


@pytest.fixture
def editor(boot) -> MacroEditor:
    return build_editor(str(boot))


# --- value cycling ---------------------------------------------------------


def test_cycle_wraps_in_both_directions():
    assert cycle(BANK_VALUES, 0, 1) == 100
    assert cycle(BANK_VALUES, 0, -1) == BANK_EVERYTHING  # wraps to the end
    assert cycle(BANK_VALUES, BANK_EVERYTHING, 1) == 0  # and back round


def test_cycle_recovers_from_an_unknown_value():
    assert cycle(BANK_VALUES, 250, 1) == BANK_VALUES[0]


# --- model -----------------------------------------------------------------


def test_loads_the_fixture(editor):
    assert len(editor.table) == 6
    assert not editor.dirty
    assert editor.current.filename == "NULL.KRZ"


def test_cycling_marks_dirty_and_changes_one_entry(editor):
    editor.index = 1
    editor.cycle_bank(1)
    assert editor.dirty
    assert editor.table[1].bank == 300  # 200 → 300
    assert editor.table[2].bank == 300  # untouched neighbour, unchanged
    editor.cycle_mode(1)
    assert editor.table[1].mode_label == "OvFill"  # Overwrite → OvFill
    editor.cycle_drive(-1)
    assert editor.table[1].drive_label == "Floppy"  # SCSI 0 → Floppy


def test_move_tracks_the_cursor(editor):
    editor.index = 0
    editor.move(2)
    assert editor.index == 2
    assert editor.table[2].filename == "NULL.KRZ"
    assert editor.dirty


def test_delete_clamps_the_cursor(editor):
    editor.index = 5
    editor.delete()
    assert len(editor.table) == 5
    assert editor.index == 4
    assert editor.current.filename == "TCNOAFAV.KRZ"


def test_editing_an_empty_macro_is_harmless(editor):
    for _ in range(len(editor.table)):
        editor.delete()
    assert editor.current is None
    editor.cycle_bank(1)  # no entry to edit — must not raise
    editor.move(1)
    editor.delete()
    assert editor.rows() == []


def test_rebank_all(editor):
    editor.rebank_all(700)
    assert {e.bank for e in editor.table} == {700}


def test_set_full_path_splits_directory_and_file(editor):
    editor.index = 1
    editor.set_full_path("\\ANALOG\\SYNAPSE.KRZ")
    assert editor.table[1].path == "\\ANALOG\\"
    assert editor.table[1].filename == "SYNAPSE.KRZ"
    assert editor.dirty


def test_set_full_path_accepts_host_style_input(editor):
    editor.set_full_path("ANALOG/SYNAPSE.KRZ")  # no leading \, unix separators
    assert editor.current.full_path == "\\ANALOG\\SYNAPSE.KRZ"


def test_set_full_path_to_the_root(editor):
    editor.set_full_path("\\NEW.KRZ")
    assert editor.current.path == "\\" and editor.current.filename == "NEW.KRZ"


@pytest.mark.parametrize("bad", ["", "   ", "\\ANALOG\\", "\\WAYTOOLONGNAME.KRZ"])
def test_set_full_path_rejects_what_the_k2000_could_not_load(editor, bad):
    from k2kmaced.macfile import MacError

    with pytest.raises(MacError):
        editor.set_full_path(bad)
    assert not editor.dirty


def test_repointed_entry_survives_a_round_trip(editor, tmp_path):
    editor.index = 5
    editor.set_full_path("\\ANALOG\\SYNAPSE.KRZ")
    out = tmp_path / "NEW.MAC"
    editor.save(str(out))
    entry = PramFile.parse(out.read_bytes()).macro_table()[5]
    assert entry.full_path == "\\ANALOG\\SYNAPSE.KRZ"
    assert entry.bank == 600 and entry.mode_label == "Overwrite"  # untouched


def test_add_inserts_after_the_cursor_and_inherits_its_settings(editor):
    editor.index = 1
    editor.add()
    assert editor.index == 2
    assert len(editor.table) == 7
    new = editor.current
    assert new.filename == "NEW.KRZ"
    assert new.bank == editor.table[1].bank  # inherited from the neighbour
    assert new.mode == editor.table[1].mode
    assert editor.dirty


def test_add_to_an_empty_macro(editor):
    for _ in range(len(editor.table)):
        editor.delete()
    editor.add()
    assert len(editor.table) == 1 and editor.index == 0
    assert editor.current.mode_label == "Fill"  # the default, no neighbour


def test_set_full_path_on_an_empty_macro_is_refused(editor):
    from k2kmaced.macfile import MacError

    for _ in range(len(editor.table)):
        editor.delete()
    with pytest.raises(MacError, match="no entry"):
        editor.set_full_path("\\A.KRZ")


def test_rows_render_the_manual_fields(editor):
    first = editor.rows()[0]
    assert first == ("0", "SCSI 0", "\\NULL.KRZ", "E", "Overwrite", "")


def test_save_writes_a_new_file_and_clears_dirty(editor, tmp_path):
    editor.index = 1
    editor.cycle_bank(1)
    out = tmp_path / "NEW.MAC"
    written = editor.save(str(out))
    assert written == out.stat().st_size
    assert not editor.dirty
    assert PramFile.parse(out.read_bytes()).macro_table()[1].bank == 300


def test_untouched_macro_saves_byte_identically(editor, tmp_path):
    out = tmp_path / "COPY.MAC"
    editor.save(str(out))
    assert out.read_bytes() == FIXTURE.read_bytes()


# --- image cross-check -----------------------------------------------------


@pytest.fixture
def image(tmp_path) -> Path:
    return build_image(
        tmp_path / "hd0.img",
        {
            "": {"BOOT.MAC": FIXTURE.read_bytes(), "NULL.KRZ": b"\x00" * 8},
            "--FAVS": {"KPOWFAV.KRZ": b"\x00" * 8},
        },
    )


def test_missing_files_are_flagged(boot, image):
    editor = build_editor(str(boot), str(image))
    flags = {row[2]: row[5] for row in editor.rows()}
    assert flags["\\NULL.KRZ"] == ""
    assert flags["\\--FAVS\\KPOWFAV.KRZ"] == ""
    assert flags["\\--FAVS\\LFOALFAV.KRZ"] == "MISSING"


def test_missing_files_helper(boot, image):
    table = PramFile.parse(Path(boot).read_bytes()).macro_table()
    assert "\\-RLNDCD2\\WAVSTFAV.KRZ" in missing_files(table, str(image))


def test_catalogue_lists_only_loadable_files(boot, image):
    editor = build_editor(str(boot), str(image))
    # BOOT.MAC and NULL.KRZ from the root, KPOWFAV.KRZ from the subdirectory.
    assert editor.catalogue == ["\\--FAVS\\KPOWFAV.KRZ", "\\BOOT.MAC", "\\NULL.KRZ"]


def test_catalogue_is_empty_without_an_image(editor):
    assert editor.catalogue == []


# --- command line ----------------------------------------------------------


def test_bad_source_exits_cleanly(tmp_path, capsys):
    junk = tmp_path / "junk.MAC"
    junk.write_bytes(b"not a macro")
    assert main([str(junk)]) == 1
    assert "error:" in capsys.readouterr().err


def test_output_inside_an_image_is_refused(boot, capsys):
    assert main([str(boot), "-o", "hd0.img:\\BOOT.MAC"]) == 1
    assert "plain file" in capsys.readouterr().err


# --- the terminal app ------------------------------------------------------

textual = pytest.importorskip("textual", reason="textual not installed")


@pytest.mark.asyncio
async def test_app_lists_the_entries(editor):
    from textual.widgets import DataTable

    from k2kmaced.app import K2kmacedApp

    app = K2kmacedApp(editor)
    async with app.run_test() as pilot:
        await pilot.pause()
        table = app.query_one(DataTable)
        assert table.row_count == 6
        # The status line reports what is loaded; the keys live in the legend
        # (see test_legend_shows_the_write_keys_even_in_a_narrow_window).
        assert "6 entries" in app.last_status


@pytest.mark.asyncio
async def test_app_edits_and_saves(editor, tmp_path):
    from k2kmaced.app import K2kmacedApp

    out = tmp_path / "NEW.MAC"
    app = K2kmacedApp(editor, str(out))
    async with app.run_test() as pilot:
        await pilot.press("down", "b")  # entry 1: bank 200 → 300
        await pilot.pause()
        assert app.last_status.startswith("* ")  # dirty marker
        await pilot.press("ctrl+s")
        await pilot.pause()

    assert PramFile.parse(out.read_bytes()).macro_table()[1].bank == 300
    assert not editor.dirty


@pytest.mark.asyncio
async def test_app_cycles_bank_both_ways_and_reorders(editor):
    from k2kmaced.app import K2kmacedApp

    app = K2kmacedApp(editor)
    async with app.run_test() as pilot:
        await pilot.press("down", "b", "b", "B")  # 200 → 300 → 400 → 300
        await pilot.pause()
        assert editor.table[1].bank == 300
        await pilot.press("ctrl+down")  # entry 1 moves down one
        await pilot.pause()
        assert editor.table[2].filename == "KPOWFAV.KRZ"


@pytest.mark.asyncio
async def test_app_edits_a_path_through_the_overlay(editor):
    from textual.widgets import Input

    from k2kmaced.app import K2kmacedApp

    app = K2kmacedApp(editor)
    async with app.run_test() as pilot:
        await pilot.press("p")
        await pilot.pause()
        field = app.query_one("#pathentry", Input)
        assert field.display and field.value == "\\NULL.KRZ"
        field.value = "\\ANALOG\\SYNAPSE.KRZ"
        await pilot.press("enter")
        await pilot.pause()
        assert not field.display
        assert editor.table[0].full_path == "\\ANALOG\\SYNAPSE.KRZ"


@pytest.mark.asyncio
async def test_e_is_still_accepted_as_the_old_path_key(editor):
    """`p` is the advertised key now, but `e` must not stop working."""
    from textual.widgets import Input

    from k2kmaced.app import K2kmacedApp

    app = K2kmacedApp(editor)
    async with app.run_test() as pilot:
        await pilot.press("e")
        await pilot.pause()
        assert app.query_one("#pathentry", Input).display


@pytest.mark.asyncio
async def test_app_keeps_the_overlay_open_on_a_bad_path(editor):
    from textual.widgets import Input

    from k2kmaced.app import K2kmacedApp

    app = K2kmacedApp(editor)
    async with app.run_test() as pilot:
        await pilot.press("p")
        await pilot.pause()
        field = app.query_one("#pathentry", Input)
        field.value = "\\ANALOG\\"  # no file name
        await pilot.press("enter")
        await pilot.pause()
        assert field.display  # still open, so it can be corrected
        assert "rejected:" in app.last_status
        assert editor.table[0].filename == "NULL.KRZ"


@pytest.mark.asyncio
async def test_app_escape_cancels_the_path_overlay(editor):
    from textual.widgets import Input

    from k2kmaced.app import K2kmacedApp

    app = K2kmacedApp(editor)
    async with app.run_test() as pilot:
        await pilot.press("p")
        await pilot.pause()
        app.query_one("#pathentry", Input).value = "\\NOPE.KRZ"
        await pilot.press("escape")
        await pilot.pause()
        assert not app.query_one("#pathentry", Input).display
        assert editor.table[0].filename == "NULL.KRZ"
        assert not editor.dirty


@pytest.mark.asyncio
async def test_path_overlay_is_not_hidden_under_the_legend(editor):
    """A docked overlay was laid over the legend, leaving only its top border.

    The field could be focused and typed into, but not read: the legend sat on
    top of its input row and bottom border. The overlays live in the normal
    vertical flow now, so the table yields rows and the whole three-row box is
    visible above the legend.
    """
    from textual.widgets import Input, Static

    from k2kmaced.app import K2kmacedApp

    app = K2kmacedApp(editor)
    async with app.run_test(size=(112, 22)) as pilot:
        await pilot.press("p")
        await pilot.pause()
        field = app.query_one("#pathentry", Input)
        legend = app.query_one("#legend", Static)
        assert field.display
        assert field.region.height == 3
        assert field.content_region.height == 1
        assert not field.region.overlaps(legend.region)

        await pilot.press("escape")
        await pilot.press("o")
        await pilot.pause()
        move = app.query_one("#moveentry", Input)
        assert move.display
        assert move.region.height == 3
        assert not move.region.overlaps(legend.region)


@pytest.mark.asyncio
async def test_app_adds_an_entry(editor):
    from textual.widgets import DataTable

    from k2kmaced.app import K2kmacedApp

    app = K2kmacedApp(editor)
    async with app.run_test() as pilot:
        await pilot.press("a")
        await pilot.pause()
        assert app.query_one(DataTable).row_count == 7
        assert editor.table[1].filename == "NEW.KRZ"
        assert "press p" in app.last_status


@pytest.mark.asyncio
async def test_app_file_picker_needs_an_image(editor):
    from k2kmaced.app import K2kmacedApp

    app = K2kmacedApp(editor)
    async with app.run_test() as pilot:
        await pilot.press("f")
        await pilot.pause()
        assert "--image" in app.last_status


@pytest.mark.asyncio
async def test_app_file_picker_repoints_the_entry(boot, image):
    from k2kmaced.app import K2kmacedApp

    editor = build_editor(str(boot), str(image))
    assert editor.table[0].full_path == "\\NULL.KRZ"
    app = K2kmacedApp(editor)
    async with app.run_test() as pilot:
        await pilot.press("f")
        await pilot.pause()
        # The picker opens on the entry's current file (\NULL.KRZ, last in the
        # sorted catalogue); step up one and take that instead.
        await pilot.press("up", "enter")
        await pilot.pause()
    assert editor.table[0].full_path == "\\BOOT.MAC"
    assert editor.dirty


@pytest.mark.asyncio
async def test_app_file_picker_jumps_to_a_letter(boot, image):
    """`b` reaches BOOT.MAC without walking the directory one row at a time."""
    from k2kmaced.app import K2kmacedApp

    editor = build_editor(str(boot), str(image))
    assert editor.table[0].full_path == "\\NULL.KRZ"
    app = K2kmacedApp(editor)
    async with app.run_test() as pilot:
        await pilot.press("f")
        await pilot.pause()
        await pilot.press("b")
        await pilot.press("enter")
        await pilot.pause()
    assert editor.table[0].full_path == "\\BOOT.MAC"


@pytest.mark.asyncio
async def test_app_refuses_to_save_without_an_output(editor):
    from k2kmaced.app import K2kmacedApp

    app = K2kmacedApp(editor, None)
    async with app.run_test() as pilot:
        await pilot.press("ctrl+s")
        await pilot.pause()
        assert "no output file" in app.last_status


# --- directory browser model ------------------------------------------------

CATALOGUE = [
    "\\NULL.KRZ",
    "\\--FAVS\\KPOWFAV.KRZ",
    "\\--FAVS\\LFOALFAV.KRZ",
    "\\-RLNDCD2\\WAVSTFAV.KRZ",
    "\\DEEP\\NEST\\INNER.KRZ",
]


def test_dir_of_and_parent_dir():
    assert dir_of("\\--FAVS\\KPOWFAV.KRZ") == "\\--FAVS\\"
    assert dir_of("\\NULL.KRZ") == "\\"
    assert parent_dir("\\--FAVS\\") == "\\"
    assert parent_dir("\\DEEP\\NEST\\") == "\\DEEP\\"
    assert parent_dir("\\") is None  # the root has no parent


def test_path_tree_registers_intermediate_directories():
    """A nested path must create every directory on the way down.

    \\DEEP\\NEST\\INNER.KRZ is the only file below \\DEEP\\, so if the walk only
    registered the file's own directory, \\DEEP\\ would be unreachable from the
    root and the browser could never get to it."""
    tree = path_tree(CATALOGUE)
    assert tree["\\"]["dirs"] == ["--FAVS", "-RLNDCD2", "DEEP"]
    assert tree["\\"]["files"] == ["NULL.KRZ"]
    assert tree["\\DEEP\\"]["dirs"] == ["NEST"]
    assert tree["\\DEEP\\"]["files"] == []  # nothing loadable of its own
    assert tree["\\DEEP\\NEST\\"]["files"] == ["INNER.KRZ"]


def test_browse_rows_orders_up_then_dirs_then_files():
    rows = browse_rows(path_tree(CATALOGUE), "\\--FAVS\\")
    assert rows[0] == (DIR_UP, "up", "\\")
    kinds = [kind for _, kind, _ in rows]
    assert kinds == ["up", "file", "file"]
    assert [label for label, _, _ in rows][1:] == ["KPOWFAV.KRZ", "LFOALFAV.KRZ"]
    # the target of a file row is the full path, ready for set_full_path()
    assert rows[1][2] == "\\--FAVS\\KPOWFAV.KRZ"


def test_browse_rows_at_the_root_has_no_up_entry():
    rows = browse_rows(path_tree(CATALOGUE), "\\")
    assert DIR_UP not in [label for label, _, _ in rows]
    assert [label for label, _, _ in rows] == ["--FAVS\\", "-RLNDCD2\\", "DEEP\\", "NULL.KRZ"]
    # directories are visibly directories, and descend rather than select
    assert rows[0][1] == "dir" and rows[0][2] == "\\--FAVS\\"


def test_browse_rows_of_an_unknown_directory_is_empty_not_an_error():
    # A stale entry can point at a directory that no longer exists on the image.
    assert browse_rows(path_tree(CATALOGUE), "\\GONE\\") == [(DIR_UP, "up", "\\")]


# --- move to an explicit position -------------------------------------------


def test_move_to_slides_the_others_along(editor):
    """4 -> 2 must leave 0,1,4,2,3 — an insert, not a swap.

    A swap would give 0,1,4,3,2, which changes the load order of two entries the
    user never mentioned. The macro replays top to bottom, so that is a
    different macro, not a differently-drawn one."""
    before = [e.full_path for e in editor.table]
    editor.index = 4
    assert editor.move_to(2) == 2
    after = [e.full_path for e in editor.table]
    assert after == [before[0], before[1], before[4], before[2], before[3], *before[5:]]
    assert editor.index == 2  # the cursor follows the entry it moved
    assert editor.dirty


def test_move_to_clamps_instead_of_raising(editor):
    editor.index = 0
    last = len(editor.table) - 1
    assert editor.move_to(99) == last  # 99 means "last"
    assert editor.move_to(-5) == 0  # -5 means "first"


def test_move_to_is_a_no_op_on_a_short_table(editor):
    editor.table.entries[:] = editor.table.entries[:1]
    editor.dirty = False
    assert editor.move_to(3) == 0
    assert not editor.dirty  # nothing changed, nothing to save


# --- the write gate and install-to-image safeguards -------------------------


@pytest.fixture
def img_editor(boot, image):
    """An editor opened *from inside* an image, so install has a target."""
    return build_editor(f"{image}:\\BOOT.MAC")


def test_install_target_comes_from_what_was_opened(img_editor, image):
    """The destination is never typed — it is where the macro was opened from.

    A destructive write whose target is inferred cannot be aimed at the wrong
    file by a typo, which is the failure the CLI's path argument allows."""
    assert img_editor.can_install
    assert img_editor.image_path == str(image)
    assert img_editor.member == "\\BOOT.MAC"


def test_a_plain_file_has_no_install_target(editor):
    assert not editor.can_install


def test_a_compressed_image_has_no_install_target(boot, tmp_path):
    """k2image reads .lzo via a temp copy, so a write would be discarded."""
    from k2kmaced.macfile import PramFile
    from k2kmaced.app import MacroEditor

    pram = PramFile.parse(FIXTURE.read_bytes())
    ed = MacroEditor(pram, "x", image_path="/tmp/hd0.img.lzo", member="\\BOOT.MAC")
    assert not ed.can_install


@pytest.mark.asyncio
async def test_write_gate_is_off_at_startup_and_install_refuses(img_editor, image):
    """Default-off is the point: the mistake guarded against is not a slip in a
    dialog, it is pressing a key before realising the image is the instrument's
    own disk."""
    from k2kmaced.app import K2kmacedApp

    before = image.read_bytes()
    app = K2kmacedApp(img_editor)
    async with app.run_test() as pilot:
        await pilot.pause()
        assert app.allow_write is False
        await pilot.press("i")  # try to install with the gate off
        await pilot.pause()
        assert "gate is off" in app.last_status
        from k2kmaced.app import InstallScreen

        assert not isinstance(app.screen, InstallScreen)
    assert image.read_bytes() == before


@pytest.mark.asyncio
async def test_arming_the_gate_shows_in_the_banner(img_editor):
    """A status line gets scrolled past; the gate stays on until turned off, so
    it has to be visible for as long as it is armed."""
    from textual.widgets import Static

    from k2kmaced.app import K2kmacedApp

    app = K2kmacedApp(img_editor)
    async with app.run_test() as pilot:
        await pilot.pause()
        assert "write gate off" in str(app.query_one("#where", Static).content)
        await pilot.press("w")
        await pilot.pause()
        assert app.allow_write is True
        assert "ARMED" in str(app.query_one("#where", Static).content)
        await pilot.press("w")
        await pilot.pause()
        assert app.allow_write is False


@pytest.mark.asyncio
async def test_install_needs_arm_then_fire_not_one_keypress(img_editor, image):
    """Enter alone must not write: `i` in the modal arms, Enter fires."""
    from k2kmaced.app import InstallScreen, K2kmacedApp

    before = image.read_bytes()
    app = K2kmacedApp(img_editor)
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("w")  # arm the gate
        await pilot.press("i")  # open the install modal
        await pilot.pause()
        assert isinstance(app.screen, InstallScreen)
        assert app.screen.armed is False
        await pilot.press("enter")  # fire without arming
        await pilot.pause()
        assert isinstance(app.screen, InstallScreen), "Enter alone dismissed it"
    assert image.read_bytes() == before, "nothing may be written unarmed"


@pytest.mark.asyncio
async def test_install_writes_once_armed_and_fired(img_editor, image, capsys):
    from k2kmaced.app import InstallScreen, K2kmacedApp
    from k2kmaced.k2image import DiskImage

    img_editor.index = 1
    img_editor.cycle_bank(1)  # make a change worth writing
    expected = img_editor.serialize()

    app = K2kmacedApp(img_editor)
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("w")
        await pilot.press("i")
        await pilot.pause()
        assert isinstance(app.screen, InstallScreen)
        await pilot.press("i")  # arm inside the modal
        await pilot.pause()
        assert app.screen.armed is True
        await pilot.press("enter")  # fire
        await pilot.pause()
    with DiskImage.open(image) as im:
        assert im.read_file("\\BOOT.MAC") == expected
    assert "read it back to verify" in app.last_status


@pytest.mark.asyncio
async def test_escape_in_the_install_modal_writes_nothing(img_editor, image):
    from k2kmaced.app import K2kmacedApp

    before = image.read_bytes()
    app = K2kmacedApp(img_editor)
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("w")
        await pilot.press("i")
        await pilot.pause()
        await pilot.press("i")  # armed...
        await pilot.press("escape")  # ...then changed our mind
        await pilot.pause()
        assert "cancelled" in app.last_status
    assert image.read_bytes() == before


@pytest.mark.asyncio
async def test_opening_a_new_file_disarms_the_gate(img_editor, image, boot):
    """Permission is per-file: it must not carry over to a different image."""
    from k2kmaced.app import K2kmacedApp

    app = K2kmacedApp(img_editor)
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("w")
        assert app.allow_write is True
        app._load(str(boot))  # a plain .MAC this time
        # The load runs on a worker thread now, so wait for it rather than
        # assuming one frame is enough.
        for _ in range(200):
            await pilot.pause()
            if app.editor is not None and app.editor.source == str(boot):
                break
        assert app.editor.source == str(boot)
        assert app.allow_write is False


@pytest.mark.asyncio
async def test_starting_with_nothing_open_is_survivable(capsys):
    """`k2kmaced` with no arguments must not crash on any key."""
    from k2kmaced.app import K2kmacedApp

    app = K2kmacedApp(None)
    async with app.run_test() as pilot:
        await pilot.pause()
        from k2kmaced.app import OpenScreen

        # Wait for the dialog rather than assuming one pause is enough. The open
        # screen is pushed via call_after_refresh, and how many frames that takes
        # is a scheduling detail that differs by platform and Python version —
        # Windows/3.11 needed more than Linux. Bounded, so a dialog that never
        # arrives still fails.
        for _ in range(20):
            if isinstance(app.screen, OpenScreen):
                break
            await pilot.pause()
        assert isinstance(app.screen, OpenScreen), "should offer to open a file"
        await pilot.press("escape")  # dismiss it, then poke
        await pilot.pause()
        for key in (
            "b",
            "m",
            "d",
            "a",
            "o",
            "delete",
            "ctrl+s",
            "w",
            "i",
            "p",
            "e",
            "f",
        ):
            await pilot.press(key)
            await pilot.pause()
        assert "nothing open" in app.last_status


# --- the pickers: letters jump, the last path is remembered ------------------


def test_letter_jump_is_case_insensitive_and_cycles():
    labels = ["..", "Alpha/", "delta/", "Drum/", "sierra/"]
    assert letter_jump_index(labels, None, "d") == 2
    assert letter_jump_index(labels, 2, "d", previous_character="d") == 3
    # wraps, same letter (case-insensitively)
    assert letter_jump_index(labels, 3, "D", previous_character="d") == 2
    assert letter_jump_index(labels, None, "a") == 1
    assert letter_jump_index(labels, None, "q") is None
    # The macro chooser lists full K2000 paths; their first real letter counts.
    assert letter_jump_index([r"\DIR\FILE.MAC", r"\OTHER.MAC"], None, "d") == 0
    # Not a letter: do not swallow arrows, digits or punctuation.
    assert letter_jump_index(labels, None, "1") is None
    assert letter_jump_index(labels, None, "↑") is None


def test_letter_jump_new_letter_searches_from_the_first_match():
    """Switching letters reaches the first match, not the next one after it.

    Sierra/ (index 2) is highlighted; a first "d" must find Delta/ (index 1)
    at the top of the matches. Searching after the highlight instead -- the
    old behaviour -- lands on the later drums.img.
    """
    labels = ["..", "Delta/", "Sierra/", "drums.img"]
    assert letter_jump_index(labels, 2, "d") == 1
    assert letter_jump_index(labels, 2, "d", previous_character="s") == 1
    # The stateful form a picker actually uses: "s" jumped, then "d" switches.
    tracker = LetterJumpState()
    assert tracker.index(labels, 0, "s") == 2
    assert tracker.index(labels, 2, "d") == 1


def test_letter_jump_repeated_same_letter_cycles_through_matches():
    """Repeating a letter continues after the highlight instead of sticking."""
    labels = ["..", "Delta/", "Sierra/", "drums.img"]
    tracker = LetterJumpState()
    current = tracker.index(labels, 2, "d")  # new letter: first match
    assert current == 1  # Delta/
    current = tracker.index(labels, current, "d")  # repeat: next match
    assert current == 3  # drums.img, not stuck on Delta/
    current = tracker.index(labels, current, "D")  # repeat wraps, any case
    assert current == 1  # back to Delta/


def test_letter_jump_repeat_after_arrowing_continues_after_the_cursor():
    """A repeated letter after arrowing finds the next match after the cursor.

    This is deliberate type-ahead behaviour: only a successful jump updates
    the remembered letter, so arrowing between presses does not reset the
    repeat. The second "d" therefore continues after the new cursor
    position rather than searching again from the first match.
    """
    labels = ["..", "Delta/", "Sierra/", "drums.img", "dune.mac"]
    tracker = LetterJumpState()
    assert tracker.index(labels, 0, "d") == 1  # Delta/
    # Arrowing onto drums.img, then pressing "d" again finds the next d.
    assert tracker.index(labels, 3, "d") == 4  # dune.mac, not Delta/
    # Arrowing onto Sierra/, then pressing "d" finds the next d after it.
    assert tracker.index(labels, 2, "d") == 3  # drums.img


@pytest.mark.asyncio
async def test_open_screen_jumps_to_the_first_matching_letter(editor, tmp_path):
    from k2kmaced.app import K2kmacedApp, OpenScreen

    for name in ("Alpha", "delta", "Sierra"):
        (tmp_path / name).mkdir()
    app = K2kmacedApp(editor)
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        app.push_screen(OpenScreen(str(tmp_path)))
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, OpenScreen)

        def highlighted() -> str:
            assert screen._list.highlighted is not None
            return screen.rows[screen._list.highlighted][0]

        await pilot.press("d")
        await pilot.pause()
        assert highlighted().startswith("delta")
        await pilot.press("d")
        await pilot.pause()
        assert highlighted().startswith("delta")  # only one d; wraps to itself
        await pilot.press("S")
        await pilot.pause()
        assert highlighted().startswith("Sierra")
        await pilot.press("a")
        await pilot.pause()
        assert highlighted().startswith("Alpha")


def test_the_last_path_round_trips_through_the_state_file(tmp_path):
    target = tmp_path / "BOOT.MAC"
    target.write_bytes(b"x")
    remember_path(str(target))
    assert remembered_path() == str(target)


@pytest.mark.asyncio
async def test_startup_browser_reopens_at_the_last_path(boot):
    """Restarting lands on the macro opened last time, not in the cwd."""
    from k2kmaced.app import K2kmacedApp, OpenScreen

    remember_path(str(boot))
    app = K2kmacedApp(None)
    async with app.run_test(size=(100, 30)) as pilot:
        screen = None
        for _ in range(20):
            await pilot.pause()
            if isinstance(app.screen, OpenScreen):
                screen = app.screen
                break
        assert screen is not None, "should offer to open a file"
        assert screen.here == boot.parent.resolve()
        assert screen.select == str(boot)
        assert screen._list.highlighted is not None
        label = screen.rows[screen._list.highlighted][0]
        assert label.startswith(boot.name)


@pytest.mark.asyncio
async def test_open_screen_stale_nested_path_uses_nearest_existing_ancestor(editor, tmp_path):
    """A remembered path several levels deep in a vanished tree must not
    jump straight to the cwd: the nearest ancestor that still exists is
    where the user left off, and is a far shorter walk from there."""
    from k2kmaced.app import K2kmacedApp, OpenScreen

    existing_ancestor = tmp_path / "existing"
    existing_ancestor.mkdir()
    stale = existing_ancestor / "gone" / "deep" / "BOOT.MAC"
    app = K2kmacedApp(editor)
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        app.push_screen(OpenScreen(str(stale)))
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, OpenScreen)
        assert screen.here == existing_ancestor.resolve()


@pytest.mark.asyncio
async def test_open_screen_stale_path_with_only_root_existing_uses_root(editor, tmp_path):
    """When the filesystem root is the only existing ancestor, use the root."""
    from k2kmaced.app import K2kmacedApp, OpenScreen

    root = Path(tmp_path.anchor)
    stale = root / "k2kmaced-nonexistent-tree" / "deep" / "BOOT.MAC"
    app = K2kmacedApp(editor)
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        app.push_screen(OpenScreen(str(stale)))
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, OpenScreen)
        assert screen.here == root.resolve()


def test_open_screen_no_existing_ancestor_falls_back_to_cwd(monkeypatch):
    """With no existing ancestor at all, fall back to the working directory.

    This simulates a removed drive (e.g. ``E:\\``) whose root itself does
    not exist, so no ancestor can be found by walking up.
    """
    from k2kmaced.app import OpenScreen

    stale = Path("/k2kmaced-nonexistent-tree/deep/BOOT.MAC")
    monkeypatch.setattr(Path, "is_dir", lambda self: False)
    monkeypatch.setattr(Path, "is_file", lambda self: False)
    screen = OpenScreen(str(stale))
    monkeypatch.undo()
    assert screen.here == Path.cwd().resolve()


@pytest.mark.asyncio
async def test_open_screen_highlights_remembered_file_through_a_symlink(editor, tmp_path):
    """A remembered path via a symlinked directory must still highlight its file.

    The browser directory is resolved, so its candidates are built under the
    real directory; a remembered path spelled through the link must be
    normalised the same way, or no row matches and ``..`` stays highlighted.
    """
    from k2kmaced.app import K2kmacedApp, OpenScreen

    real = tmp_path / "real"
    real.mkdir()
    (real / "BOOT.MAC").write_bytes(b"x")
    linked = tmp_path / "linked"
    try:
        linked.symlink_to(real, target_is_directory=True)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"cannot create a symlink here: {exc}")

    app = K2kmacedApp(editor)
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        app.push_screen(OpenScreen(str(linked / "BOOT.MAC")))
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, OpenScreen)
        assert screen._list.highlighted is not None
        label = screen.rows[screen._list.highlighted][0]
        assert label.startswith("BOOT.MAC")


@pytest.mark.asyncio
async def test_open_screen_only_realpaths_rows_in_start_directory(editor, tmp_path, monkeypatch):
    """Outside the start directory no row can be the remembered file, so
    showing another directory must not realpath every file row; returning
    to the start directory must still highlight the remembered file."""
    import os

    from k2kmaced.app import K2kmacedApp, OpenScreen

    start = tmp_path / "start"
    start.mkdir()
    (start / "BOOT.MAC").write_bytes(b"x")
    other = tmp_path / "other"
    other.mkdir()
    for name in ("ALPHA.MAC", "BRAVO.MAC", "CHARLIE.MAC"):
        (other / name).write_bytes(b"x")
    # Resolve before patching: Path.resolve() itself uses realpath.
    start_resolved = start.resolve()
    other_resolved = other.resolve()

    app = K2kmacedApp(editor)
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        app.push_screen(OpenScreen(str(start / "BOOT.MAC")))
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, OpenScreen)

        original_realpath = os.path.realpath
        calls: list = []

        def counting_wrapper(path, *args, **kwargs):
            calls.append(path)
            return original_realpath(path, *args, **kwargs)

        monkeypatch.setattr("k2kmaced.app.os.path.realpath", counting_wrapper)
        try:
            screen.here = other_resolved
            screen._show()
            assert calls == []
        finally:
            monkeypatch.undo()

        screen.here = start_resolved
        screen._show()
        assert screen._list.highlighted is not None
        label = screen.rows[screen._list.highlighted][0]
        assert label.startswith("BOOT.MAC")


@pytest.mark.asyncio
async def test_loading_a_macro_remembers_its_host_path(boot):
    from k2kmaced.app import K2kmacedApp

    app = K2kmacedApp(build_editor(str(FIXTURE)))
    async with app.run_test() as pilot:
        await pilot.pause()
        app._load(str(boot))
        for _ in range(200):
            await pilot.pause()
            if remembered_path() == str(boot):
                break
        assert remembered_path() == str(boot)


# --- the key legend must not lose keys ---------------------------------------


def test_wrap_blocks_never_splits_a_block():
    from k2kmaced.app import LEGEND_BLOCKS, wrap_blocks

    folded = wrap_blocks(LEGEND_BLOCKS, 40)
    for line in folded.split("\n"):
        for block in line.split(" · "):
            assert block in LEGEND_BLOCKS
    # and nothing is dropped, at any width
    for width in (20, 40, 80, 92, 200):
        flat = wrap_blocks(LEGEND_BLOCKS, width).replace("\n", " · ")
        assert set(flat.split(" · ")) == set(LEGEND_BLOCKS)


@pytest.mark.asyncio
async def test_legend_shows_the_write_keys_even_in_a_narrow_window(editor):
    """The reason the Footer was replaced: it showed as many bindings as fit and
    dropped the rest, which put `w` and `i` — the two that can change a disk
    image — off the end of the line where nobody would see them."""
    from textual.widgets import Static

    from k2kmaced.app import K2kmacedApp

    app = K2kmacedApp(editor)
    async with app.run_test(size=(70, 24)) as pilot:
        await pilot.pause()
        legend = str(app.query_one("#legend", Static).content)
        assert "w write gate" in legend
        assert "i install to image" in legend
        assert "ctrl+o open" in legend
        assert "p path" in legend


@pytest.mark.asyncio
async def test_opening_an_image_does_not_block_the_event_loop(img_editor, image):
    """A slow image open must leave the UI answering keys.

    `.lzo` backups here are gigabytes; decompressing one inline froze the
    terminal for as long as it took -- no status line, no cursor, no way to
    tell a long open from a hang. The work belongs on a worker, with the
    status line saying so.
    """
    import time

    from k2kmaced import app as appmod
    from k2kmaced.app import K2kmacedApp

    started = threading.Event()
    release = threading.Event()
    real_open = appmod.DiskImage.open

    def slow_open(path):
        started.set()
        release.wait(5)
        return real_open(path)

    app = K2kmacedApp(img_editor)
    async with app.run_test() as pilot:
        await pilot.pause()
        appmod.DiskImage.open = slow_open
        try:
            app._open_path(str(image))
            deadline = time.monotonic() + 5
            while not started.is_set() and time.monotonic() < deadline:
                await pilot.pause()
            assert started.is_set(), "the open never ran"
            # the loop is still alive while the read is in flight
            # startswith, not `in`: pytest's own tmp_path is named after this
            # test, so "opening" appears inside any status that quotes the path
            # -- the first attempt at this assertion passed against the unfixed
            # code for exactly that reason.
            assert app.last_status.startswith("opening "), app.last_status
            await pilot.pause()
            assert app.is_running
        finally:
            release.set()
            appmod.DiskImage.open = real_open
        for _ in range(200):
            await pilot.pause()
            if not app.last_status.startswith("opening "):
                break


def test_repoint_to_absent_file_becomes_missing_and_back_clears(boot, image):
    """MISSING is computed from the image's file set, not frozen at open time."""
    editor = build_editor(str(boot), str(image))
    # \\NULL.KRZ is present on the fixture image.
    assert editor.rows()[0][5] == ""

    editor.index = 0
    editor.set_full_path("\\NOTHERE.KRZ")
    flags = {row[2]: row[5] for row in editor.rows()}
    assert flags["\\NOTHERE.KRZ"] == "MISSING"

    editor.set_full_path("\\NULL.KRZ")
    flags = {row[2]: row[5] for row in editor.rows()}
    assert flags["\\NULL.KRZ"] == ""


def test_added_entry_for_absent_path_is_flagged(boot, image):
    editor = build_editor(str(boot), str(image))
    editor.add()
    editor.set_full_path("\\GHOST.KRZ")
    row = editor.rows()[editor.index]
    assert row[2] == "\\GHOST.KRZ"
    assert row[5] == "MISSING"


def test_editor_without_present_keeps_legacy_missing_behaviour(boot):
    """Editors built without an image keep the static `missing` fallback."""
    pram = PramFile.parse(boot.read_bytes())
    editor = MacroEditor(pram, str(boot), missing={"\\NULL.KRZ"})
    assert editor.rows()[0][5] == "MISSING"
    # Repointing away from the stale missing name clears it under the legacy
    # (static) model — this preserves the old constructor's behaviour.
    editor.index = 0
    editor.set_full_path("\\OTHER.KRZ")
    assert editor.rows()[0][5] == ""
