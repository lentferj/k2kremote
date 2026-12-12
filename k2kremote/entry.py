# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: Copyright (C) 2026  k2kremote contributors
#
# This file is part of k2kremote.
#
# k2kremote is free software: you can redistribute it and/or modify it under the
# terms of the GNU General Public License as published by the Free Software
# Foundation, either version 2 of the License, or (at your option) any later
# version.
#
# k2kremote is distributed in the hope that it will be useful, but WITHOUT ANY
# WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS
# FOR A PARTICULAR PURPOSE. See the GNU General Public License for more
# details.

"""Console-script entry points, which check the shared library is installed.

``k2kremote`` and its front ends share one library, ``vinsynlib``. It is an
ordinary installation dependency, and the ordinary way for a dependency to be
missing is that somebody pulled the source without reinstalling.

Without this module the failure is a bare ``ModuleNotFoundError`` raised from
inside a module-level ``import`` -- a traceback naming a package the user never
asked for, with no hint that it is a normal dependency and no hint of what to
do about it. Worse on Windows, where a console script exits before the
traceback can be read: the terminal closes and nothing is said at all.

This is the one place that can say something useful, because it runs before any
module that imports the library. It is deliberately tiny, and it must keep
importing nothing but the standard library -- including it must not import
anything else from this project.
"""

from __future__ import annotations

import sys
from importlib import import_module

#: The minimum that has the API this project is written against.
#:
#: ``0.6.0`` is the version this project is written against. It includes
#: the 0.4.4 change that caps the shared legend at ``KeyHints.MAX_LINES``
#: and points at the rest with ``KeyHints.MORE``. This project raises that
#: cap and appends that pointer, both read at import, so a library older
#: than this fails with an AttributeError instead of showing a legend --
#: which is exactly what this gate exists to turn into a sentence.
MINIMUM = (0, 6, 0)

#: Where to get it; on PyPI since 0.2.0. Kept in one place because it
#: appears in the message twice and must not drift.
SOURCE = "vinsynlib>=0.6.0"

#: The distribution these four commands all come from.
PACKAGE = "k2kremote"


def _release_parts(version: str, width: int) -> tuple[int, ...] | None:
    """The leading numeric components of ``version``, or ``None``.

    A component must begin with a digit; anything after the digits is a
    pre-release or build marker and is ignored, so ``"0.2rc1"`` compares as
    ``0.2``. A component that does not begin with a digit at all
    (``"0.1.x"``) makes the whole string unusable rather than being guessed
    at. Standard library only, on purpose -- see the module docstring.
    """
    parts: list[int] = []
    for piece in version.split(".")[:width]:
        digits = ""
        for char in piece:
            if not char.isdigit():
                break
            digits += char
        if not digits:
            return None
        parts.append(int(digits))
    if not parts:
        return None
    return tuple(parts + [0] * (width - len(parts)))


def _diagnose(command: str) -> str | None:
    """``None`` if the shared library is usable, else what to tell the user.

    ``command`` is the name the user typed -- ``k2kmon``, not ``k2kremote``.
    The two differ for three of these four commands, and a message that tells
    somebody running ``k2kmon`` that ``k2kremote`` cannot start sends them
    looking for the wrong problem.

    ``ModuleNotFoundError.name`` is checked before blaming ourselves: a
    ``ModuleNotFoundError`` for something else is a bug in ``vinsynlib`` and a
    how-to-install message would be a lie about it.
    """
    try:
        import vinsynlib
    except ModuleNotFoundError as exc:
        if exc.name and not exc.name.startswith("vinsynlib"):
            raise
        return _missing(command)
    version = getattr(vinsynlib, "__version__", None)
    if not isinstance(version, str):
        return _missing(command)
    parts = _release_parts(version, len(MINIMUM))
    if parts is None or parts < MINIMUM:
        return _too_old(command, version)
    return None


def _how_to_install() -> str:
    return (
        "Install it:\n"
        "\n"
        f'    pip install "{SOURCE}"\n'
        "\n"
        "Installing this project itself brings it in too, which is the usual\n"
        "way in from a clone:\n"
        "\n"
        "    pip install -e .        # or: uv sync\n"
    )


def _missing(command: str) -> str:
    return (
        f"error: {command} cannot start: the shared library "
        '"vinsynlib" is not installed.\n'
        "\n"
        f"{command} comes from {PACKAGE}, the ancestor of a family of\n"
        "terminal instrument tools that share this library for the settings\n"
        "cache, the keymap, the command line, the MIDI port listing and the\n"
        "clean-exit handler, so it cannot run without it.\n"
        "\n" + _how_to_install()
    )


def _too_old(command: str, found: str) -> str:
    wanted = ".".join(str(part) for part in MINIMUM)
    return (
        f"error: {command} needs vinsynlib {wanted} or newer, and {found} is "
        "installed.\n"
        "\n"
        "Something installed an older copy, most likely as a dependency of\n"
        "an older release of one of the sibling tools. Upgrade it:\n"
        "\n"
        f'    pip install --upgrade "{SOURCE}"\n'
    )


def _run(command: str, target: str) -> int:
    """Check the library, then hand over to the real entry point."""
    problem = _diagnose(command)
    if problem is not None:
        # stderr, and exit code 1: the family's error convention. A missing
        # dependency is not a wrong command line, which would be 2.
        sys.stderr.write(problem)
        return 1

    module, _, attribute = target.partition(":")
    entry = getattr(import_module(module), attribute)
    # `main` returning None is tolerated rather than a failure: the family
    # convention is an int, but a front end that has not been converted yet
    # must still launch.
    return int(entry() or 0)


def app() -> int:
    """The ``k2kremote`` command (the LCD mirror)."""
    return _run("k2kremote", "k2kremote.app:main")


def monitor() -> int:
    """The ``k2kmon`` command (the SysEx inspector)."""
    return _run("k2kmon", "k2kremote.monitor:main")


def maced() -> int:
    """The ``k2kmaced`` command (the macro editor TUI)."""
    return _run("k2kmaced", "k2kmaced.app:main")


def macli() -> int:
    """The ``k2kmacli`` command (the macro editor pipe front end)."""
    return _run("k2kmacli", "k2kmaced.cli:main")
