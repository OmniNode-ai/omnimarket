# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620, operator design 2026-12-06: the welcome's setup cards, the How it
works flow and the tab icons.

Failure modes this catches:
  WC1  a setup card is missing, or the four do not sit in one row at 120x40
       (two rows of two at 100x30, four lines in a smaller window, AC217).
  WC2  a card names the wrong command: /config, /model, /delegation, "code as usual".
  WC3  /models or /providers shows on the welcome (operator ruling 2026-12-06).
  WC4  a state mark does not follow the setup: provider, model, delegation; a
       mark on the last card; the toggle icon not following delegation.
  WC5  in a small window a card's box or a word is cut, the screen scrolls, or
       the prompt is pushed off screen.
  WC6  yellow is drawn anywhere on the welcome but the Faster results card.
  WC7  a tab has no icon, its name is not bold, or the tab row does not fit at
       80 columns.
  WC8  a card or an outcome is not drawn in its colour.
  WC9  the welcome says ONEX instead of onex; the full flow is missing at
       120x40, or not one line at 80x24.
  WC10 Nerd Font mode keeps the plain glyphs.
Operator review 2026-12-06 (items E1 to E7):
  E1   the cards differ in layout (a missing gap after an icon, titles or
       second lines in different columns), or the spare rows pool under How
       it works.
  E2   card 2 says not done while models are set up but none is picked (Auto).
  E3   Faster results keeps the glyph that draws as a squiggle.
  E4   the moving dot never sits on the junction, or the still dot is off it.
  E6   two setup cards share a colour, a card is the muted grey, or a title
       is not in its card's colour.
  E7   the open tab paints a fill behind its name.
"""

from __future__ import annotations

import re
from typing import Any

import pytest
from rich.cells import cell_len

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_state_names import DelegationState
from omnimarket.nodes.node_onex_setup_effect.cli_tui import ModelTuiStatus, OnexTui
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from tests.unit.nodes.node_onex_setup_effect import dplus_support as sup
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    command,
    offline,
    one,
    screen_lines,
    start,
)
from tests.unit.nodes.node_onex_setup_effect.selection_screen_support import (
    Cell,
    contrast,
    screen_cells,
    token,
)

__all__ = ["offline"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

QWEN = "Qwen3.8-27B"
CARD_ROLES = ("primary", "secondary", "success", "violet")
THEMES = ("onex-dark", "onex-light")
CARDS = (
    ("①", "≡", "Add provider", "/config"),
    ("②", "⬡", "Choose models", "/model"),
    ("③", "━●", "Turn on delegation", "/delegation"),
    ("④", "✳", "Use Claude Code", "code as usual"),
)
TITLES = tuple(card[2] for card in CARDS)
COMPACT = "your task → onex → lower cost · faster · right model"
OUTCOMES = ("Lower cost", "Faster results", "Right model")


def _home(
    models: int = 2, model: str | None = QWEN, delegation: DelegationState = "hook"
) -> OnexTui:
    async def status() -> ModelTuiStatus:
        return ModelTuiStatus(
            model=model,
            models=models,
            delegation=delegation,
            hooks={"prompt_hook": "installed"} if delegation == "hook" else {},
            signed_in=True,
            account="sample.person@example.test",
        )

    async def load_usage() -> Any:
        return sup.no_usage()

    return OnexTui(
        root=sup._root, runner=sup.Backend(), load_status=status, load_usage=load_usage
    )


async def _seen(
    size: tuple[int, int], theme: str = "onex-dark", **state: Any
) -> dict[str, Any]:
    """What the welcome draws at ``size``, read while the app runs."""
    the_app = _home(**state)
    async with the_app.run_test(size=size) as pilot:
        await start(pilot, theme)
        prompt = one(the_app, "#prompt")
        regions = {
            name: (w.region if w.display else None)
            for name in ("#welcome", "#guide-compact", "#guide", "#diagram")
            for w in [one(the_app, name)]
        }
        return {
            "lines": [line.rstrip() for line in screen_lines(the_app)],
            "cells": screen_cells(the_app),
            "prompt": prompt.region if prompt.display else None,
            "regions": regions,
            "scrolls": bool(the_app.screen.scroll_offset.y)
            or the_app.screen.max_scroll_y > 0,
        }


def _find(lines: list[str], words: str) -> tuple[int, int]:
    for y, line in enumerate(lines):
        if words in line:
            return y, line.index(words)
    raise AssertionError(f"{words!r} is not on screen:\n" + "\n".join(lines))


def _card(lines: list[str], title: str) -> list[str]:
    """The four lines of the rounded box that holds ``title``."""
    y, x = _find(lines, title)
    row = lines[y]
    left = row.rindex("│", 0, x)
    right = row.index("│", x)
    box = [line[left : right + 1] for line in lines[y - 1 : y + 3]]
    assert box[0].startswith("╭"), box
    assert box[0].endswith("╮"), box
    assert box[3].startswith("╰"), box
    assert box[3].endswith("╯"), box
    return box


# WC1 ------------------------------------------------------------------------


async def test_four_cards_sit_in_one_row_at_120x40() -> None:
    seen = await _seen((120, 40))
    lines = seen["lines"]
    y, _ = _find(lines, "Add provider")
    row = lines[y]
    at = [row.index(title) for title in TITLES]
    assert at == sorted(at), row
    for number, icon, _title, _ in CARDS:
        assert number in row, (number, row)
        assert icon in row, (icon, row)
    assert row.count("→") == 3, row
    rule, _ = _find(lines, "Setup guide")
    assert rule == y - 2, (rule, y)
    assert "─" in lines[rule], lines[rule]


# Amended 2026-12-24 (OMN-26620 AC217): 80x24 has the big logo and a line a card.
async def test_two_rows_of_two_cards_at_100x30() -> None:
    seen = await _seen((100, 30))
    lines = seen["lines"]
    first, _ = _find(lines, "Add provider")
    second, _ = _find(lines, "Turn on delegation")
    assert "Choose models" in lines[first], lines[first]
    assert "Use Claude Code" in lines[second], lines[second]
    assert second == first + 4, (first, second)


# WC2, WC3 -------------------------------------------------------------------


@pytest.mark.parametrize("size", [(120, 40), (100, 30)])
async def test_each_card_names_its_command(size: tuple[int, int]) -> None:
    lines = (await _seen(size))["lines"]
    for number, icon, title, words in CARDS:
        box = _card(lines, title)
        assert number in box[1], box
        assert icon in box[1], box
        assert words in box[2], (title, box)


@pytest.mark.parametrize("size", [(120, 40), (100, 34), (80, 24)])
async def test_no_plural_command_on_the_welcome(size: tuple[int, int]) -> None:
    text = "\n".join((await _seen(size))["lines"])
    assert "/models" not in text, text
    assert "/providers" not in text, text


# WC4 ------------------------------------------------------------------------

STATES = (
    ({"models": 0, "model": None, "delegation": "off"}, "○○○"),
    # E2: Auto with models set up is a model chosen, as the status bar counts it.
    ({"models": 2, "model": None, "delegation": "off"}, "✓✓○"),
    ({"models": 2, "model": QWEN, "delegation": "off"}, "✓✓○"),
    ({"models": 2, "model": QWEN, "delegation": "hook"}, "✓✓✓"),
)


@pytest.mark.parametrize(("state", "marks"), STATES)
async def test_each_cards_mark_follows_the_setup(
    state: dict[str, Any], marks: str
) -> None:
    lines = (await _seen((120, 40), **state))["lines"]
    for (_, _, title, words), mark in zip(CARDS, marks, strict=False):
        box = _card(lines, title)
        assert f"{words}  {mark}" in box[2], (title, mark, box)
        other = "○" if mark == "✓" else "✓"
        assert other not in box[2], box
    last = _card(lines, "Use Claude Code")
    assert "✓" not in last[2], last
    assert "○" not in last[2], last
    toggle = _card(lines, "Turn on delegation")[1]
    on = state["delegation"] == "hook"
    assert ("━●" if on else "●━") in toggle, toggle


# WC5 ------------------------------------------------------------------------


@pytest.mark.parametrize("size", [(80, 24), (90, 28), (100, 34), (120, 34), (120, 40)])
async def test_nothing_overflows_and_the_prompt_stays(size: tuple[int, int]) -> None:
    seen = await _seen(size, models=0, model=None, delegation="off")
    lines = seen["lines"]
    assert seen["prompt"] is not None, seen
    assert seen["prompt"].bottom <= size[1], seen
    assert not seen["scrolls"], "\n".join(lines)
    for name, region in seen["regions"].items():
        if region is not None:
            assert region.y >= 0, (name, region)
            assert region.bottom <= seen["prompt"].y, (name, region)
            assert region.right <= size[0], (name, region)
    for number, icon, title, words in CARDS:
        if size[1] >= 30:
            _card(lines, title)  # every box whole, every title whole
        else:  # AC217: a line each
            y, _ = _find(lines, title)
            icon = "●━" if title == "Turn on delegation" else icon  # it is off
            assert lines[y].split() == [
                number,
                icon,
                *title.split(),
                *words.split(),
            ] + (["○"] if "/" in words else []), lines[y]


@pytest.mark.parametrize("size", [(80, 24), (90, 28)])
async def test_the_flow_is_one_line_in_a_small_window(size: tuple[int, int]) -> None:
    lines = (await _seen(size))["lines"]
    y, _ = _find(lines, COMPACT)
    # Amended 2026-12-24 (OMN-26620 AC217): at 80x24 the line has no rows for its rule.
    assert ("How it works" in lines[y - 1]) is (size[1] > 24), lines[y - 1]


# WC6, WC8 -------------------------------------------------------------------


def _inside(seen: dict[str, Any]) -> list[tuple[int, int, Cell]]:
    """Every inked cell of the welcome's guide and flow."""
    found = []
    for region in seen["regions"].values():
        if region is None:
            continue
        for y in range(region.y, region.bottom):
            for x in range(region.x, region.right):
                cell = seen["cells"][y][x]
                if cell.char.strip():
                    found.append((y, x, cell))
    return found


def _colour_of(seen: dict[str, Any], y: int, x: int) -> str | None:
    return seen["cells"][y][x].fg


def _same(drawn: str | None, wanted: str) -> bool:
    if drawn is None:
        return False
    return all(
        abs(int(drawn[i : i + 2], 16) - int(wanted[i : i + 2], 16)) <= 1
        for i in (1, 3, 5)
    )


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("size", [(120, 40), (80, 24)])
async def test_yellow_is_only_the_faster_results_card(
    size: tuple[int, int], theme: str
) -> None:
    seen = await _seen(size, theme)
    lines = seen["lines"]
    # Amended 2026-12-06 (OMN-26620, screen review R1-01): the card's yellow is the faster role; warning is orange.
    yellow = token(theme, "faster")
    drawn = [(y, x) for y, x, c in _inside(seen) if _same(c.fg, yellow)]
    assert drawn, "the Faster results card is not yellow"
    if size == (120, 40):
        y, x = _find(lines, "Faster results")
        left = lines[y].rindex("│", 0, x)
        right = lines[y].index("│", x)
        allowed = {(r, c) for r in (y - 1, y, y + 1) for c in range(left, right + 1)}
        allowed -= {(y, c) for c in range(x, x + len("Faster results"))}
    else:
        y, x = _find(lines, COMPACT)
        at = x + COMPACT.index("faster")
        allowed = {(y, c) for c in range(at, at + len("faster"))}
    stray = [(y, x, lines[y][x]) for y, x in drawn if (y, x) not in allowed]
    assert not stray, stray


@pytest.mark.parametrize("theme", THEMES)
async def test_each_card_and_outcome_is_drawn_in_its_colour(theme: str) -> None:
    seen = await _seen((120, 40), theme)
    lines = seen["lines"]
    wanted = {
        "Add provider": "primary",
        "Choose models": "secondary",
        "Turn on delegation": "success",
        "Use Claude Code": "violet",
        "Lower cost": "success",
        # Amended 2026-12-06 (OMN-26620, screen review R1-01): the faster role is the one yellow.
        "Faster results": "faster",
        "Right model": "violet",
        "Smart routing": "primary",
    }
    for title, role in wanted.items():
        y, x = _find(lines, title)
        corner_y = y - (2 if title == "Smart routing" else 1)
        left = max(lines[corner_y].rfind(ch, 0, x + 1) for ch in ("╭", "┏"))
        assert left >= 0, (title, lines[corner_y])
        assert _same(_colour_of(seen, corner_y, left), token(theme, role)), (
            title,
            role,
            seen["cells"][corner_y][left],
        )
    y, x = _find(lines, "✳")
    assert _same(_colour_of(seen, y, x), token(theme, "violet")), seen["cells"][y][x]


@pytest.mark.parametrize("theme", THEMES)
def test_the_new_colours_read_on_their_ground(theme: str) -> None:
    ground = token(theme, "background")
    for role in ("violet", "secondary", "warning", "faster"):
        assert contrast(token(theme, role), ground) >= 3.0, (theme, role)


# WC7 ------------------------------------------------------------------------

TAB_ICONS = (
    ("config", "≡", "Providers"),
    ("model", "⬡", "Models"),
    ("delegation", "━●", "Delegation"),
    ("dashboard", "▦", "Dashboard"),
    ("docker", "◫", "Docker"),
)


@pytest.mark.parametrize("size", [(140, 40), (80, 24)])
async def test_every_tab_has_its_icon_and_a_bold_name(size: tuple[int, int]) -> None:
    the_app = _home()
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "model")
        names = screen_lines(the_app)[1]
        bold: set[str] = set()
        for strip in the_app.screen._compositor.render_strips()[1:2]:
            for segment in strip:
                if segment.style is not None and segment.style.bold:
                    bold.update(segment.text.split())
        # Amended 2026-12-06 (OMN-26620, operator screenshot: W7): at 80 columns the padding inside a tab goes before the icon field or the account's dot does.
        pad = "  " if size[0] >= 140 else ""
        for _key, icon, word in TAB_ICONS:
            # Amended 2026-12-06 (OMN-26620, operator screenshot: W7): the icon sits in a two-cell field, one space follows it.
            field = icon + " " * (2 - cell_len(icon))
            assert f"│{pad}{field} {word}{pad}│" in names, (pad, icon, word, names)
            assert word in bold, (word, bold)
        assert len(names.rstrip()) <= size[0]


# WC9 ------------------------------------------------------------------------


async def test_the_full_flow_at_120x40_says_onex() -> None:
    seen = await _seen((120, 40))
    lines = seen["lines"]
    region = seen["regions"]["#diagram"]
    assert region is not None
    drawn = "\n".join(lines[region.y : region.bottom])
    assert "ONEX" not in drawn, drawn
    for words in ("onex", "Smart routing", "cost · speed · fit"):
        assert words in drawn, (words, drawn)
    rows = [_find(lines, outcome)[0] for outcome in OUTCOMES]
    assert rows == [rows[0], rows[0] + 3, rows[0] + 6], rows
    for branch, row in zip("╭┼╰", rows, strict=True):
        # The moving dot can stand on any part of the line.
        assert re.search(f"[{branch}●][─●][─●]→", lines[row]), (branch, lines[row])
    task, _ = _find(lines, "Your task")
    assert task == rows[1], (task, rows)
    assert "▸_" in lines[task]


# WC10 -----------------------------------------------------------------------


def test_nerd_mode_draws_the_nerd_glyphs(monkeypatch: pytest.MonkeyPatch) -> None:
    from omnimarket.nodes.node_onex_setup_effect import cli_welcome_cards as cards

    design = tui_design()
    nerd = design.model_copy(
        update={"icons": design.icons.model_copy(update={"mode": "nerd"})}
    )
    monkeypatch.setattr(cards, "tui_design", lambda: nerd)
    status = ModelTuiStatus(model=QWEN, models=2, delegation="hook")
    drawn = cards.setup_cards(status, 120).plain
    for name in ("step_config", "step_model", "step_delegation", "step_claude"):
        spec = design.icons.glyphs[name]
        assert spec.nerd in drawn, name
        assert spec.fallback not in drawn, name
    flow = cards.flow_diagram(nerd, 0).plain
    for name in ("flow_task", "flow_cost", "flow_speed", "flow_model"):
        assert design.icons.glyphs[name].nerd in flow, name


def test_the_new_module_holds_no_literal() -> None:
    from pathlib import Path

    source = Path(cli_tui.__file__).with_name("cli_welcome_cards.py").read_text()
    assert cli_tui.literal_scan(source) == []


# E1 -------------------------------------------------------------------------


async def test_e1_every_card_has_one_layout() -> None:
    lines = (await _seen((120, 40), models=0, model=None, delegation="off"))["lines"]
    titles, seconds = set(), set()
    for number, icon, title, _ in CARDS:
        box = _card(lines, title)
        shown = "●━" if icon == "━●" else icon  # delegation is off here
        assert box[1].startswith(f"│ {number} {shown}"), box
        at = box[1].index(title)
        assert box[1][at - 2 : at] == "  ", box
        titles.add(at)
        seconds.add(len(box[2]) - len(box[2][1:].lstrip()))
    assert len(titles) == 1, titles
    assert seconds == titles, (seconds, titles)


async def test_e1_the_spare_rows_are_spread() -> None:
    seen = await _seen((120, 40))
    lines = seen["lines"]
    subline, _ = _find(lines, "The right intelligence")
    rule, _ = _find(lines, "Setup guide")
    above = rule - subline - 1
    region = seen["regions"]["#diagram"]
    box_top = seen["prompt"].y - 1
    below = sum(1 for line in lines[region.bottom : box_top] if not line.strip())
    assert above >= 2, above
    assert below <= above + 2, (above, below, "\n".join(lines))


# E3, E4 ---------------------------------------------------------------------


async def test_e3_faster_results_draws_the_lightning() -> None:
    lines = (await _seen((120, 40)))["lines"]
    y, _ = _find(lines, "Faster results")
    assert "↯" in lines[y], lines[y]
    assert "ϟ" not in "\n".join(lines)


def test_e4_the_dot_sits_on_the_junction() -> None:
    from omnimarket.nodes.node_onex_setup_effect import cli_welcome_cards as cards

    design = tui_design()
    rows = cards.flow_diagram(design, 0).plain.split("\n")
    y = next(i for i, row in enumerate(rows) if "┼" in row)
    x = rows[y].index("┼")
    frames = [cards.flow_diagram(design, tick).plain.split("\n") for tick in range(60)]
    assert any(frame[y][x] == "●" for frame in frames), "the dot skips the junction"
    still = design.welcome.diagram.model_copy(update={"pulse": False})
    shown = design.model_copy(
        update={"welcome": design.welcome.model_copy(update={"diagram": still})}
    )
    assert cards.flow_diagram(shown, 0).plain.split("\n")[y][x] == "●"


# E6, E7 ---------------------------------------------------------------------


@pytest.mark.parametrize("theme", THEMES)
async def test_e6_each_card_has_its_own_colour(theme: str) -> None:
    seen = await _seen((120, 40), theme)
    lines = seen["lines"]
    borders = []
    for (_, _, title, _), role in zip(CARDS, CARD_ROLES, strict=True):
        y, x = _find(lines, title)
        left = lines[y].rindex("│", 0, x)
        border = _colour_of(seen, y, left)
        borders.append(border)
        assert _same(border, token(theme, role)), (title, role, border)
        assert not _same(border, token(theme, "muted")), title
        assert not _same(border, token(theme, "border")), title
        for at in range(x, x + len(title)):
            if lines[y][at].strip():
                assert _same(_colour_of(seen, y, at), token(theme, role)), title
        assert contrast(token(theme, role), token(theme, "background")) >= 3.0
    assert len(set(borders)) == 4, borders


@pytest.mark.parametrize("theme", THEMES)
async def test_e7_the_open_tab_paints_no_fill(theme: str) -> None:
    the_app = _home()
    async with the_app.run_test(size=(140, 40)) as pilot:
        await start(pilot, theme)
        await command(pilot, "delegation")
        cells = screen_cells(the_app)
        row = cells[1]
        text = "".join(c.char for c in row)
        at = text.index("Delegation")
        edge = text.rindex("│", 0, at)
        page = row[edge - 1].bg
        for cell in row[edge + 1 : at + len("Delegation")]:
            assert cell.bg == page, (theme, cell, page)
