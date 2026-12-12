# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: Copyright (C) 2026  k2kremote contributors
#
# This file is part of k2kremote.  Original work.  GPL-2.0-or-later.

"""The console-script entry points, and the message for a missing library.

The interesting case cannot be reached by importing what is already imported:
the whole point of :mod:`k2kremote.entry` is that it runs *before* any module
that imports ``vinsynlib``, so a test that has already imported
``k2kremote.app`` -- and therefore already imported the library -- is testing
nothing. The diagnosis is therefore exercised by making the import fail inside
it, which is also the only way to prove the message says what it claims.

What these guard against is not hypothetical. A user who pulls this repository
without reinstalling has no ``vinsynlib``; before the entry points checked,
that produced a bare ``ModuleNotFoundError`` traceback naming a package they
never asked for. On Windows the console script closes before the traceback can
be read, so nothing is said at all.
"""

from __future__ import annotations

import builtins
from typing import Any

import pytest

from k2kremote import entry

REQUIRED_BITS = (
    "error:",
    "vinsynlib",
    "pip install",
    "vinsynlib>=0.6.0",
)


def _hide_vinsynlib(monkeypatch: Any) -> None:
    """Make ``import vinsynlib`` raise ModuleNotFoundError, as it would."""
    real_import = builtins.__import__

    def fake_import(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "vinsynlib" or name.startswith("vinsynlib."):
            raise ModuleNotFoundError(f"No module named {name!r}", name=name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)


def test_a_missing_library_is_diagnosed(monkeypatch: Any) -> None:
    _hide_vinsynlib(monkeypatch)
    problem = entry._diagnose("k2kmon")
    assert problem is not None
    for bit in REQUIRED_BITS:
        assert bit in problem, bit


def test_the_message_goes_to_stderr_and_returns_one(monkeypatch: Any, capsys: Any) -> None:
    """Not a traceback, not exit 0, not stdout.

    A missing dependency is exit 1: the family's code for "it did not
    work". Exit 2 means the command line was wrong, which this is not.
    """
    _hide_vinsynlib(monkeypatch)
    assert entry.app() == 1
    captured = capsys.readouterr()
    assert "error:" in captured.err
    assert "vinsynlib" in captured.err
    assert captured.out == ""


@pytest.mark.parametrize("name", ["app", "monitor", "maced", "macli"])
def test_every_front_end_says_the_same_thing(name: str, monkeypatch: Any, capsys: Any) -> None:
    """All four commands are one message, not four different failures."""
    _hide_vinsynlib(monkeypatch)
    assert getattr(entry, name)() == 1
    assert "vinsynlib" in capsys.readouterr().err


def test_a_missing_module_that_is_not_ours_is_not_blamed_on_us(
    monkeypatch: Any,
) -> None:
    """A ModuleNotFoundError for something else is a bug in the library.

    Telling the user to install ``vinsynlib`` when the real problem is a
    missing dependency *inside* it would send them the wrong way, and the
    thing they would install is the thing they already have.
    """
    real_import = builtins.__import__

    def fake_import(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "vinsynlib":
            raise ModuleNotFoundError("No module named 'some_dep'", name="some_dep")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    with pytest.raises(ModuleNotFoundError, match="some_dep"):
        entry._diagnose("k2kmon")


def test_an_installed_library_is_reported_healthy() -> None:
    """The normal case, in this very environment."""
    assert entry._diagnose("k2kmon") is None


def test_an_older_library_is_named_rather_than_ignored(
    monkeypatch: Any,
) -> None:
    """The failure without this check is an AttributeError deep in a call,
    which says nothing about which of the two things needs upgrading."""
    import vinsynlib  # noqa: PLC0415

    monkeypatch.setattr(vinsynlib, "__version__", "0.0.9")
    problem = entry._diagnose("k2kmon")
    assert problem is not None
    assert "0.6.0" in problem
    assert "0.0.9" in problem


def test_a_library_without_the_version_helper_is_named_not_crashed(
    monkeypatch: Any,
) -> None:
    """An old copy has no ``is_compatible_version``; the guard must still work.

    A library from before that function existed reports a version at least as
    new as the minimum in some cases -- or the same version -- so the *call*
    is what fails. Without the getattr guard this raises AttributeError, which
    is the traceback the module exists to replace.
    """
    import vinsynlib  # noqa: PLC0415

    monkeypatch.setattr(vinsynlib, "__version__", "0.1.0")
    monkeypatch.delattr(vinsynlib, "is_compatible_version", raising=False)
    problem = entry._diagnose("k2kmon")
    assert problem is not None
    assert "0.6.0" in problem


def test_a_current_library_passes(monkeypatch: Any) -> None:
    import vinsynlib  # noqa: PLC0415

    wanted = ".".join(str(part) for part in entry.MINIMUM)
    monkeypatch.setattr(vinsynlib, "__version__", wanted)
    assert entry._diagnose("k2kmon") is None


def test_the_diagnosis_imports_nothing_from_this_project() -> None:
    """It has to be importable when nothing else is.

    ``k2kremote.entry`` is the console-script target. If it imported
    ``k2kremote.app`` or ``k2kremote.midi_bridge``, it would trigger the very
    import it exists to guard, and the friendly message would never be
    reached.
    """
    source = __import__("pathlib").Path(entry.__file__).read_text(encoding="utf-8")
    for banned in ("from k2kremote", "import k2kremote", "from k2kmaced", "import k2kmaced"):
        assert banned not in source, banned


def test_the_message_names_the_command_that_was_typed(monkeypatch: Any, capsys: Any) -> None:
    """Three of the four commands are not called `k2kremote`.

    A message telling somebody running `k2kmon` that `k2kremote` cannot
    start sends them looking for the wrong problem, and the four commands
    here share one distribution name and one launcher.
    """
    _hide_vinsynlib(monkeypatch)
    assert entry.monitor() == 1
    err = capsys.readouterr().err
    assert "error: k2kmon cannot start" in err
    # Names the distribution too, so it is clear where k2kmon comes from.
    assert "k2kremote" in err


def test_every_command_names_itself(monkeypatch: Any, capsys: Any) -> None:
    _hide_vinsynlib(monkeypatch)
    for fn, command in (
        (entry.app, "k2kremote"),
        (entry.monitor, "k2kmon"),
        (entry.maced, "k2kmaced"),
        (entry.macli, "k2kmacli"),
    ):
        assert fn() == 1
        err = capsys.readouterr().err
        assert f"error: {command} cannot start" in err, (command, err)


def test_a_library_that_cannot_report_a_version_reads_as_missing(
    monkeypatch: Any,
) -> None:
    """No ``__version__`` is the one case that must not be guessed at.

    The comparison lives here, in stdlib only, precisely so that a library
    too old to describe itself is diagnosed rather than crashed on.
    """
    import vinsynlib  # noqa: PLC0415

    monkeypatch.delattr(vinsynlib, "__version__", raising=False)
    problem = entry._diagnose("k2kmon")
    assert problem is not None
    assert "is not installed" in problem


def test_a_pre_release_at_the_floor_is_not_called_too_old() -> None:
    """A pre-release marker is not a version: ``0.4rc1`` is ``0.4``."""
    assert entry._release_parts("0.4rc1", 3) == (0, 4, 0)
    assert entry._release_parts("0.4", 3) == (0, 4, 0)
    assert entry._release_parts("0.1.x", 3) is None


# --- the app's --channel / --scan wiring -------------------------------------
# All synthetic: MidiBridge is monkeypatched, so no MIDI port is ever opened.


@pytest.mark.parametrize("channel", ["0", "17"])
def test_a_channel_outside_1_to_16_is_refused_before_any_port(
    channel: str, monkeypatch: Any
) -> None:
    """The option is 1-16; a bad value costs a message, not a port."""
    from k2kremote import app as appmod

    def no_bridge(args: Any) -> None:
        raise AssertionError("a bridge was built for an invalid channel")

    monkeypatch.setattr(appmod, "_build_bridge", no_bridge)
    with pytest.raises(SystemExit) as caught:
        appmod.main(["--channel", channel])
    assert caught.value.code
    assert "1-16" in str(caught.value.code)


def test_channel_is_1_based_on_the_cli_and_0_based_on_the_wire(
    tmp_path: Any, monkeypatch: Any
) -> None:
    """--channel 3 is wire channel 2, and only that key is remembered."""
    from k2kremote import app as appmod
    from k2kremote.midi_bridge import BridgeConfig, MidiBridge
    from vinsynlib.config import Settings

    monkeypatch.setattr(MidiBridge, "from_config", staticmethod(lambda config, *, gap: "BRIDGE"))
    path = tmp_path / "config.toml"
    BridgeConfig(rig="standard", port="Saved Port").save(str(path))

    args = appmod.build_parser().parse_args(
        ["--channel", "3", "--rig", "auto", "--config", str(path)]
    )
    config = appmod.resolve_config(args)
    assert config.channel == 2  # 1-based option -> wire value
    assert appmod._build_bridge(args) == "BRIDGE"
    # main() persists the channel; _build_bridge no longer does, so --demo
    # (which never builds a bridge) can too.
    appmod._remember_channel_if_given(args, config)

    saved = BridgeConfig.load(str(path))
    assert saved.channel == 2
    assert saved.rig == "standard", "the transient --rig auto must not be frozen"
    assert Settings("k2kremote").load_channel(str(path)) == 2


def test_demo_still_remembers_an_explicit_channel(tmp_path: Any, monkeypatch: Any) -> None:
    """A --channel typed on a demo run must survive to the next real session."""
    from k2kremote import app as appmod
    from vinsynlib.config import Settings

    built = []

    class _FakeApp:
        def __init__(self, **kwargs: Any) -> None:
            self.kwargs = kwargs
            built.append(kwargs)

        def run(self) -> None:
            pass

    monkeypatch.setattr(appmod, "K2KRemoteApp", _FakeApp)

    def _no_bridge(args: Any) -> None:
        raise AssertionError("--demo built a bridge")

    monkeypatch.setattr(appmod, "_build_bridge", _no_bridge)
    path = tmp_path / "config.toml"

    appmod.main(["--demo", "--channel", "5", "--config", str(path)])

    assert Settings("k2kremote").load_channel(str(path)) == 4
    assert built[0]["channel"] == 4, "the app must still see the 0-based channel"


def test_a_channel_survives_a_connection_that_cannot_be_opened(
    tmp_path: Any, monkeypatch: Any
) -> None:
    """The channel must be saved before the bridge, not after it.

    ``_build_bridge`` exits when there is no port or a --scan finds nothing.
    Persisting afterwards lost a channel that was typed on that run, so the
    next session silently reverted to the old one.
    """
    from k2kremote import app as appmod
    from vinsynlib.config import Settings

    path = tmp_path / "config.toml"

    def _no_connection(args: Any) -> None:
        raise SystemExit("no MIDI port found")

    monkeypatch.setattr(appmod, "_build_bridge", _no_connection)
    with pytest.raises(SystemExit):
        appmod.main(["--channel", "3", "--config", str(path)])

    assert Settings("k2kremote").load_channel(str(path)) == 2


def test_scan_refuses_demo(capsys: Any) -> None:
    """--demo opens no ports, so a probe cannot run: do not pretend it did."""
    from k2kremote import app as appmod

    with pytest.raises(SystemExit) as caught:
        appmod.main(["--scan", "--demo"])
    assert caught.value.code == 2
    assert "--demo" in capsys.readouterr().err


def test_a_remembered_channel_is_used_when_the_option_is_absent(tmp_path: Any) -> None:
    from k2kremote import app as appmod
    from vinsynlib.config import Settings

    path = tmp_path / "config.toml"
    Settings("k2kremote").save_channel(2, str(path))
    args = appmod.build_parser().parse_args(["--config", str(path)])
    assert appmod.resolve_config(args).channel == 2


def test_long_help_documents_the_program_browser_and_the_new_flags() -> None:
    """--long-help is the prose manual; a feature missing there is undiscoverable."""
    from k2kremote import app as appmod

    for token in ("Ctrl+b", "--scan", "--channel"):
        assert token in appmod.LONG_HELP, token


@pytest.mark.parametrize("extra", [["--port", "X"], ["--rig", "standard"]])
def test_scan_refuses_an_explicit_connection(extra: Any, capsys: Any) -> None:
    from k2kremote import app as appmod

    with pytest.raises(SystemExit) as caught:
        appmod.main(["--scan", *extra])
    assert caught.value.code == 2
    err = capsys.readouterr().err
    assert "--scan" in err
    assert extra[0] in err


@pytest.mark.parametrize(
    ("send", "recv"),
    [
        ("Port A", "Port A"),
        ("Out A", "In B"),
    ],
)
def test_scan_probes_and_remembers_the_discovered_connection(
    tmp_path: Any,
    monkeypatch: Any,
    capsys: Any,
    send: str,
    recv: str,
) -> None:
    from types import SimpleNamespace

    from k2kremote import app as appmod
    from k2kremote.midi_bridge import SEND_GAP, BridgeConfig, MidiBridge

    seen = {}

    def fake_autodetect(cls, *, gap, device_id, on_try=None):
        seen["gap"] = gap
        seen["device_id"] = device_id
        on_try("candidate port")
        return SimpleNamespace(send_port=send, recv_port=recv)

    monkeypatch.setattr(MidiBridge, "autodetect", classmethod(fake_autodetect))
    path = tmp_path / "config.toml"
    args = appmod.build_parser().parse_args(["--scan", "--config", str(path)])
    bridge = appmod._build_bridge(args)

    assert bridge.send_port == send
    assert seen["gap"] == SEND_GAP
    assert "trying candidate port" in capsys.readouterr().err

    saved = BridgeConfig.load(str(path))
    if send == recv:
        assert saved.rig == "standard"
        assert saved.port == send
    else:
        assert saved.rig == "split"
        assert saved.send_port == send
        assert saved.recv_iface == recv
