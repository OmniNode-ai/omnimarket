# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Code on the background of the onex TUI, and ctrl+y that copies the newest answer
(OMN-26620 AC219).

Failure modes, listed before the code:

C1  code stands on a slab of its own in one of the themes, or on a block that is chosen
C2  ctrl+y copies something else: an older answer, one that is still checked, the result
    line, or the answer as it is drawn instead of as it was written
C3  there is no copy program, it fails or it never ends: the TUI stands still, or it says
    that the text is copied
C4  over ssh the text lands on the clipboard of the other computer
C5  nothing is there to copy, and the key does nothing at all
C6  letters beyond ASCII arrive as other letters
C7  nobody learns that there is such a key
"""

from __future__ import annotations

import base64
import os
import re
import sys
import time
from collections.abc import Callable
from pathlib import Path

import pytest
from textual.pilot import Pilot

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_tui import OnexTui, OutputPane
from omnimarket.nodes.node_onex_setup_effect.handlers import system_programs
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from tests.unit.nodes.node_onex_setup_effect import tui_parts
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    offline,
    screen_text,
    settle,
    until,
)
from tests.unit.nodes.node_onex_setup_effect.selection_screen_support import (
    screen_cells,
)
from tests.unit.nodes.node_onex_setup_effect.test_conversation_omn26620_a30 import (
    SLOW,
    _answered,
    _app,
    _ask,
    _Models,
    models,
)

pytestmark = pytest.mark.unit

__all__ = ["models", "monkeypatch", "offline", "pytestmark"]

monkeypatch = tui_parts.monkeypatch

ANSWER = "Use **this**, naïve “as” it is:\n\n```python\ndef add(a, b):\n    return a + b\n```"
COPIED = "Copied"

Clipboard = Callable[[], str]


@pytest.fixture
def program(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Callable[..., Clipboard]:
    """A copy program of the system, as a stand-in; what it was given is read back."""
    for name in (
        "SSH_CONNECTION",
        "SSH_CLIENT",
        "SSH_TTY",
        "WAYLAND_DISPLAY",
        "DISPLAY",
    ):
        monkeypatch.delenv(name, raising=False)

    def of(name: str, does: str = "cat", **environ: str) -> Clipboard:
        tools, held = tmp_path / "tools", tmp_path / "clipboard"
        tools.mkdir(exist_ok=True)
        (tools / name).write_text(f'#!/bin/sh\n{{ {does}; }} > "{held}"\n')
        (tools / name).chmod(0o755)
        monkeypatch.setenv("PATH", f"{tools}{os.pathsep}/usr/bin{os.pathsep}/bin")
        for key, value in environ.items():
            monkeypatch.setenv(key, value)
        return lambda: held.read_text(encoding="utf-8") if held.exists() else ""

    return of


@pytest.mark.parametrize(
    ("platform", "name"),
    [
        ("darwin", "pbcopy"),
        ("linux", "wl-copy"),
        ("linux", "xclip"),
        ("linux", "xsel"),
    ],
)
def test_ac219_the_copy_program_of_the_system_gets_the_text(
    program: Callable[..., Clipboard],
    monkeypatch: pytest.MonkeyPatch,
    platform: str,
    name: str,
) -> None:
    """C3, C6."""
    clipboard = program(name)
    monkeypatch.setattr(sys, "platform", platform)
    assert system_programs.copy_text(ANSWER)
    assert clipboard() == ANSWER


def test_ac219_after_a_program_that_has_no_screen_the_next_one_copies(
    program: Callable[..., Clipboard], monkeypatch: pytest.MonkeyPatch
) -> None:
    """C3: wl-copy is there, and the screen is not one of its kind."""
    program("wl-copy", "exit 1")
    clipboard = program("xclip")
    monkeypatch.setattr(sys, "platform", "linux")
    assert system_programs.copy_text(ANSWER)
    assert clipboard() == ANSWER


def test_ac219_pbcopy_is_told_that_the_text_is_utf8(
    program: Callable[..., Clipboard], monkeypatch: pytest.MonkeyPatch
) -> None:
    """C6: it reads the bytes as the locale says, and LC_ALL goes before LC_CTYPE."""
    clipboard = program("pbcopy", 'printf "%s" "$LC_ALL,$LC_CTYPE"', LC_ALL="C")
    monkeypatch.setattr(sys, "platform", "darwin")
    assert system_programs.copy_text(ANSWER)
    assert clipboard() == ",UTF-8"


@pytest.mark.parametrize(
    ("does", "environ"),
    [
        ("exit 1", {}),  # it fails
        ("sleep 30", {}),  # it never ends
        ("cat", {"SSH_CONNECTION": "there"}),
    ],
)
def test_ac219_a_text_that_was_not_copied_is_not_called_copied(
    program: Callable[..., Clipboard],
    monkeypatch: pytest.MonkeyPatch,
    does: str,
    environ: dict[str, str],
) -> None:
    """C3, C4."""
    clipboard = program("pbcopy", does, **environ)
    monkeypatch.setattr(sys, "platform", "darwin")
    began = time.monotonic()
    assert not system_programs.copy_text(ANSWER * 20_000)
    assert time.monotonic() - began < 10
    assert clipboard() == ""


def test_ac219_a_computer_without_a_copy_program_says_so(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """C3."""
    for name in ("SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("DISPLAY", ":0")
    for platform in ("darwin", "linux"):
        monkeypatch.setattr(sys, "platform", platform)
        assert not system_programs.copy_text(ANSWER)


async def _shown(pilot: Pilot[int], task: str, words: str) -> None:
    """The answer to ``task`` stands on the screen, as it is drawn."""
    await _ask(
        pilot,
        task,
        lambda: pilot.app._active_task is None and words in screen_text(pilot.app),
    )


def _by_the_terminal(pilot: Pilot[int], monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """What the terminal is asked to copy; many terminals do, and ssh needs it."""
    asked: list[str] = []
    driver = pilot.app._driver
    assert driver is not None
    real = driver.write

    def write(data: str) -> None:
        if data.startswith("\x1b]52;c;"):
            asked.append(base64.b64decode(data[7:].rstrip("\a\x1b\\")).decode())
        real(data)

    monkeypatch.setattr(driver, "write", write)
    return asked


async def test_ac219_ctrl_y_copies_the_newest_answer_as_it_was_written(
    models: _Models, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C2: also while the next task runs and an older block is chosen."""
    given: list[str] = []
    monkeypatch.setattr(cli_tui, "copy_text", lambda text: given.append(text) or True)
    models.answers |= {"first": "An older one.", "second": ANSWER}
    app = _app(models)
    async with app.run_test(size=(80, 24), notifications=True) as pilot:
        asked = _by_the_terminal(pilot, monkeypatch)
        await settle(pilot, 6)
        await _answered(pilot, models, "first")
        await _shown(pilot, "second", "def add")
        await pilot.press("ctrl+y")
        assert await until(pilot, lambda: COPIED in screen_text(app)), screen_text(app)
        assert given == asked == [ANSWER]
        app.query_one("#prompt").value = SLOW
        await pilot.press("enter")
        assert await until(pilot, lambda: len(models.sent) == 3)
        app.query_one("#output", OutputPane).unchecked("Not checked yet.")
        await pilot.press("ctrl+y")
        assert await until(pilot, lambda: len(given) == 2)
        assert given[1] == ANSWER
        await pilot.press("alt+up", "alt+up", "c")  # the block above the newest
        assert await until(pilot, lambda: len(given) == 3)
        assert given[2] == asked[2] != ANSWER
        models.go_on.set()
        await app.workers.wait_for_complete()


@pytest.mark.parametrize("copied", [True, False])
async def test_ac219_the_words_say_what_is_known(
    models: _Models, monkeypatch: pytest.MonkeyPatch, copied: bool
) -> None:
    """C3: whether a terminal did what it was asked is not known."""
    monkeypatch.setattr(cli_tui, "copy_text", lambda _: copied)
    app = _app(models)
    async with app.run_test(size=(80, 24), notifications=True) as pilot:
        await settle(pilot, 6)
        await _answered(pilot, models, "hello")
        await pilot.press("ctrl+y")
        assert await until(pilot, lambda: COPIED in screen_text(app)), screen_text(app)
        words = " ".join(re.split(r"[▌\s]+", screen_text(app)))
        assert ("if your terminal allows it" in words) is not copied, words


async def test_ac219_without_an_answer_the_key_says_so(
    models: _Models, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C5."""
    given: list[str] = []
    monkeypatch.setattr(cli_tui, "copy_text", given.append)
    app = _app(models)
    async with app.run_test(size=(80, 24), notifications=True) as pilot:
        await settle(pilot, 6)
        await pilot.press("ctrl+y")
        assert await until(
            pilot, lambda: "no answer to copy yet" in " ".join(screen_text(app).split())
        ), screen_text(app)
        assert given == []


async def test_ac219_the_bottom_line_and_the_help_name_the_key(models: _Models) -> None:
    """C7: and the result line, not the bottom line, holds the model and the cost."""
    app = _app(models)
    async with app.run_test(size=(100, 30)) as pilot:
        await settle(pilot, 6)
        assert "ctrl+y" not in screen_text(app)
        await _answered(pilot, models, "hello")
        bottom = screen_text(app).splitlines()[-1]
        assert "ctrl+y copy" in bottom, bottom
        assert "last run" not in bottom, bottom
        assert "house-model" not in bottom, bottom
        await pilot.press(*"/clear", "enter")
        await settle(pilot, 6)
        assert "ctrl+y" not in screen_text(app)  # nothing is left to copy
    assert "ctrl+y copy" in tui_design().words["help_keys"]
    prompt = next(group for group in tui_design().keys if group.page == "main")
    assert "ctrl+y" in [key for key, _ in prompt.rows]


def _grounds(app: OnexTui) -> tuple[set[str], set[str]]:
    """The backgrounds of the answer's text, and of the code in it with its empty rows."""
    rows = screen_cells(app)
    lines = ["".join(cell.char for cell in row) for row in rows]
    text = next(n for n, line in enumerate(lines) if "Use this" in line)
    code = next(n for n, line in enumerate(lines) if "def add" in line)
    at = lines[text].index("Use this")
    around = {cell.bg for row in rows[code - 1 : code + 3] for cell in row[at:70]}
    return {cell.bg for cell in rows[text][at:70]}, around


async def test_ac219_code_stands_on_the_background_of_the_answer(
    models: _Models,
) -> None:
    """C1: in every theme, also where the theme is changed later."""
    models.answers["code"] = ANSWER
    app = _app(models)
    async with app.run_test(size=(80, 24)) as pilot:
        await settle(pilot, 6)
        await _shown(pilot, "code", "def add")
        slabs = []
        for theme in sorted(app.available_themes):
            app.theme = theme
            await settle(pilot, 4)
            text, code = _grounds(app)
            assert len(text) == 1, (theme, text)
            if code != text:
                slabs.append((theme, text, code))
        assert not slabs, slabs


async def test_ac219_code_in_a_sentence_stands_on_the_background_of_the_answer(
    models: _Models,
) -> None:
    """C1."""
    said = "Call add_two(1, 2) to add them."
    models.answers["code"] = said.replace("add_two(1, 2)", "`add_two(1, 2)`")
    app = _app(models)
    async with app.run_test(size=(80, 24)) as pilot:
        await settle(pilot, 6)
        await _shown(pilot, "code", said)
        for theme in sorted(app.available_themes):
            app.theme = theme
            await settle(pilot, 4)
            rows = screen_cells(app)
            line = next(r for r in rows if said in "".join(cell.char for cell in r))
            at = "".join(cell.char for cell in line).index(said)
            grounds = {cell.bg for cell in line[at : at + len(said)]}
            assert len(grounds) == 1, (theme, grounds)


async def test_ac219_code_has_no_slab_on_a_chosen_answer(models: _Models) -> None:
    """C1: a chosen answer has a background of its own in some themes."""
    models.answers["code"] = ANSWER
    app = _app(models)
    async with app.run_test(size=(80, 24)) as pilot:
        await settle(pilot, 6)
        await _shown(pilot, "code", "def add")
        own = 0
        for theme in sorted(app.available_themes):
            app.theme = theme
            await settle(pilot, 4)
            before, _ = _grounds(app)
            await pilot.press("alt+up", "alt+up")
            await settle(pilot, 4)
            text, code = _grounds(app)
            print(theme, before, text, code)
            own += text != before
            assert code == text, theme
            await pilot.press("escape")
        assert own, "no theme marks a chosen answer"
