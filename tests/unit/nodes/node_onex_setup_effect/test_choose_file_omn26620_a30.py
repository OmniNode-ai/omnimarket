# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Choosing a file for a task with ``@`` in the onex TUI (OMN-26620 AC202).

Failure modes, listed before the code:

C1  the menu does not open for an ``@`` in the middle of a task, or opens for the one in
    an address
C2  a chosen file takes the place of the whole task, or of the wrong word
C3  enter sends the unfinished task while the menu is open, or a task whose file name is
    complete can never be sent
C4  the file is named in the task and its text never reaches the model
C5  a file that cannot go along is left out, and the task runs without it and costs money
C6  a name typed by hand is not taken for the file
C7  reading a large project stops the keys
C8  the menu of files opens over the menu of commands
C9  in a folder that offers no files the ``@`` does nothing, and nobody knows why
C10 a file added a moment ago is not offered
C11 a click on a row does nothing, or takes the keyboard away from the task
C12 in a narrow window the beginning of a long path hides the file's own name
C13 the cursor leaves the name and the menu stays: enter puts the file somewhere else;
    or the cursor leaves it while the project is read, and the menu opens after that
"""

from __future__ import annotations

import threading
from pathlib import Path

import pytest
from textual.pilot import Pilot
from textual.widgets import Input, OptionList

from omnimarket.handlers.task_context import ChosenFile, TaskContext
from omnimarket.nodes.node_onex_setup_effect import cli_tui
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    offline,
    screen_text,
    settle,
    until,
)
from tests.unit.nodes.node_onex_setup_effect.test_conversation_omn26620_a30 import (
    _app,
    _Models,
    models,
)

pytestmark = pytest.mark.unit

__all__ = ["models", "offline", "pytestmark"]

FILES = {
    "README.md": "read me",
    "src/app.py": "def add(a, b): return a + b",
    "src/apple pie.txt": "two apples",
    "tests/test_app.py": "assert add(1, 2) == 3",
}
SECRET = "a made-up word: quokkaberry"


@pytest.fixture
def project(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    home = tmp_path / "home"
    root = home / "project"
    for name, text in FILES.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    (root / ".env").write_text(SECRET)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.chdir(root)
    return root


@pytest.fixture
def read_it(project: Path, monkeypatch: pytest.MonkeyPatch) -> threading.Event:
    """The project is large: its files are known only once this is set."""
    go_on = threading.Event()
    real = cli_tui.names_here

    def slow(most: int) -> tuple[str, ...]:
        go_on.wait(30)
        return real(most)

    monkeypatch.setattr(cli_tui, "names_here", slow)
    return go_on


def _prompt(pilot: Pilot[int]) -> Input:
    prompt = pilot.app.screen.query_one("#prompt", Input)
    prompt.focus()
    return prompt


def _rows(pilot: Pilot[int]) -> list[str]:
    menu = pilot.app.screen.query_one("#palette", OptionList)
    if not menu.display:
        return []
    return [str(menu.get_option_at_index(at).id) for at in range(menu.option_count)]


async def _type(pilot: Pilot[int], text: str) -> list[str]:
    """Type ``text`` where the cursor is; the rows of the menu after it."""
    _prompt(pilot).insert_text_at_cursor(text)
    await settle(pilot, 6)
    return _rows(pilot)


async def test_ac202_a_chosen_file_goes_into_the_task_and_with_it(
    models: _Models, project: Path
) -> None:
    """C1, C2, C3, C4: the ``@`` is in the middle, and enter first chooses."""
    app = _app(models)
    async with app.run_test(size=(100, 30)) as pilot:
        await settle(pilot, 6)
        await _type(pilot, "explain  for me")
        prompt = _prompt(pilot)
        prompt.cursor_position = len("explain ")
        assert await _type(pilot, "@") == sorted(FILES)
        assert await _type(pilot, "APP") == [
            "src/app.py",
            "src/apple pie.txt",
            "tests/test_app.py",
        ]
        await pilot.press("down", "down", "tab")
        assert prompt.value == "explain @tests/test_app.py for me"
        assert prompt.cursor_position == len("explain @tests/test_app.py ")
        await settle(pilot, 4)
        assert _rows(pilot) == []
        assert await _type(pilot, "and @pie") == ["src/apple pie.txt"]
        await pilot.press("enter")
        await settle(pilot, 4)
        assert models.sent == []
        task = "explain @tests/test_app.py and @src/apple pie.txt for me"
        assert prompt.value == task
        await pilot.press("enter")
        assert await until(pilot, lambda: bool(models.sent))
    names = ("src/apple pie.txt", "tests/test_app.py")
    sent = models.sent[0]
    assert sent[:2] == ("here", task)
    assert isinstance(sent[2], TaskContext)
    assert sorted(sent[2].files, key=lambda one: one.path) == [
        ChosenFile(name, FILES[name]) for name in names
    ]


@pytest.mark.parametrize("cloud", [False, True], ids=["here", "cloud"])
async def test_ac202_a_name_typed_by_hand_is_sent_at_once(
    models: _Models, project: Path, cloud: bool
) -> None:
    """C3, C6: nothing is left to choose, so enter sends."""
    task = "explain @src/app.py"
    app = _app(models)
    async with app.run_test(size=(100, 30)) as pilot:
        await settle(pilot, 6)
        app._cloud = cloud
        assert await _type(pilot, task) == []
        await pilot.press("enter")
        assert await until(pilot, lambda: bool(models.sent))
        await settle(pilot, 4)
        assert "With src/app.py" in screen_text(app)
    file = ChosenFile("src/app.py", FILES["src/app.py"])
    where = "cloud" if cloud else "here"
    assert models.sent == [(where, task, TaskContext(files=(file,)))]


@pytest.mark.parametrize(
    ("name", "why"),
    [
        (".env", "secret file"),
        ("../../letters.txt", "outside this folder"),
        ("long.txt", "too large"),
        ("photo.png", "not a text file"),
    ],
)
async def test_ac202_a_task_with_a_file_that_cannot_go_is_not_sent(
    models: _Models, project: Path, name: str, why: str
) -> None:
    """C5: the reason is said, and the task is given back to change it."""
    (project / "../../letters.txt").write_text(SECRET)
    (project / "photo.png").write_bytes(b"\x89PNG\x00")
    (project / "long.txt").write_text("x" * 300_000)
    task = f"explain @{name} please"
    app = _app(models)
    async with app.run_test(size=(100, 30)) as pilot:
        await settle(pilot, 6)
        await _type(pilot, task)
        await pilot.press("enter")
        await settle(pilot, 6)
        shown = " ".join(screen_text(app).split())
        assert f"{name} is" in shown
        assert why in shown
        assert SECRET not in shown
        assert _prompt(pilot).value == task
    assert models.sent == []


async def test_ac202_files_that_are_too_large_together_are_said(
    models: _Models, project: Path
) -> None:
    """C5: each is small enough alone."""
    for name in ("one.txt", "two.txt"):
        (project / name).write_text("x" * 120_000)
    app = _app(models)
    async with app.run_test(size=(100, 30)) as pilot:
        await settle(pilot, 6)
        await _type(pilot, "compare @one.txt and @two.txt")
        await pilot.press("enter")
        await settle(pilot, 6)
        assert "two.txt is too large" in " ".join(screen_text(app).split())
    assert models.sent == []


@pytest.mark.parametrize("text", ["write to sam@app", "/doctor @app", "@nothing-here"])
async def test_ac202_no_menu_where_no_file_is_meant(
    models: _Models, project: Path, text: str
) -> None:
    """C1, C8."""
    app = _app(models)
    async with app.run_test(size=(100, 30)) as pilot:
        await settle(pilot, 6)
        assert await _type(pilot, text) == []


async def test_ac202_the_keys_work_while_a_large_project_is_read(
    models: _Models, project: Path, read_it: threading.Event
) -> None:
    """C7, C10."""
    app = _app(models)
    async with app.run_test(size=(100, 30)) as pilot:
        await settle(pilot, 6)
        assert await _type(pilot, "explain @a") == []
        assert await _type(pilot, "pp") == []
        assert _prompt(pilot).value == "explain @app"
        read_it.set()
        assert await until(pilot, lambda: _rows(pilot)[:1] == ["src/app.py"])
        await _type(pilot, " and ")
        assert _rows(pilot) == []
        (project / "applause.txt").write_text("clap")
        assert "applause.txt" in await _type(pilot, "@appl")


async def test_ac202_esc_closes_the_menu_and_keeps_the_task(
    models: _Models, project: Path
) -> None:
    app = _app(models)
    async with app.run_test(size=(100, 30)) as pilot:
        await settle(pilot, 6)
        assert await _type(pilot, "explain @app")
        await pilot.press("escape")
        await settle(pilot, 4)
        assert _rows(pilot) == []
        assert _prompt(pilot).value == "explain @app"
        await pilot.press("enter")
        assert await until(pilot, lambda: bool(models.sent))
    assert models.sent == [("here", "explain @app", None)]


async def test_ac202_the_home_folder_says_why_it_offers_nothing(
    models: _Models, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C9."""
    monkeypatch.chdir(project.parent)
    app = _app(models)
    async with app.run_test(size=(100, 30)) as pilot:
        await settle(pilot, 6)
        assert await _type(pilot, "explain @") == []
        assert "project folder" in screen_text(app)
        await _type(pilot, "x ")
        assert "project folder" not in screen_text(app)


async def test_ac202_a_click_takes_the_file(models: _Models, project: Path) -> None:
    """C11."""
    app = _app(models)
    async with app.run_test(size=(100, 30)) as pilot:
        await settle(pilot, 6)
        assert len(await _type(pilot, "explain @app")) == 3
        await pilot.click("#palette", offset=(4, 2))
        await settle(pilot, 4)
        assert _prompt(pilot).value == "explain @tests/test_app.py "
        assert app.focused is app.query_one("#prompt")


async def test_ac202_a_long_path_shows_the_files_own_name(
    models: _Models, project: Path
) -> None:
    """C12."""
    deep = project / "/".join(["a-folder-with-a-long-name"] * 5)
    deep.mkdir(parents=True)
    (deep / "the-last-part.txt").write_text("x")
    app = _app(models)
    async with app.run_test(size=(60, 24)) as pilot:
        await settle(pilot, 6)
        assert len(await _type(pilot, "explain @a-folder")) == 1
        (row,) = [
            line for line in screen_text(app).splitlines() if "long-name/" in line
        ]
        assert row.rstrip().endswith("/the-last-part.txt")
        assert "…" in row


async def test_ac202_a_moved_cursor_closes_the_menu(
    models: _Models, project: Path
) -> None:
    """C13: a menu that opened by itself would take the enter that sends a task."""
    app = _app(models)
    async with app.run_test(size=(100, 30)) as pilot:
        await settle(pilot, 6)
        assert await _type(pilot, "read @RE") == ["README.md"]
        await pilot.press("home")
        await settle(pilot, 4)
        assert _rows(pilot) == []
        await pilot.press("end")
        assert await _type(pilot, "A") == ["README.md"]
        await pilot.press("left")
        await settle(pilot, 4)
        assert _rows(pilot) == []
        await pilot.press("enter")
        assert await until(pilot, lambda: bool(models.sent))
    assert models.sent[0][:2] == ("here", "read @REA")


async def test_ac202_a_menu_does_not_open_after_the_cursor_moved(
    models: _Models, project: Path, read_it: threading.Event
) -> None:
    """C13: enter put the file into the middle of the name instead of sending."""
    app = _app(models)
    async with app.run_test(size=(100, 30)) as pilot:
        await settle(pilot, 6)
        assert await _type(pilot, "explain @ap") == []
        await pilot.press("left")
        read_it.set()
        assert await until(pilot, lambda: bool(app._offered_files))
        await settle(pilot, 4)
        assert _rows(pilot) == []
        await pilot.press("enter")
        assert await until(pilot, lambda: bool(models.sent))
    assert models.sent[0][:2] == ("here", "explain @ap")
