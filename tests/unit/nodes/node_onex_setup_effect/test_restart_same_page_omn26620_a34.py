# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""After an update onex restarts on the same page, with the earlier answers and the typed
text (OMN-26620 AC233).

Failure modes, listed before the code:

R1   the output comes back different: an answer as plain text, a card lost, a line gone,
     colours of another theme
R2   the typed text or its cursor is lost
R3   ctrl+y copies nothing, or not the newest answer
R4   a follow-up with + goes to other places than before: the cloud's answers to the own
     models or back, or the answers of several servers to one
R5   a follow-up with + after the restart goes without the earlier answer
R6   a pasted text's mark goes to the model as the mark, not the text
R7   the up key forgets the tasks, or shows the tasks of earlier days twice
R8   the page that was open does not open again; a word from the file runs a command
R9   the start screen comes back, or the closing line counts only the new onex
R10  a task that waits for the first model is lost
R11  somebody signed out, or another account, sees or sends what was kept
R12  the file is open to others, left half written, or a fault in writing it holds up
     the restart
R13  a damaged, old, linked or foreign file is used, or stays on the disk
R14  files of processes that are gone stay for ever, or one of a running onex is removed
R15  a newer or older onex cannot read the file and fails
R16  a key stands in the file
R17  a large session takes seconds to come back
R18  the TUI never reads the file when it starts
R19  onex says that a newer version is available, and it is the one that runs
"""

from __future__ import annotations

import json
import os
import stat
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from textual import events
from textual.pilot import Pilot
from textual.widgets import Input

from omnimarket.nodes.node_onex_setup_effect import cli_tui, tui_restart
from omnimarket.nodes.node_onex_setup_effect.cli_theme import colours_for
from omnimarket.nodes.node_onex_setup_effect.cli_tui import OnexTui, OutputPane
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
    FIRST,
    OWN,
    SHORTER,
    _answered,
    _app,
    _ask,
    _Models,
    models,
)

pytestmark = pytest.mark.unit

__all__ = ["models", "monkeypatch", "offline", "pytestmark"]

monkeypatch = tui_parts.monkeypatch

PERSON, OTHER_PERSON = "person@example.test", "other@example.test"
CODE = "Use **this**:\n\n```python\ndef add(a, b):\n    return a + b\n```"
PASTED = "first pasted line\nsecond pasted line\nthird pasted line"
SIZE = (100, 34)


@pytest.fixture(autouse=True)
def folder(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """The ``~/.onex`` of this test."""
    place = tmp_path / "onex-home"
    monkeypatch.setattr(tui_restart.RestartStore, "_folder", place)
    return place


def _file(folder: Path, pid: int | None = None) -> Path:
    return folder / f"restart-{pid or os.getpid()}.json"


def _flat(app: OnexTui) -> str:
    return " ".join(screen_text(app).split())


def _prompt(app: OnexTui) -> Input:
    return app.screen_stack[0].query_one("#prompt", Input)


def _pane(app: OnexTui) -> OutputPane:
    return app.screen_stack[0].query_one("#output", OutputPane)


def _words(app: OnexTui) -> str:
    return "\n".join(block.plain for block in _pane(app).blocks)


def _restart(app: OnexTui, page: str = "") -> None:
    """What the window of the update does before the restart."""
    tui_restart.remember(app, page)
    app.exit(cli_tui.RESTART)


def _new(models: _Models, *, first: str = "") -> OnexTui:
    """The onex after the restart, as ``tui_command`` makes it."""
    app = _app(models, first=first)
    app.kept = tui_restart.remembered()
    return app


async def _back(pilot: Pilot[int], words: str) -> None:
    assert await until(pilot, lambda: words in _flat(pilot.app)), screen_text(pilot.app)
    await settle(pilot, 6)


async def _type(pilot: Pilot[int], text: str) -> None:
    prompt = _prompt(pilot.app)
    prompt.focus()
    prompt.value = text
    prompt.cursor_position = len(text)
    await settle(pilot, 2)


def _send_keys(pilot: Pilot[int], text: str) -> None:
    pilot.app.post_message(events.Paste(text))


async def test_output_typed_text_cursor_and_copying_come_back(
    models: _Models, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R1, R2, R3, R9."""
    given: list[str] = []
    monkeypatch.setattr(cli_tui, "copy_text", lambda text: given.append(text) or True)
    models.answers["code"] = CODE
    old = _app(models)
    async with old.run_test(size=SIZE) as pilot:
        await settle(pilot, 6)
        await _answered(pilot, models, FIRST.task)
        await _ask(pilot, "code", lambda: "def add" in screen_text(old))
        await _type(pilot, "half typed words")
        _prompt(old).cursor_position = 4
        await settle(pilot, 6)
        before = screen_text(old)
        blocks = [(b.plain, sorted(b.classes)) for b in _pane(old).blocks]
        done, opened = list(old.tasks_done), old._opened
        _restart(old)
    new = _new(models)
    async with new.run_test(size=SIZE, notifications=True) as pilot:
        await _back(pilot, "half typed words")
        assert [(b.plain, sorted(b.classes)) for b in _pane(new).blocks] == blocks
        assert screen_text(new) == before
        assert _prompt(new).cursor_position == 4
        await pilot.press("X")  # it goes in at the cursor and replaces nothing
        assert _prompt(new).value == "halfX typed words"
        assert new.tasks_done == done
        assert len(done) == 2
        assert new._opened == opened
        assert "Your task" not in screen_text(new)
        await pilot.press("ctrl+y")
        assert await until(pilot, lambda: given == [CODE]), given


@pytest.mark.parametrize("loaded", [False, True])
async def test_that_a_newer_onex_is_there_is_over_after_the_restart(
    models: _Models, loaded: bool
) -> None:
    """R19."""
    old = _app(models)
    async with old.run_test(size=SIZE) as pilot:
        await settle(pilot, 6)
        old._say_newer("0.0.11", loaded)
        await _answered(pilot, models, "one")
        assert "onex 0.0.11" in _words(old)
        _restart(old)
    new = _new(models)
    async with new.run_test(size=SIZE) as pilot:
        await _back(pilot, "Yes.")
        assert "onex 0.0.11" not in _words(new), _words(new)


async def test_written_lines_take_the_colours_of_the_theme_that_is_on(
    models: _Models, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R1."""
    old = _app(models)
    async with old.run_test(size=SIZE) as pilot:
        await settle(pilot, 6)
        old.theme = "onex-dark"
        await _answered(pilot, models, "hello")
        _restart(old)
    monkeypatch.setattr(cli_tui.ThemeStore, "load", lambda: "onex-light")
    new = _new(models)
    async with new.run_test(size=SIZE) as pilot:
        await _back(pilot, "hello")
        echo = _pane(new).blocks[0].source
        colours = {str(span.style) for span in echo.spans}
        light = tui_design().themes["onex-light"]
        assert any(light.primary.lower() in one.lower() for one in colours), colours


async def test_a_follow_up_goes_with_the_earlier_answer_to_the_same_place(
    models: _Models,
) -> None:
    """R5."""
    old = _app(models)
    async with old.run_test(size=SIZE) as pilot:
        await settle(pilot, 6)
        await _answered(pilot, models, FIRST.task)
        talk = old._talk
        _restart(old)
    new = _new(models)
    async with new.run_test(size=SIZE) as pilot:
        await _back(pilot, FIRST.answer)
        assert new._talk == talk
        assert talk.answered_at
        assert "follow-up" in _prompt(new).placeholder
        await _answered(pilot, models, "+ " + SHORTER.task)
    along = models.sent[-1][2]
    assert [one.answer for one in along.earlier] == [FIRST.answer]
    assert along.answered_at
    assert along.answered_at in OWN


async def test_the_answers_of_several_servers_stay_marked_as_that(
    models: _Models,
) -> None:
    """R4."""
    models.at = {SHORTER.task: "http://192.0.2.9:8000/v1/chat/completions"}
    old = _app(models)
    async with old.run_test(size=SIZE) as pilot:
        await settle(pilot, 6)
        await _answered(pilot, models, FIRST.task)
        await _answered(pilot, models, "+ " + SHORTER.task)
        assert old._talk.answered_at == ""
        _restart(old)
    new = _new(models)
    async with new.run_test(size=SIZE) as pilot:
        await _back(pilot, SHORTER.answer)
        assert new._talk.answered_at == ""
        assert len(new._talk.answers) == 2


async def test_what_the_cloud_answered_is_not_told_here(models: _Models) -> None:
    """R4."""
    old = _app(models)
    async with old.run_test(size=SIZE) as pilot:
        await settle(pilot, 6)
        old._cloud = True
        await _answered(pilot, models, FIRST.task)
        _restart(old)
    new = _new(models)
    async with new.run_test(size=SIZE) as pilot:
        await _back(pilot, FIRST.answer)
        new._cloud = False
        await _ask(pilot, "+ " + SHORTER.task, lambda: "Cloud" in _flat(new))
        assert len(models.sent) == 1
        new._cloud = True
        await _answered(pilot, models, "+ " + SHORTER.task)
    assert FIRST.answer in str(models.sent[-1][2])


async def test_a_pasted_text_still_stands_behind_its_mark(models: _Models) -> None:
    """R6."""
    old = _app(models)
    async with old.run_test(size=SIZE) as pilot:
        await settle(pilot, 6)
        _prompt(old).focus()
        _send_keys(pilot, PASTED)
        await settle(pilot, 4)
        mark = _prompt(old).value
        assert mark.startswith("[pasted")
        await pilot.press("enter")
        assert await until(pilot, lambda: len(models.sent) == 1)
        await settle(pilot, 8)
        _send_keys(pilot, PASTED + "\nand a fourth")
        await settle(pilot, 4)
        typed = _prompt(old).value
        _restart(old)
    new = _new(models)
    async with new.run_test(size=SIZE) as pilot:
        await _back(pilot, typed)
        await pilot.press("enter")
        assert await until(pilot, lambda: len(models.sent) == 2)
        assert "and a fourth" in str(models.sent[-1])
        assert await until(pilot, lambda: new._active_task is None)
        await pilot.press("up", "up")
        assert await until(pilot, lambda: _prompt(new).value == mark)
        await pilot.press("enter")
        assert await until(pilot, lambda: len(models.sent) == 3)
        assert "third pasted line" in str(models.sent[-1])


async def test_the_up_key_keeps_its_list_and_reads_no_day_twice(
    models: _Models, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R7."""
    from omnimarket.nodes.node_onex_setup_effect import tui_app

    monkeypatch.setattr(tui_app, "earlier_tasks", lambda _before: ["from yesterday"])
    old = _app(models)
    async with old.run_test(size=SIZE) as pilot:
        await settle(pilot, 6)
        await _answered(pilot, models, "one")
        await pilot.press("up", "up")
        assert await until(pilot, lambda: _prompt(old).value == "from yesterday")
        await _type(pilot, "")
        _restart(old)
    new = _new(models)
    async with new.run_test(size=SIZE) as pilot:
        await _back(pilot, "Yes.")
        await pilot.press("up", "up", "up")
        await settle(pilot, 8)
        assert _prompt(new).value == "from yesterday"
        assert new._history == ["from yesterday", "one"]


@pytest.mark.parametrize(
    ("page", "screen"),
    [
        ("settings", "SettingsScreen"),
        ("privacy", "PrivacyScreen"),
        ("config", "ProvidersScreen"),
    ],
)
async def test_the_page_that_was_open_opens_again(
    models: _Models, page: str, screen: str
) -> None:
    """R8."""
    old = _app(models)
    async with old.run_test(size=SIZE) as pilot:
        await settle(pilot, 6)
        await _answered(pilot, models, "one")
        _restart(old, page)
    new = _new(models)
    async with new.run_test(size=SIZE) as pilot:
        assert await until(pilot, lambda: type(new.screen).__name__ == screen), (
            new.screen
        )
        await pilot.press("escape")
        await _back(pilot, "Yes.")


@pytest.mark.parametrize("word", ["quit", "logout", "clear", "update", "no-page"])
async def test_a_word_in_the_file_that_is_no_page_runs_nothing(
    models: _Models, folder: Path, word: str
) -> None:
    """R8."""
    old = _app(models)
    async with old.run_test(size=SIZE) as pilot:
        await settle(pilot, 6)
        await _answered(pilot, models, "one")
        _restart(old)
    kept = json.loads(_file(folder).read_text())
    _file(folder).write_text(json.dumps({**kept, "page": word}))
    new = _new(models)
    async with new.run_test(size=SIZE) as pilot:
        await _back(pilot, "Yes.")
        assert len(new.screen_stack) == 1
        assert new.return_code is None
        assert "one" in _words(new)
    assert len(models.sent) == 1


async def test_a_task_that_waits_for_a_model_is_still_sent(models: _Models) -> None:
    """R10."""
    old = _app(models)
    async with old.run_test(size=SIZE) as pilot:
        await settle(pilot, 6)
        old.kept_task = "waits for a model"
        _restart(old)
    new = _new(models)
    async with new.run_test(size=SIZE) as pilot:
        assert await until(
            pilot, lambda: [s[1] for s in models.sent] == ["waits for a model"]
        ), models.sent
        assert new.kept_task is None


def _sign_ins(
    monkeypatch: pytest.MonkeyPatch, account: str | None, *, required: bool
) -> list[str | None]:
    person = [account]
    monkeypatch.setattr(cli_tui, "signed_in_account", lambda: person[0])
    monkeypatch.setattr(cli_tui, "sign_in_required", lambda: required and not person[0])
    return person


async def _asked_by_person(models: _Models) -> None:
    old = _app(models)
    async with old.run_test(size=SIZE) as pilot:
        await settle(pilot, 6)
        await _answered(pilot, models, FIRST.task)
        await _type(pilot, "secret plans")
        _restart(old, "privacy")


def _nothing_of_it(app: OnexTui) -> None:
    assert FIRST.answer not in screen_text(app) + _words(app)
    assert "secret plans" not in _prompt(app).value + screen_text(app)
    assert app._history == []
    assert not app._talk.answers
    assert type(app.screen).__name__ != "PrivacyScreen"


@pytest.mark.parametrize("who", [PERSON, OTHER_PERSON, "local"])
async def test_signed_out_nothing_shows_until_the_same_person_signs_in(
    models: _Models, monkeypatch: pytest.MonkeyPatch, who: str
) -> None:
    """R11."""
    person = _sign_ins(monkeypatch, PERSON, required=True)
    await _asked_by_person(models)
    person[0] = None
    new = _new(models)
    async with new.run_test(size=SIZE) as pilot:
        assert await until(pilot, lambda: type(new.screen).__name__ == "SignInScreen")
        await settle(pilot, 8)
        _nothing_of_it(new)
        if who == "local":  # "On this computer": no sign-in is asked from now on
            monkeypatch.setattr(cli_tui, "sign_in_required", lambda: False)
            new.screen.dismiss()
        else:
            person[0] = who
            new.sync_gate()
        assert await until(pilot, lambda: len(new.screen_stack) <= 2)
        if who != PERSON:
            await settle(pilot, 12)
            _nothing_of_it(new)
            assert new.kept is None
            return
        assert await until(
            pilot, lambda: type(new.screen).__name__ == "PrivacyScreen"
        ), new.screen
        await pilot.press("escape")
        await _back(pilot, FIRST.answer)
        assert _prompt(new).value == "secret plans"


async def test_another_account_after_the_restart_gets_nothing(
    models: _Models, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R11."""
    person = _sign_ins(monkeypatch, PERSON, required=False)
    await _asked_by_person(models)
    person[0] = OTHER_PERSON
    new = _new(models)
    async with new.run_test(size=SIZE) as pilot:
        await settle(pilot, 12)
        _nothing_of_it(new)


async def test_signed_out_where_a_sign_in_is_asked_nothing_is_written(
    models: _Models, monkeypatch: pytest.MonkeyPatch, folder: Path
) -> None:
    """R11."""
    person = _sign_ins(monkeypatch, PERSON, required=True)
    old = _app(models)
    async with old.run_test(size=SIZE) as pilot:
        await settle(pilot, 6)
        await _answered(pilot, models, FIRST.task)
        person[0] = None
        tui_restart.remember(old, "")
    assert not _file(folder).exists()


async def _written(models: _Models, *, typed: str = "half typed") -> None:
    old = _app(models)
    async with old.run_test(size=SIZE) as pilot:
        await settle(pilot, 6)
        await _answered(pilot, models, "one")
        await _type(pilot, typed)
        _restart(old)


async def test_the_file_is_private_and_whole(models: _Models, folder: Path) -> None:
    """R12."""
    folder.mkdir(mode=0o755)
    folder.chmod(0o755)
    await _written(models)
    assert [p.name for p in folder.iterdir()] == [_file(folder).name]
    assert stat.S_IMODE(_file(folder).stat().st_mode) == 0o600
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    assert json.loads(_file(folder).read_text())["typed"] == "half typed"


@pytest.mark.parametrize("fault", ["folder", "rename"])
async def test_a_file_that_cannot_be_written_holds_up_nothing(
    models: _Models, monkeypatch: pytest.MonkeyPatch, folder: Path, fault: str
) -> None:
    """R12."""
    if fault == "folder":
        folder.write_text("a file where the folder belongs")
    else:

        def full(*_: object) -> None:
            raise OSError(28, "No space left on device")

        monkeypatch.setattr(os, "replace", full)
    await _written(models)  # it did not raise
    if fault == "rename":
        assert list(folder.iterdir()) == []


def _put(folder: Path, content: dict[str, Any] | str, *, mode: int = 0o600) -> Path:
    folder.mkdir(mode=0o700, exist_ok=True)
    path = _file(folder)
    text = content if isinstance(content, str) else json.dumps(content)
    path.write_text(text)
    path.chmod(mode)
    return path


def _good(**changes: object) -> dict[str, Any]:
    return {"format": 1, "written": time.time(), "typed": "kept words", **changes}


def test_a_good_file_is_read_once(folder: Path) -> None:
    """R13."""
    path = _put(folder, _good())
    kept = tui_restart.remembered()
    assert kept is not None
    assert kept.typed == "kept words"
    assert not path.exists()
    assert tui_restart.remembered() is None


@pytest.mark.parametrize(
    "content",
    [
        "",
        "{not json",
        "[1, 2]",
        '"words"',
        json.dumps({"written": 0}),
        lambda: json.dumps(_good(format=2)),
        lambda: json.dumps(_good(written=time.time() - 601)),
        lambda: json.dumps(_good(written=time.time() + 3600)),
        lambda: json.dumps(_good(written="yesterday")),
        lambda: json.dumps(_good(history=7)),
        "\udcff".encode("utf-8", "surrogateescape").decode("latin-1"),
    ],
    ids=[
        "empty",
        "cut",
        "list",
        "words",
        "no-format",
        "other-format",
        "old",
        "from-ahead",
        "no-time",
        "wrong-type",
        "not-text",
    ],
)
def test_a_file_that_cannot_be_used_is_removed(
    folder: Path, content: str | Callable[[], str]
) -> None:
    """R13."""
    # A file dated from now is written here, not when this module loaded.
    path = _put(folder, content if isinstance(content, str) else content())
    assert tui_restart.remembered() is None
    assert not path.exists()


def test_a_file_open_to_others_is_not_used(folder: Path) -> None:
    """R13."""
    path = _put(folder, _good(), mode=0o644)
    assert tui_restart.remembered() is None
    assert not path.exists()


def test_a_link_is_not_followed(folder: Path, tmp_path: Path) -> None:
    """R13."""
    target = tmp_path / "somewhere-else"
    target.write_text(json.dumps(_good()))
    target.chmod(0o600)
    folder.mkdir()
    _file(folder).symlink_to(target)
    assert tui_restart.remembered() is None
    assert not _file(folder).is_symlink()
    assert target.exists()


def test_a_file_of_another_user_is_not_used(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R13."""
    _put(folder, _good())
    other = os.getuid() + 1
    monkeypatch.setattr(os, "getuid", lambda: other)
    assert tui_restart.remembered() is None


def _gone_pid() -> int:
    for pid in range(4_000_000, 4_100_000):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return pid
        except PermissionError:
            continue
    raise AssertionError("no free process number")


def test_old_files_of_processes_that_are_gone_are_removed(folder: Path) -> None:
    """R14."""
    folder.mkdir()
    gone = _gone_pid()
    two_days = time.time() - 2 * 86400
    old = _file(folder, gone)
    half = folder / f"restart-{gone}.tmp"
    young = _file(folder, gone + 1)
    running = _file(folder, os.getppid())
    other = folder / "status.json"
    for path in (old, half, young, running, other):
        path.write_text("{}")
    for path in (old, half, running, other):
        os.utime(path, (two_days, two_days))
    tui_restart.remembered()
    assert sorted(p.name for p in folder.iterdir()) == sorted(
        p.name for p in (young, running, other)
    )


def test_a_newer_file_is_read_and_missing_fields_have_defaults(folder: Path) -> None:
    """R15."""
    _put(
        folder,
        _good(
            something_new={"a": 1},
            talk={"answers": [{"task": "t", "answer": "a", "new": 1}], "new": 2},
            blocks=[{"plain": "a line", "look": "not yet known", "new": 3}],
        ),
    )
    kept = tui_restart.remembered()
    assert kept is not None
    assert kept.talk.answers[0].answer == "a"
    assert kept.blocks[0].plain == "a line"
    assert kept.history == ()
    assert kept.kept_task is None
    assert kept.page == ""


async def test_a_block_that_an_older_onex_does_not_know_shows_as_words(
    models: _Models, folder: Path
) -> None:
    """R15."""
    _put(
        folder,
        _good(
            started=True,
            blocks=[
                {"plain": "a line of a newer onex", "look": "chart"},
                {
                    "plain": "with a bad colour",
                    "look": "text",
                    "spans": [[0, 4, "no such colour"]],
                },
            ],
            colours={"name": "half a theme"},
        ),
    )
    new = _new(models)
    async with new.run_test(size=SIZE) as pilot:
        await _back(pilot, "a line of a newer onex")
        assert "with a bad colour" in _flat(new)


async def test_no_key_gets_into_the_file(models: _Models, folder: Path) -> None:
    """R16."""
    key = "sk-" + "A1b2C3d4" * 4
    models.answers["show"] = "set api_key=os.environ['NAME'] first"
    old = _app(models)
    async with old.run_test(size=SIZE) as pilot:
        await settle(pilot, 6)
        await _answered(pilot, models, f"use {key} here")
        await _answered(pilot, models, "show")
        await _type(pilot, f"and {key}")
        _restart(old)
    written = _file(folder).read_text()
    assert key not in written
    # What only reads like a setting is the person's text and stays as it was.
    assert "api_key=os.environ['NAME']" in written


async def test_a_large_session_keeps_the_newest_and_says_so(
    models: _Models, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R17, R3."""
    given: list[str] = []
    monkeypatch.setattr(cli_tui, "copy_text", lambda text: given.append(text) or True)
    old = _app(models)
    async with old.run_test(size=SIZE) as pilot:
        await settle(pilot, 6)
        old._finish_welcome()
        for number in range(30):
            _pane(old).write(f"answer {number} " + "word " * 4000, kind="answer")
        await settle(pilot, 6)
        _restart(old)
    written = json.loads(_file(folder).read_text())
    assert 1 <= len(written["blocks"]) < 30
    assert (
        sum(len(b["plain"]) for b in written["blocks"]) <= tui_restart.KEEP_CHARACTERS
    )
    assert written["blocks"][-1]["plain"].startswith("answer 29 ")
    new = _new(models)
    async with new.run_test(size=SIZE, notifications=True) as pilot:
        await _back(pilot, "word word")
        assert _pane(new).blocks[0].plain == tui_design().words["restart_left_out"]
        await pilot.press("ctrl+y")
        assert await until(pilot, lambda: bool(given))
        assert given[0].startswith("answer 29 ")


async def test_one_answer_larger_than_the_bound_and_the_newest_answer_stay(
    models: _Models, folder: Path
) -> None:
    """R3, R17."""
    old = _app(models)
    async with old.run_test(size=SIZE) as pilot:
        await settle(pilot, 6)
        _pane(old).write("the newest answer", kind="answer")
        _pane(old).write("x" * (tui_restart.KEEP_CHARACTERS + 1))
        await settle(pilot, 4)
        _restart(old)
    written = json.loads(_file(folder).read_text())["blocks"]
    assert written[0]["plain"] == "the newest answer"


def test_tui_command_reads_what_was_kept(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R18."""
    from click.testing import CliRunner

    seen: list[str] = []
    _put(folder, _good())
    monkeypatch.setattr(cli_tui.OnexTui, "run", lambda app: seen.append(app.kept.typed))
    monkeypatch.setattr(cli_tui, "route_commands", lambda: None)
    assert CliRunner().invoke(cli_tui.tui_command).exit_code == 0
    assert seen == ["kept words"]
    assert not _file(folder).exists()


async def test_what_was_done_before_still_counts_at_the_end(models: _Models) -> None:
    """R9."""
    old = _app(models)
    async with old.run_test(size=SIZE) as pilot:
        await settle(pilot, 6)
        await _answered(pilot, models, "one")
        _restart(old)
    new = _new(models)
    async with new.run_test(size=SIZE) as pilot:
        await _back(pilot, "Yes.")
        await _answered(pilot, models, "two")
    assert len(new.tasks_done) == 2
    assert isinstance(new._opened, datetime)


def _heading_colour(app: OnexTui) -> str | None:
    for row in screen_cells(app):
        line = "".join(cell.char for cell in row)
        if "A heading" in line:
            return row[line.index("A heading")].fg
    return None


async def test_a_restored_answer_follows_a_theme_that_is_chosen_later(
    models: _Models,
) -> None:
    """R1."""
    models.answers["head"] = "# A heading\n\nand words"
    old = _app(models)
    async with old.run_test(size=SIZE) as pilot:
        await settle(pilot, 6)
        old.theme = "onex-dark"
        await _ask(pilot, "head", lambda: "A heading" in screen_text(old))
        _restart(old)
    new = _new(models)
    async with new.run_test(size=SIZE) as pilot:
        await _back(pilot, "A heading")
        for theme in ("onex-dark", "onex-light", "onex-dark"):
            new.theme = theme
            await settle(pilot, 8)
            assert _heading_colour(new) == colours_for(new).primary.lower(), theme
