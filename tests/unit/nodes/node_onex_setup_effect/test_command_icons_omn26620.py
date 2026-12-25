# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC19 (OMN-26620): every customer command has its own one-cell icon.

Operator 2026-12-04: "add icons to all commands logically and unique".

Failure modes:
  CI1  a command has no icon in one of the three modes.
  CI2  two commands share an icon in a mode.
  CI3  a plain or ASCII icon is not one cell wide.
  CI4  a wide glyph shifts a /name out of its column.
"""

from __future__ import annotations

import pytest
from rich.cells import cell_len
from textual.widgets import OptionList

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_tui import ModelTuiStatus, OnexTui
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from tests.unit.nodes.node_onex_setup_effect.selection_screen_support import settle

pytestmark = [pytest.mark.unit, pytest.mark.timeout(60)]

#: mode -> the field of an icon that mode shows.
_MODES = {"plain": "fallback", "nerd": "nerd", "ascii": "ascii"}

#: The approved set: command -> (plain, Nerd, ASCII).
_SET = {
    # Amended 2026-12-06 (OMN-26620 Amendment 23, item 23): the icons follow the commands' new names (AC135).
    # Amended 2026-12-06 (OMN-26620 Amendment 23, item 7): symbols with a colour-emoji form became plain shapes (≡ → ←).
    # Amended 2026-12-06 (OMN-26620, operator ruling: /config and /model only): the menu names /config and /model, not /providers or /models.
    # Amended 2026-12-06 (OMN-26620, screen review R1-08): each command wears its tab's icon.
    "config": ("≡", "", "="),
    "model": ("⬡", "", "#"),
    "delegation": ("━●", "", "-o"),
    "dashboard": ("▦", "", "b"),
    "docker": ("◫", "", "k"),
    "doctor": ("✚", "", "+"),
    # AC48: /metering is no longer listed; it prints the numbers.
    "resume": ("↺", "\uf1da", "r"),  # AC32
    "settings": ("≣", "", "s"),
    "privacy": ("▣", "\uf023", "p"),  # AC220
    "theme": ("◐", "", "t"),
    # Amended 2026-12-08 (OMN-25070 amendment 6, AC33): /update after /theme.
    "update": ("↓", "\uf019", "u"),
    "login": ("→", "", ">"),
    "logout": ("←", "", "<"),
    "clear": ("⌫", "", "-"),
    "help": ("?", "", "?"),
    "feedback": ("✎", "\uf075", "f"),  # AC226
    "quit": ("✕", "", "x"),
}


def _names() -> list[str]:
    return [path[0] for path in tui_design().customer_commands]


def _icons(field: str) -> dict[str, str]:
    glyphs = tui_design().icons.glyphs
    return {
        name: getattr(glyphs[f"cmd_{name}"], field)
        for name in _names()
        if f"cmd_{name}" in glyphs
    }


@pytest.mark.parametrize("mode", _MODES)
def test_every_customer_command_has_icon_in_each_mode(mode: str) -> None:
    """CI1."""
    names = _names()
    # AC48: /metering is no longer listed; it prints the numbers.
    # Amended 2026-12-08 (OMN-25070 amendment 6, AC33): /update after /theme.
    # Amended 2026-12-24 (OMN-26620 AC220, AC226): /privacy after /settings, /feedback after /help.
    assert len(names) == 17
    icons = _icons(_MODES[mode])
    assert set(icons) == set(names), set(names) - set(icons)
    column = list(_MODES).index(mode)
    assert icons == {name: forms[column] for name, forms in _SET.items()}


@pytest.mark.parametrize("mode", _MODES)
def test_icons_unique_per_mode(mode: str) -> None:
    """CI2: every command's icon, and no two the same."""
    icons = _icons(_MODES[mode])
    assert len(set(icons.values())) == len(_names()), icons


@pytest.mark.parametrize("mode", ["plain", "ascii"])
def test_icons_one_cell_wide(mode: str) -> None:
    """CI3."""
    icons = _icons(_MODES[mode])
    assert len(icons) == len(_names()), icons
    # Amended 2026-12-06 (OMN-26620, screen review R1-08): the delegation tab's icon is two cells; the column holds it.
    wide = {
        name: glyph
        for name, glyph in icons.items()
        if cell_len(glyph) != (2 if name == "delegation" else 1)
    }
    assert not wide, wide


async def _ready() -> ModelTuiStatus:
    return ModelTuiStatus(model="Last-Model", models=3, delegation="hook")


@pytest.mark.parametrize("size", [(80, 24), (140, 40)])
@pytest.mark.parametrize("mode", _MODES)
async def test_palette_names_aligned(
    mode: str, size: tuple[int, int], monkeypatch: pytest.MonkeyPatch
) -> None:
    """CI4: all 17 /names start in one cell column, each after its own icon."""
    design = tui_design()
    switched = design.model_copy(
        update={"icons": design.icons.model_copy(update={"mode": mode})}
    )
    monkeypatch.setattr(cli_tui, "tui_design", lambda: switched)
    app = OnexTui(load_status=_ready)
    async with app.run_test(size=size) as pilot:
        await settle(pilot)
        await pilot.press("slash")
        await settle(pilot)
        palette = app.query_one("#palette", OptionList)
        # AC48: /metering is no longer listed; it prints the numbers.
        # Amended 2026-12-08 (OMN-25070 amendment 6, AC33): /update after /theme.
        # Amended 2026-12-24 (OMN-26620 AC220, AC226): /privacy after /settings, /feedback after /help.
        assert palette.option_count == 17
        columns: dict[str, int] = {}
        for at in range(palette.option_count):
            option = palette.get_option_at_index(at)
            line = str(option.prompt).split("\n")[0]
            before = line[: line.index(f"/{option.id}")]
            columns[str(option.id)] = cell_len(before)
            glyph = _icons(_MODES[mode]).get(str(option.id))
            assert glyph, option.id
            assert glyph in before, (option.id, line)
        assert len(set(columns.values())) == 1, columns
