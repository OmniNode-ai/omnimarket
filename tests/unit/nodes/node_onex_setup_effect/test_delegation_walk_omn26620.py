# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Delegation as the terminal walkthrough saw it (OMN-26620 AC76, AC79, AC95).

Failure modes this suite is written against (enumerated before the code):
  W1  a long refusal takes the Recent tasks rows, or its heading.
  W2  a long refusal is cut with no way to read the rest.
  W3  a refusal, or a missing Claude Code, takes a spacing line: under the page
      title, between the panels, or above the key line.
  W4  with Claude Code missing the install instruction is shown twice, before or
      after the switch is pressed.
  W5  with Claude Code missing the instruction is cut off.
  W6  the first-model line and its Models link give way to a long note.
  W7  a page with no single switch keeps the caps of an earlier fit.
  W8  the note redrawn with the same words goes back to its top.
  W9  words or a note are out of sight and the key line does not say how to
      read them; or it says so when everything is in sight.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    command,
    offline,
    panels,
    screen_lines,
    screen_text,
    settle,
    start,
    usage,
)
from tests.unit.nodes.node_onex_setup_effect.test_delegation_short_omn26620 import (
    _flip,
    _list_lines,
    _machine,
    _words,
)

__all__ = ["offline"]
pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

_SIZES = [(80, 24), (100, 30)]
# Amended 2026-12-06 (OMN-26620, operator: plain plugin words): the refusal the
# command gives now names only the onex plugin.
_DEFAULT = (
    "onex could not change the onex plugin in Claude Code. Open Claude Code and "
    "check its plugins, then try again."
)
#: The walkthrough's refusal: the default four times, then its last words.
_LONG = " ".join([_DEFAULT] * 4 + ["Last words of the fix."])


def _refusing(monkeypatch: pytest.MonkeyPatch, fix: str) -> Any:
    made = _machine(monkeypatch, tasks=5)
    runner = made._runner
    capture = runner.capture

    async def run(argv: tuple[str, ...], stdin: str | None = None) -> Any:
        if argv[:2] == ("delegation", "off"):
            return 1, json.dumps({"status": "failed", "fix": fix}), ""
        return await capture(argv, stdin)

    runner.capture = run
    return made


def _no_claude(monkeypatch: pytest.MonkeyPatch) -> Any:
    made = _machine(monkeypatch, tasks=5)
    runner = made._runner
    capture = runner.capture

    async def run(argv: tuple[str, ...], stdin: str | None = None) -> Any:
        if argv[:2] == ("delegation", "status"):
            doc = {
                "status": "off",
                "plugin": "off",
                "claude_code": "not_installed",
                "skill": "unknown",
                "fix": "Claude Code is not installed. Install Claude Code, then try again.",
            }
            return 0, json.dumps(doc), ""
        return await capture(argv, stdin)

    runner.capture = run
    load_status = made._load_status

    async def status() -> Any:
        read = await load_status()
        return read.model_copy(
            update={
                "delegation": "off",
                "hooks": {"claude_code": "not_installed", "plugin": "off"},
            }
        )

    monkeypatch.setattr(made, "_load_status", status)
    return made


def _assert_kept(made: Any, height: int, rows: int) -> None:
    """The three spacing lines, the Recent tasks heading and its task rows."""
    cards = panels(made)
    claude, today = cards["Claude Code"].region, cards["Today"].region
    recent = cards["Recent tasks"].region
    lines = screen_lines(made)
    # Amended 2026-12-06 (OMN-26620 Amendment 23, item 40): below 30 rows
    # there is no blank row under the title.
    if height >= 30:
        assert not lines[claude.y - 1].strip(), screen_text(made)  # under the title
    assert recent.y == max(claude.bottom, today.bottom) + 1, screen_text(made)
    assert recent.bottom == height - 2, screen_text(made)
    assert "Recent tasks" in screen_text(made)
    assert _list_lines(made) >= rows, screen_text(made)
    assert usage().recent[0].title in screen_text(made)
    # W6: the first-model line and Models, where Enter can reach them.
    assert "Tasks try" in screen_text(made), screen_text(made)
    assert "Models ▸" in screen_text(made), screen_text(made)
    assert made.screen.query_one("#deleg-models").region.height == 1


@pytest.mark.parametrize("fix", [_DEFAULT, _LONG], ids=["default", "long"])
@pytest.mark.parametrize("size", _SIZES)
async def test_a_refusal_keeps_the_tasks_and_the_spacing(
    monkeypatch: pytest.MonkeyPatch, size: tuple[int, int], fix: str
) -> None:
    """W1, W2, W3. A taller window keeps two task rows."""
    made = _refusing(monkeypatch, fix)
    async with made.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "delegation")
        _assert_kept(made, size[1], 2)
        await _flip(pilot)
        _assert_kept(made, size[1], 1 if size[1] == 24 else 2)
        # Amended 2026-12-06 (OMN-26620, operator report and screen review R1: one plain sentence, the switch agrees)
        assert "onex could not change the onex plugin" in _words(made)
        assert "████" in screen_text(made)  # the switch
        seen = _left_panel(made)
        # Amended 2026-12-06 (OMN-26620 Amendment 23, item 39): the page is
        # inset one column like the others, so the long fix wraps to one more
        # line and takes one more page at 80x24.
        for _ in range(6):
            await pilot.press("pagedown")
            await settle(pilot, 2)
            seen += " " + _left_panel(made)
        last = fix.split(". ")[-1].split(", ")[-1]
        assert last in " ".join(seen.split()), screen_text(made)
        _assert_kept(made, size[1], 1)


@pytest.mark.parametrize("size", _SIZES)
async def test_a_missing_claude_code_is_said_once_and_whole(
    monkeypatch: pytest.MonkeyPatch, size: tuple[int, int]
) -> None:
    """W3, W4, W5: on open, after the switch, and after it again."""
    said = " ".join(tui_design().words["claude_missing"].split())
    made = _no_claude(monkeypatch)
    async with made.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "delegation")
        for state in ("open", "pressed", "pressed again"):
            if state != "open":
                await _flip(pilot)
            shown = screen_text(made)
            assert shown.count("Install") == 1, (state, shown)
            assert shown.count("Not ready.") == 1, (state, shown)
            panel = " ".join(_left_panel(made).split())
            assert said in panel, (state, shown)
            _assert_kept(made, size[1], 1)


def _left_panel(made: Any) -> str:
    """The Claude Code panel's own cells, line by line, without Today's."""
    region = panels(made)["Claude Code"].region
    cut = [line[region.x : region.right] for line in screen_lines(made)]
    inner = " ".join(c.strip("│ ") for c in cut[region.y + 1 : region.bottom - 1])
    # The switch's own cells sit left of the words: leave only the words.
    for piece in ("╭────────────╮", "│ ████   OFF │", "╰────────────╯", "│"):
        inner = inner.replace(piece, " ")
    return inner


async def test_a_page_with_no_single_switch_drops_an_earlier_fit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """W7."""
    monkeypatch.setattr(cli_tui.DelegationScreen, "_single", lambda _self: False)
    made = _machine(monkeypatch)
    async with made.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        await command(pilot, "delegation")
        screen: Any = made.screen
        assert not screen.query("#dsays")
        panel = screen.query_one("#claude-panel")
        screen.set_class(True, "-fitted")
        panel.styles.max_height = 7
        screen._fit_tasks()
        assert not screen.has_class("-fitted")
        assert panel.styles.max_height is None


async def test_the_same_note_again_keeps_the_readers_place(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """W8."""
    made = _refusing(monkeypatch, _LONG)
    async with made.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        await command(pilot, "delegation")
        await _flip(pilot)
        screen: Any = made.screen
        await pilot.press("pagedown")
        await settle(pilot, 3)
        box = screen.query_one("#dnote-box")
        read = box.scroll_offset.y
        assert read > 0
        note = screen.query_one("#dnote")
        screen._put_note(note, note.render())
        await settle(pilot, 3)
        assert box.scroll_offset.y == read
        screen._put_note(note, "Something else. " * 40)
        await settle(pilot, 3)
        assert box.scroll_offset.y == 0


async def test_the_key_line_says_how_to_read_what_is_out_of_sight(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """W9."""
    made = _refusing(monkeypatch, _DEFAULT)
    async with made.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        await command(pilot, "delegation")
        await _flip(pilot)
        keys = screen_lines(made)[-1]
        assert "pgdn more" in keys, screen_text(made)
        assert keys.rstrip().endswith("esc back · ? keys"), keys
        made.screen.query_one("#recent").focus()
        await settle(pilot, 3)
        assert "pgdn" not in screen_lines(made)[-1]  # it pages the list there
        made.screen.query_one("#dturn").focus()
        await pilot.resize_terminal(120, 40)
        await settle(pilot, 8)
        assert "pgdn" not in screen_lines(made)[-1], screen_text(made)
