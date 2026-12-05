# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Delegation on a short window (OMN-26620 AC65, AC76, AC79).

Failure modes this suite is written against (enumerated before the code):
  F1  a refused switch pushes the switch, or part of the note, off the screen.
  F2  the first-model line and Models are not there when the tab opens, with or
      without the restart note.
  F3  a window of 80x29 shows fewer tasks than it did.
  F4  Recent tasks has no row at 120x24.
  F5  a short window shows one task line where it kept two.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from textual.widgets import OptionList

from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    command,
    offline,
    screen_text,
    selection,
    settle,
    start,
    usage,
)
from tests.unit.nodes.node_onex_setup_effect.test_delegation_guard_omn26620 import (
    _Store,
)

__all__ = ["offline"]
pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

_RESTART = "Restart Claude Code, or run /reload-plugins, to apply this."
#: The fix delegation gives when it has nothing better to say.
_REFUSED = (
    "The delegate skill could not be changed. Open Claude Code and check its "
    "plugins, then try again."
)


def _machine(
    monkeypatch: pytest.MonkeyPatch, *, refuse: bool = False, tasks: int = 3
) -> Any:
    store = _Store(selection().entries, enabled=True)
    for state, skill in (("on", "enabled"), ("off", "disabled")):
        store._by_command[("delegation", state)] = json.dumps(
            {"status": state, "skill": skill, "restart_note": _RESTART}
        )
    capture = store.capture

    async def run(argv: tuple[str, ...], stdin: str | None = None) -> Any:
        if refuse and argv[:2] == ("delegation", "off"):
            return 1, json.dumps({"status": "failed", "fix": _REFUSED}), ""
        return await capture(argv, stdin)

    store.capture = run  # type: ignore[method-assign]
    made = store.make_app()
    load_status = made._load_status

    async def status() -> Any:
        read = await load_status()
        plugin = {
            "skill": "enabled" if store.enabled else "disabled",
            "automatic_hook": "on" if store.enabled else "off",
        }
        return read.model_copy(update={"hooks": {**read.hooks, **plugin}})

    measured = usage()
    measured = measured.model_copy(update={"recent": measured.recent[:tasks]})

    async def load_usage() -> Any:
        return measured

    monkeypatch.setattr(made, "_load_status", status)
    monkeypatch.setattr(made, "_load_usage", load_usage)
    # A toast passes; what is under it is what is checked.
    monkeypatch.setattr(made, "notify", lambda *_a, **_kw: None)
    return made


def _words(made: Any) -> str:
    return " ".join(screen_text(made).replace("│", " ").split())


def _list_lines(made: Any) -> int:
    return int(made.screen.query_one("#recent", OptionList).size.height)


async def _flip(pilot: Any) -> None:
    await pilot.press("space")
    await settle(pilot, 18)


async def test_a_refused_switch_keeps_the_switch_and_the_whole_note(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F1."""
    made = _machine(monkeypatch, refuse=True)
    async with made.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        await command(pilot, "delegation")
        await _flip(pilot)
        shown = screen_text(made)
        assert "ON    ████" in shown, shown
        note = made.screen.query_one("#dnote")
        said = " ".join(str(note.render()).split())
        assert _REFUSED in said, said
        words = _words(made)
        for word in ("not switched off", "delegate skill", "then try", "again."):
            assert word in words, (word, shown)
        assert note.region.height == note.outer_size.height
        panel = made.screen.query_one("#claude-panel")
        assert panel.content_region.contains_region(note.region), shown


@pytest.mark.parametrize("size", [(80, 24), (99, 24), (100, 24)])
async def test_the_first_model_and_models_are_there_on_open(
    monkeypatch: pytest.MonkeyPatch, size: tuple[int, int]
) -> None:
    """F2: on open, then with the restart note after off and after on."""
    made = _machine(monkeypatch)
    async with made.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "delegation")
        for state in ("open", "off", "on"):
            if state != "open":
                await _flip(pilot)
                assert "/reload-plugins" in _words(made), screen_text(made)
            words = _words(made)
            assert "Tasks try Qwen3.8-27B first." in words, screen_text(made)
            assert "Models ▸" in words, screen_text(made)


@pytest.mark.parametrize("tasks", [3, 5])
async def test_80x29_keeps_three_tasks(
    monkeypatch: pytest.MonkeyPatch, tasks: int
) -> None:
    """F3."""
    made = _machine(monkeypatch, tasks=tasks)
    async with made.run_test(size=(80, 29)) as pilot:
        await start(pilot)
        await command(pilot, "delegation")
        assert _list_lines(made) >= 3, screen_text(made)
        for task in usage().recent[:3]:
            assert task.title in screen_text(made)


async def test_120x24_shows_tasks(monkeypatch: pytest.MonkeyPatch) -> None:
    """F4."""
    made = _machine(monkeypatch)
    async with made.run_test(size=(120, 24)) as pilot:
        await start(pilot)
        await command(pilot, "delegation")
        assert _list_lines(made) >= 1, screen_text(made)
        assert usage().recent[0].title in screen_text(made)
        assert "Models ▸" in screen_text(made)


@pytest.mark.parametrize("size", [(80, 24), (100, 24), (120, 24)])
async def test_a_short_window_shows_two_task_lines_or_more(
    monkeypatch: pytest.MonkeyPatch, size: tuple[int, int]
) -> None:
    """F5: at least two lines, never one: the newest two tasks are painted."""
    made = _machine(monkeypatch)
    async with made.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "delegation")
        for state in ("open", "off", "on"):
            if state != "open":
                await _flip(pilot)
            assert _list_lines(made) >= 2, (state, screen_text(made))
            for task in usage().recent[:2]:
                assert task.title in screen_text(made), state
