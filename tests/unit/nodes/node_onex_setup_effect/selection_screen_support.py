# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read what a headless TUI actually draws, cell by cell (OMN-26620 AC18-AC21).

A colour or background is only proved by the composed screen, so these helpers
read the compositor's strips and never a widget's own idea of its style.
"""

from __future__ import annotations

from dataclasses import dataclass

from rich.cells import cell_len
from textual.app import App
from textual.color import Color
from textual.pilot import Pilot

from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
    ModelTuiTheme,
    tui_design,
)

#: The marker every selected row starts with.
MARKER = "\u276f"
SIZES = [(80, 24), (140, 40)]
THEMES = ["onex-dark", "onex-light"]
#: The background of a cell the terminal paints itself.
TERMINAL = "terminal"


@dataclass(frozen=True)
class Cell:
    char: str
    fg: str | None
    bg: str


def _hex(color: object) -> str | None:
    if color is None or getattr(color, "is_default", False):
        return None
    triplet = getattr(color, "triplet", None) or color.get_truecolor()
    return str(triplet.hex).lower()


def screen_cells(app: App[int]) -> list[list[Cell]]:
    """Every cell of the screen on top, one list per row."""
    rows: list[list[Cell]] = []
    for strip in app.screen._compositor.render_strips():
        row: list[Cell] = []
        for segment in strip:
            style = segment.style
            fg = _hex(style.color) if style else None
            bg = (_hex(style.bgcolor) if style else None) or TERMINAL
            if style and style.reverse:
                fg, bg = bg, fg or TERMINAL
            for char in segment.text:
                row.append(Cell(char, fg, bg))
                row.extend(Cell("", fg, bg) for _ in range(cell_len(char) - 1))
        rows.append(row)
    return rows


def text_of(cells: list[Cell]) -> str:
    return "".join(c.char for c in cells)


def lines_of(app: App[int], widget: object) -> list[list[Cell]]:
    """The screen rows ``widget`` covers, cut to its columns."""
    region = widget.region
    rows = screen_cells(app)
    return [rows[y][region.x : region.right] for y in range(region.y, region.bottom)]


def inked(cells: list[Cell]) -> list[Cell]:
    return [c for c in cells if c.char.strip()]


def span_of(cells: list[Cell], words: str) -> list[Cell]:
    """The cells that show ``words`` in this row."""
    at = text_of(cells).find(words)
    assert at >= 0, (words, text_of(cells))
    return cells[at : at + len(words)]


def tokens(theme: str) -> ModelTuiTheme:
    design = tui_design()
    return design.theme if theme == design.theme.name else design.themes[theme]


def token(theme: str, name: str) -> str:
    return Color.parse(str(getattr(tokens(theme), name))).hex6.lower()


def same_colour(drawn: str | None, wanted: str) -> bool:
    """Textual rounds a theme colour on its way to the screen: one step a channel."""
    if drawn is None or not drawn.startswith("#"):
        return False  # nothing painted: the terminal's own colour shows
    return all(
        abs(int(drawn[i : i + 2], 16) - int(wanted[i : i + 2], 16)) <= 1
        for i in (1, 3, 5)
    )


def all_in(cells: list[Cell], wanted: str) -> bool:
    """Whether every inked cell is drawn in ``wanted``."""
    shown = inked(cells)
    return bool(shown) and all(same_colour(c.fg, wanted) for c in shown)


def contrast(one: str, other: str) -> float:
    """The WCAG contrast ratio of two #rrggbb colours."""

    def luminance(value: str) -> float:
        parts = [int(value[i : i + 2], 16) / 255 for i in (1, 3, 5)]
        r, g, b = (
            p / 12.92 if p <= 0.04045 else ((p + 0.055) / 1.055) ** 2.4 for p in parts
        )
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    high, low = sorted((luminance(one), luminance(other)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def tint(theme: str) -> str:
    """AC25's selected row: the accent at the design's share over the surface,
    or the tint a theme declares for it (onex-light, 2026-12-05)."""
    declared = tokens(theme).select_tint
    if declared:
        return Color.parse(declared).hex6.lower()
    share = tui_design().selection.tint
    accent, surface = token(theme, "accent"), token(theme, "surface")
    mixed = (
        round(
            int(accent[i : i + 2], 16) * share
            + int(surface[i : i + 2], 16) * (1 - share)
        )
        for i in (1, 3, 5)
    )
    return "#" + "".join(f"{value:02x}" for value in mixed)


def tinted(cells: list[Cell], theme: str) -> bool:
    """Whether every inked cell sits on the tint."""
    shown = inked(cells)
    return bool(shown) and all(
        c.bg != TERMINAL and same_colour(c.bg, tint(theme)) for c in shown
    )


async def settle(pilot: Pilot[int], times: int = 6) -> None:
    for _ in range(times):
        await pilot.pause()
