# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC18 (OMN-26620): the / menu has no box and no row background.

Operator 2026-12-04, with two screenshots: "this BG line bad" and, of a plain
command list with a marked row, "i want this way".

Failure modes:
  SM1  the selected row is filled with a background, or the menu is a box.
  SM2  the selected row has no marker or no accent, or another row has either.
  SM3  a long description wraps on every row, or on none of the selected one.
  SM4  more commands than fit leave no count, or draw a scrollbar.
  SM5  the selected row cannot be read on a light theme.
  SM6  the accent is a fixed colour, not the theme's.
  SM7  the menu grows past its height, or past the window.
"""

from __future__ import annotations

import re

import pytest
from textual.widgets import OptionList

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_tui import (
    ModelTuiStatus,
    OnexTui,
    apply_theme,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from tests.unit.nodes.node_onex_setup_effect.selection_screen_support import (
    MARKER,
    SIZES,
    THEMES,
    Cell,
    contrast,
    inked,
    same_colour,
    screen_cells,
    settle,
    span_of,
    text_of,
    tint,
    tinted,
)

pytestmark = [pytest.mark.unit, pytest.mark.timeout(60)]

#: The menu's height at most: two rules and ten rows.
_MAX_HEIGHT = 12
_COMMAND = re.compile(r"(?<!\S)/[a-z]+(?!\S)")
_MORE = re.compile(r"↓ (\d+) more")
_BOX = set("│╭╮╰╯┃┏┓┗┛▔▁▎▊")
_CASES = [(size, theme) for size in SIZES for theme in THEMES]


async def _ready() -> ModelTuiStatus:
    return ModelTuiStatus(model="Last-Model", models=3, delegation="hook")


async def _open(pilot, app, theme: str = "onex-dark") -> OptionList:
    await settle(pilot)
    await apply_theme(app, theme)
    await settle(pilot)
    await pilot.press("slash")
    await settle(pilot)
    return app.query_one("#palette", OptionList)


def _menu(app) -> tuple[int, int]:
    """The menu's first and last screen row, its rules included."""
    palette = app.query_one("#palette", OptionList)
    bottom = palette.region.bottom
    for more in app.query("#palette-more"):
        if more.display:
            bottom = max(bottom, more.region.bottom)
    return palette.region.y, bottom


def _rows(app) -> list[list[Cell]]:
    """The list's rows: it sits open, with no side edges (operator 2026-12-04)."""
    top, bottom = _menu(app)
    return list(screen_cells(app)[top:bottom])


def _command_rows(app) -> dict[str, int]:
    """Each command shown, by the row of the menu its name is on."""
    found: dict[str, int] = {}
    for at, row in enumerate(_rows(app)):
        match = _COMMAND.search(text_of(row))
        if match:
            found[match.group()] = at
    return found


def _selected(app) -> str:
    palette = app.query_one("#palette", OptionList)
    return f"/{palette.get_option_at_index(palette.highlighted).id}"


def _screen_background(app) -> str:
    """The background of a blank cell: the row above the prompt's text."""
    prompt = app.query_one("#promptrow")
    return screen_cells(app)[prompt.region.y - 1][0].bg


def _long_hints(monkeypatch: pytest.MonkeyPatch) -> None:
    design = tui_design()
    hints = {
        name: " ".join([f"{name} does a thing"] * 14) for name in design.palette.hints
    }
    changed = design.model_copy(
        update={"palette": design.palette.model_copy(update={"hints": hints})}
    )
    monkeypatch.setattr(cli_tui, "tui_design", lambda: changed)


@pytest.mark.parametrize(("size", "theme"), _CASES)
async def test_palette_selected_row_has_no_background(
    size: tuple[int, int], theme: str
) -> None:
    """SM1. Replaced by AC25 (D+): the selected row has the tint and no other
    row has any fill of its own."""
    app = OnexTui(load_status=_ready)
    async with app.run_test(size=size) as pilot:
        await _open(pilot, app, theme)
        for move in range(3):
            rows = _rows(app)
            shown = _command_rows(app)
            selected = _selected(app)
            assert selected in shown, (move, shown)
            others = {
                c.bg
                for name, at in shown.items()
                if name != selected
                for c in inked(rows[at])
            }
            assert len(others) == 1, others
            assert not any(same_colour(bg, tint(theme)) for bg in others), others
            assert tinted(rows[shown[selected]], theme), rows[shown[selected]]
            await pilot.press("down")
            await settle(pilot)


@pytest.mark.parametrize(("size", "theme"), _CASES)
async def test_palette_marker_and_accent_on_selected_only(
    size: tuple[int, int], theme: str
) -> None:
    """SM2. Replaced by AC25 (D+): no marker anywhere; the tint, not the accent
    text, says which row is selected."""
    app = OnexTui(load_status=_ready)
    async with app.run_test(size=size) as pilot:
        await _open(pilot, app, theme)
        await pilot.press("down")
        await settle(pilot)
        rows = _rows(app)
        selected = _selected(app)
        # Amended 2026-12-06 (OMN-26620, operator ruling: /config and /model only): the menu and every hint name /config and /model, not /providers or /models.
        assert selected == "/model"
        for name, at in _command_rows(app).items():
            line = text_of(rows[at])
            assert MARKER not in line, line
            assert tinted(rows[at], theme) is (name == selected), (name, line)
            if name == selected:
                # Amended 2026-12-06 (OMN-26620, operator ruling: /config and /model only): the command is /config or /model; /providers and /models are no longer commands.
                hint = tui_design().palette.hints["model"]
                assert hint in line, line


@pytest.mark.parametrize(("size", "theme"), _CASES)
async def test_palette_only_selected_wraps(
    size: tuple[int, int], theme: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SM3: two lines for the selected row, one cut line for every other."""
    _long_hints(monkeypatch)
    app = OnexTui(load_status=_ready)
    async with app.run_test(size=size) as pilot:
        await _open(pilot, app, theme)
        await pilot.press("down")
        await settle(pilot)
        rows = _rows(app)
        shown = _command_rows(app)
        selected = _selected(app)
        at = shown[selected]
        below = text_of(rows[at + 1])
        assert not _COMMAND.search(below), below
        assert below.strip().endswith("…"), below
        column = text_of(rows[at]).index(
            "model does"
        )  # Amended 2026-12-06 (OMN-26620, operator ruling: /config and /model only).
        assert len(below) - len(below.lstrip()) == column, (below, column)
        assert shown["/delegation"] == at + 2, shown
        for name, line_at in shown.items():
            line = text_of(rows[line_at]).rstrip()
            if name == selected:
                continue
            assert line.endswith("…"), line
            assert line.index(f"{name[1:]} does") == column, line


@pytest.mark.parametrize(("size", "theme"), _CASES)
async def test_palette_more_line_no_scrollbar(
    size: tuple[int, int], theme: str
) -> None:
    """SM4."""
    total = len(tui_design().customer_commands)
    app = OnexTui(load_status=_ready)
    async with app.run_test(size=size) as pilot:
        palette = await _open(pilot, app, theme)
        assert not palette.show_vertical_scrollbar
        assert palette.scrollbar_size_vertical == 0
        rows = _rows(app)
        said = _MORE.search(text_of(rows[-1]))  # no box edge under it
        assert said, [text_of(r) for r in rows]
        assert int(said.group(1)) == total - len(_command_rows(app))
        for _ in range(total - 1):
            await pilot.press("down")
        await settle(pilot)
        assert _selected(app) == "/quit"
        assert "/quit" in _command_rows(app)
        assert not any(_MORE.search(text_of(r)) for r in _rows(app))
        # A search that fits has no count line.
        await pilot.press("d", "o")
        await settle(pilot)
        assert not any(_MORE.search(text_of(r)) for r in _rows(app))


@pytest.mark.parametrize("theme", THEMES)
async def test_palette_selected_contrast(theme: str) -> None:
    """SM5: 4.5:1. Replaced by AC25 (D+): measured against the row's tint."""
    app = OnexTui(load_status=_ready)
    async with app.run_test(size=(140, 40)) as pilot:
        await _open(pilot, app, theme)
        rows = _rows(app)
        # Amended 2026-12-06 (OMN-26620, operator ruling: /config and /model only): the menu and every hint name /config and /model, not /providers or /models.
        row = rows[_command_rows(app)["/config"]]
        assert tinted(row, theme), text_of(row)
        bar = tui_design().selection.bar
        for cell in inked(row):
            assert cell.fg is not None
            # AC25 amended 2026-12-05: the bar is a mark, not text: 3:1 for a
            # graphical object (WCAG 1.4.11); every letter keeps 4.5:1.
            wanted = 3.0 if cell.char == bar else 4.5
            assert contrast(cell.fg, cell.bg) >= wanted, cell


async def test_palette_accent_follows_theme() -> None:
    """SM6: the same open app, one theme after the other. Replaced by AC25 (D+):
    the tint is the part drawn from the accent."""
    app = OnexTui(load_status=_ready)
    async with app.run_test(size=(140, 40)) as pilot:
        await _open(pilot, app, "onex-dark")
        seen: dict[str, set[str]] = {}
        for theme in ("onex-dark", "onex-light", "onex-dark"):
            await apply_theme(app, theme)
            await settle(pilot)
            # Amended 2026-12-06 (OMN-26620, operator ruling: /config and /model only): the menu and every hint name /config and /model, not /providers or /models.
            row = _rows(app)[_command_rows(app)["/config"]]
            # Amended 2026-12-06 (OMN-26620, operator ruling: /config and /model only): the command is /config or /model; /providers and /models are no longer commands.
            said = span_of(row, "/config")
            seen[theme] = {c.bg for c in said}
            assert tinted(said, theme), (theme, seen)
        assert seen["onex-dark"] != seen["onex-light"]


@pytest.mark.parametrize("theme", THEMES)
async def test_palette_fits_and_others_single_line(
    theme: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SM7: every one of the 17 commands, walked to, at 80x24."""
    _long_hints(monkeypatch)
    total = len(tui_design().customer_commands)
    # AC48: /metering is no longer listed; it prints the numbers.
    # Amended 2026-12-08 (OMN-25070 amendment 6, AC33): /update after /theme.
    # Amended 2026-12-24 (OMN-26620 AC220, AC226): /privacy after /settings, /feedback after /help.
    assert total == 17
    app = OnexTui(load_status=_ready)
    async with app.run_test(size=(80, 24)) as pilot:
        await _open(pilot, app, theme)
        walked: set[str] = set()
        for _ in range(total):
            top, bottom = _menu(app)
            assert bottom - top <= _MAX_HEIGHT, (top, bottom)
            assert bottom <= 24
            assert app.query_one("#promptrow").region.bottom <= top
            shown = _command_rows(app)
            selected = _selected(app)
            walked.add(selected)
            rows = _rows(app)
            # Between the rules every line is a command, the selected row's
            # second line, or the count.
            body = [text_of(r) for r in rows[1:-1]]
            other = [
                line
                for line in body
                if line.strip() and not _COMMAND.search(line) and not _MORE.search(line)
            ]
            assert len(other) == 1, (selected, body)
            assert body.index(other[0]) == shown[selected], (selected, body)
            await pilot.press("down")
            await settle(pilot)
        assert len(walked) == total, walked
