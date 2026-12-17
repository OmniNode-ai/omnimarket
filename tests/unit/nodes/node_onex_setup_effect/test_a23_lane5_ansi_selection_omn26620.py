# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23, item 43 (AC155): the ANSI themes mark the selected
row by reverse video, not by a fill of onex-dark's, and the row reads on a
light terminal and on a dark one.

Failure modes:
  A43a  ansi-light paints onex-dark's navy tint (#18293e) behind the terminal's
        own dark text on the selected row (measured 1.43:1).
  A43b  the open tab is filled with onex-dark's #253346 in an ANSI theme.
  A43c  the selected row is not marked at all once the tint is gone.
  A43d  the onex themes lose their tint (the change leaks out of ANSI).
"""

from __future__ import annotations

import pytest
from rich.color import Color as RichColor
from rich.color import ColorType
from rich.segment import Segment
from textual.color import Color

from omnimarket.nodes.node_onex_setup_effect.cli_theme import contrast
from omnimarket.nodes.node_onex_setup_effect.cli_tui import OnexTui
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    app,
    command,
    offline,
    start,
)

__all__ = ["offline"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

#: A light terminal and a dark one: (its text, its ground).
TERMINALS = {
    "light": (Color(0, 0, 0), Color(255, 255, 255)),
    "dark": (Color(255, 255, 255), Color(0, 0, 0)),
}
_MARKS = set("─│╭╮╰╯▌▍█▀▄▆▁▂▃▅▇ ")


def _seen(segment: Segment, terminal: str) -> tuple[Color, Color]:
    """The colours a terminal draws ``segment`` in: its default colours where
    the segment keeps the terminal's, swapped where it is reverse video."""
    ink, ground = TERMINALS[terminal]

    def resolve(colour: RichColor | None, default: Color) -> Color:
        if colour is None or colour.type is ColorType.DEFAULT:
            return default
        t = colour.get_truecolor()
        return Color(t.red, t.green, t.blue)

    style = segment.style
    fg = resolve(style.color if style else None, ink)
    bg = resolve(style.bgcolor if style else None, ground)
    if style and style.reverse:
        fg, bg = bg, fg
    return fg, bg


def test_the_reading_catches_the_old_tint() -> None:
    """Positive control: the old fill behind a light terminal's text fails."""
    from rich.style import Style

    old = Segment("Local-8-27B", Style.parse("bold on #18293e"))
    fg, bg = _seen(old, "light")
    assert contrast(fg, bg) < 4.5
    new = Segment("Local-8-27B", Style.parse("bold reverse"))
    for terminal in TERMINALS:
        assert contrast(*_seen(new, terminal)) >= 4.5


def _selected_row(the_app: OnexTui) -> tuple[int, list[Segment]]:
    strips = the_app.screen._compositor.render_strips()
    for y, strip in enumerate(strips):
        text = "".join(s.text for s in strip)
        if "▌" in text and y > 3:
            return y, list(strip)
    raise AssertionError("no selected row on the screen")


@pytest.mark.parametrize("theme", ["ansi-light", "ansi-dark"])
@pytest.mark.parametrize("page", ["model", "config", "theme"])
@pytest.mark.parametrize("size", [(80, 24), (120, 34)])
async def test_ansi_selected_row_is_reverse_video(
    theme: str, page: str, size: tuple[int, int]
) -> None:
    """A43a, A43c."""
    the_app = app()
    async with the_app.run_test(size=size) as pilot:
        await start(pilot, theme)
        await command(pilot, page)
        if page == "theme":  # the list previews: keep the ANSI theme on screen
            the_app.theme = theme
            await pilot.pause()
        y, row = _selected_row(the_app)
        bar_at = "".join(s.text for s in row).index("▌")
        words = [s for s in row if s.text.strip() and not set(s.text) <= _MARKS]
        assert words, row
        inside = [s for s in words if s.style and s.style.reverse]
        assert inside, f"row {y} is not reverse video: {row}"
        for segment in row:
            bg = segment.style.bgcolor if segment.style else None
            assert bg is None or bg.type is not ColorType.TRUECOLOR, (y, segment)
        for terminal in TERMINALS:
            for segment in inside:
                ratio = contrast(*_seen(segment, terminal))
                assert ratio >= 4.5, (terminal, segment, round(ratio, 2))
        assert bar_at >= 0


@pytest.mark.parametrize("theme", ["ansi-light", "ansi-dark"])
async def test_ansi_open_tab_has_no_fill_of_ours(theme: str) -> None:
    """A43b."""
    the_app = app()
    async with the_app.run_test(size=(120, 34)) as pilot:
        await start(pilot, theme)
        await command(pilot, "model")
        strip = the_app.screen._compositor.render_strips()[1]
        for segment in strip:
            bg = segment.style.bgcolor if segment.style else None
            assert bg is None or bg.type is not ColorType.TRUECOLOR, segment


@pytest.mark.parametrize("theme", ["onex-dark", "onex-light"])
async def test_onex_themes_keep_their_tint(theme: str) -> None:
    """A43d."""
    the_app = app()
    async with the_app.run_test(size=(120, 34)) as pilot:
        await start(pilot, theme)
        await command(pilot, "model")
        _, row = _selected_row(the_app)
        tinted = [
            s
            for s in row
            if s.text.strip()
            and s.style
            and s.style.bgcolor
            and s.style.bgcolor.type is ColorType.TRUECOLOR
            and not s.style.reverse
        ]
        assert tinted, row
