# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The start screen of the onex TUI: the big logo, and a first task that is ready to send
(OMN-26620 AC217).

Failure modes, listed before the code:

H1  the logo goes before the first task: the / menu or a page was open, or a line was printed
H2  in a small window a setup card, an outcome, the next step or the prompt is cut off
H3  from 100x30 the setup cards are no cards any more
H4  the offered task names a secret file, or a file outside the project
H5  a project without a file that can go along gets no task, or a broken one
H6  the down key puts in something else than was offered, or takes the place of typed text
H7  the file that the offered task names does not go along with it
H8  a task is offered while there is no model for it
H9  a large project holds up the first screen
H10 the offered task is about a long file, with which a slow model is busy for minutes
H11 the look for a file ends while onex closes: its answer has no screen any more
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable
from pathlib import Path

import pytest
from textual.pilot import Pilot
from textual.widgets import Input

from omnimarket.handlers.task_context import ChosenFile, TaskContext
from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_tui import (
    ModelTuiStatus,
    OnexTui,
    welcome_renderable,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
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

_WINDOWS = [(60, 24), (80, 24), (100, 30), (130, 38)]
_STEPS = ["Add provider", "Choose models", "Turn on delegation", "Use Claude Code"]
_CODE = "def add(a, b): return a + b\n"
_WITHOUT_A_FILE = "Write a Python function that checks an email address"

Project = Callable[..., Path]


@pytest.fixture
def project(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Project:
    """A folder with the files that are named, in which onex starts."""

    def with_files(**files: str) -> Path:
        root = tmp_path / "home" / "project"
        root.mkdir(parents=True)
        for name, text in files.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(text)
        monkeypatch.setenv("HOME", str(tmp_path / "home"))
        monkeypatch.chdir(root)
        return root

    return with_files


def _rows(app: OnexTui) -> list[str]:
    return screen_text(app).splitlines()


def _logo(app: OnexTui) -> bool:
    """Whether the whole logo is on the screen."""
    logo = [row.strip() for row in welcome_renderable(diagram=False).plain.splitlines()]
    rows = _rows(app)
    tops = [n for n, row in enumerate(rows) if logo[0] in row]
    return any(
        all(part in row for part, row in zip(logo[:5], rows[top:], strict=False))
        for top in tops
    )


def _prompt(app: OnexTui) -> Input:
    return app.query_one("#prompt", Input)


async def _started(pilot: Pilot[int], app: OnexTui) -> None:
    assert await until(pilot, lambda: "Turn on delegation" in screen_text(app))
    await settle(pilot, 6)


async def _offered(pilot: Pilot[int], app: OnexTui) -> str:
    """The task that the empty prompt offers."""
    assert await until(pilot, lambda: "“" in _prompt(app).placeholder), screen_text(app)
    said = _prompt(app).placeholder
    assert "press ↓" in said
    return said.split("“")[1].split("”")[0]


@pytest.mark.parametrize("window", _WINDOWS)
async def test_ac217_the_logo_stays_until_the_first_task(
    models: _Models, project: Project, window: tuple[int, int]
) -> None:
    """H1."""
    project()
    app = _app(models)
    async with app.run_test(size=window) as pilot:
        await _started(pilot, app)
        assert _logo(app), screen_text(app)
        await pilot.press("slash")
        await settle(pilot, 6)
        assert _logo(app), screen_text(app)
        assert "/doctor" in screen_text(app), screen_text(app)
        assert _rows(app)[-1].lstrip().startswith("Local"), screen_text(app)
        await pilot.press("escape")
        await settle(pilot, 6)
        assert _logo(app), screen_text(app)
        await pilot.app.push_screen(await app.tab_screen("dashboard"))
        await settle(pilot, 6)
        assert not _logo(app)
        await pilot.press("escape")
        assert await until(pilot, lambda: _logo(app)), screen_text(app)
        await pilot.press(*"hello", "enter")
        assert await until(pilot, lambda: "Yes." in screen_text(app))
        if window != _WINDOWS[-1]:  # a roomy window has the rows for both
            assert not _logo(app), screen_text(app)


@pytest.mark.parametrize("printed", [False, True])
@pytest.mark.parametrize("window", _WINDOWS)
async def test_ac217_setup_outcomes_and_prompt_are_whole(
    models: _Models, project: Project, window: tuple[int, int], printed: bool
) -> None:
    """H1, H2, H3: also with a line above the prompt that says onex is out in a newer version."""
    project()
    newer = "A newer onex is out. Type /update to install it."
    app = _app(models)
    async with app.run_test(size=window) as pilot:
        await _started(pilot, app)
        if printed:
            app._write(newer)
            assert await until(pilot, lambda: newer in screen_text(app)), screen_text(
                app
            )
            await settle(pilot, 6)
        rows = _rows(app)
        shown = "\n".join(rows)
        assert _logo(app), shown
        at = [next(n for n, row in enumerate(rows) if step in row) for step in _STEPS]
        if window[0] < 100:
            assert at == list(range(at[0], at[0] + 4)), shown
        else:  # four cards, each with its frame
            assert all("│" in rows[n] for n in at), shown
        assert (newer in shown) is printed
        assert tui_design().words["next_models"].split("(")[0][:40] in shown
        prompt = _prompt(app).region
        assert prompt.height == 1, shown
        assert prompt.bottom < window[1], shown
        assert rows[-1].lstrip().startswith("Local"), shown
        if not printed or window[1] > 24:  # its row goes to the printed line
            for outcome in ("ower cost", "aster", "ight model"):
                assert outcome in shown, shown


async def test_ac217_the_down_key_puts_in_a_task_for_a_file_and_enter_sends_it(
    models: _Models, project: Project
) -> None:
    """H4, H6, H7."""
    project(**{"app.py": _CODE, ".env": "a secret", "README.md": "read me"})
    app = _app(models)
    async with app.run_test(size=(80, 24)) as pilot:
        await _started(pilot, app)
        task = await _offered(pilot, app)
        assert task == "Explain @app.py"
        assert task in _rows(app)[-2]
        await pilot.press("down")
        await settle(pilot, 6)
        assert _prompt(app).value == task
        await pilot.press("up")
        assert _prompt(app).value == ""
        await pilot.press("down", "down", "enter")
        assert await until(pilot, lambda: bool(models.sent)), screen_text(app)
        assert await until(pilot, lambda: app._active_task is None)
        assert "“" not in _prompt(app).placeholder
    file = ChosenFile("app.py", _CODE)
    assert models.sent == [("here", task, TaskContext(files=(file,)))]


@pytest.mark.parametrize(
    ("files", "named"),
    [
        ({"my app.py": _CODE}, "my app.py"),
        ({"docs/read me.md": "read me"}, "docs/read me.md"),
        ({"deep/down/tool.go": _CODE, "notes.md": "notes"}, "deep/down/tool.go"),
        ({"__init__.py": "", "z_main.py": _CODE}, "z_main.py"),
        ({"a.py": _CODE * 1000, "main.py": _CODE}, "main.py"),
        ({"a.py": _CODE * 1000, "tests/b.py": _CODE * 500}, "a.py"),
        ({'we"ird.py': _CODE, "it's.py": _CODE}, None),
    ],
)
async def test_ac217_the_file_of_the_offered_task_goes_along(
    models: _Models, project: Project, files: dict[str, str], named: str | None
) -> None:
    """H5, H7, H10: a name with spaces, a folder below, an empty file, a long one, only
    long ones, quotes in the name."""
    project(**files)
    app = _app(models)
    async with app.run_test(size=(80, 24)) as pilot:
        await _started(pilot, app)
        task = await _offered(pilot, app)
        name = named or task.removeprefix("Explain @")
        assert task == f"Explain @{name}"
        await pilot.press("down", "enter")
        assert await until(pilot, lambda: bool(models.sent)), screen_text(app)
    file = ChosenFile(name, files[name])
    assert models.sent == [("here", task, TaskContext(files=(file,)))]


@pytest.mark.parametrize(
    "files",
    [
        {},
        {".env": "a secret", "id_rsa": "a secret", ".aws/credentials": "a secret"},
        {"picture.png": "no text", "package-lock.json": "{}"},
        {"one\ntwo.py": _CODE},
    ],
    ids=["empty", "secret", "nothing-to-explain", "a-name-of-two-lines"],
)
async def test_ac217_without_a_file_to_name_the_task_names_none(
    models: _Models, project: Project, files: dict[str, str]
) -> None:
    """H4, H5."""
    root = project(**files)
    outside = root.parent / "outside.py"
    outside.write_text("not of this project")
    (root / "link.py").symlink_to(outside)
    app = _app(models)
    async with app.run_test(size=(80, 24)) as pilot:
        await _started(pilot, app)
        assert await _offered(pilot, app) == _WITHOUT_A_FILE
        await pilot.press("down", "enter")
        assert await until(pilot, lambda: bool(models.sent)), screen_text(app)
    assert models.sent == [("here", _WITHOUT_A_FILE, None)]


async def test_ac217_typed_text_stays_when_the_down_key_is_pressed(
    models: _Models, project: Project
) -> None:
    """H6."""
    project(**{"app.py": _CODE})
    app = _app(models)
    async with app.run_test(size=(80, 24)) as pilot:
        await _started(pilot, app)
        await _offered(pilot, app)
        await pilot.press(*"mine", "down")
        await settle(pilot, 4)
        assert _prompt(app).value == "mine"


@pytest.mark.parametrize(
    ("status", "says"),
    [
        (ModelTuiStatus(models=0, providers=0, delegation="off"), "Start here"),
        (
            ModelTuiStatus(models=1, providers=1, runnable_models=0, delegation="off"),
            "No models can run",
        ),
    ],
    ids=["none", "none that can run"],
)
async def test_ac217_no_task_is_offered_while_there_is_no_model(
    models: _Models,
    project: Project,
    monkeypatch: pytest.MonkeyPatch,
    status: ModelTuiStatus,
    says: str,
) -> None:
    """H8."""
    project(**{"app.py": _CODE})
    app = _app(models)

    async def read() -> ModelTuiStatus:
        return status

    monkeypatch.setattr(app, "_load_status", read)
    async with app.run_test(size=(80, 24)) as pilot:
        assert await until(pilot, lambda: says in screen_text(app))
        await pilot.pause(0.5)
        assert _prompt(app).placeholder == tui_design().prompt_placeholder
        await pilot.press("down")
        await settle(pilot, 4)
        assert _prompt(app).value == ""


async def test_ac217_a_large_project_does_not_hold_up_the_start(
    models: _Models, project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    """H9."""
    project(**{"app.py": _CODE})
    go_on = threading.Event()
    real = cli_tui.names_here

    def slow(most: int) -> tuple[str, ...]:
        go_on.wait(30)
        return real(most)

    monkeypatch.setattr(cli_tui, "names_here", slow)
    app = _app(models)
    async with app.run_test(size=(80, 24)) as pilot:
        await _started(pilot, app)
        assert _prompt(app).placeholder == tui_design().prompt_placeholder
        await pilot.press(*"hello", "enter")
        assert await until(pilot, lambda: "Yes." in screen_text(app))
        go_on.set()
        await pilot.pause(0.5)
        assert "“" not in _prompt(app).placeholder


async def test_ac217_a_look_that_ends_while_onex_closes_draws_nothing(
    models: _Models,
    offline: None,
    project: Project,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """H11."""
    project(**{"calc.py": _CODE})
    closed = threading.Event()

    def late(names: tuple[str, ...]) -> str:
        assert closed.wait(20)
        return "calc.py"

    monkeypatch.setattr(cli_tui, "file_to_explain", late)
    app = _app(models)
    closing = app._close_all

    async def close_then_answer() -> None:
        await closing()
        closed.set()
        while not app._example:
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)

    async with app.run_test(size=(80, 24)) as pilot:
        await _started(pilot, app)
        monkeypatch.setattr(app, "_close_all", close_then_answer)
    assert app._example
