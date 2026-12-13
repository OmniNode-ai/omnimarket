# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23, item 44 (AC156): the Theme page lists onex's own
themes first, then the terminal's, then the others A-Z; it previews real rows;
and lines already written are drawn again in a newly chosen theme.

Failure modes:
  T44a  onex-dark is 14th of 23, among Textual's themes, A-Z.
  T44b  the preview is colour swatches only: no row as the pages draw it.
  T44c  after dark -> light, earlier lines keep dark-theme colours on the
        white page (the first-launch tip measured 2.59:1).
"""

from __future__ import annotations

import pytest
from textual.color import Color

from omnimarket.nodes.node_onex_setup_effect.cli_theme import colours_for, contrast
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    app,
    command,
    offline,
    one,
    settle,
    start,
    text_in,
)

__all__ = ["offline"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

_MARKS = set("─│╭╮╰╯▌▍█▀▄▆▁▂▃▅▇ ")


@pytest.mark.parametrize("size", [(80, 24), (120, 34)])
async def test_onex_themes_come_first_then_terminal_then_others(
    size: tuple[int, int],
) -> None:
    """T44a."""
    words = tui_design().words
    the_app = app()
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "theme")
        listed = one(the_app, "#tlist")
        ids = [listed.get_option_at_index(i).id for i in range(listed.option_count)]
        names = [name for name in ids if name]
        assert names[:2] == ["onex-dark", "onex-light"], names
        ansi = [n for n in names if n.startswith("ansi-")]
        assert ansi
        assert names[2 : 2 + len(ansi)] == sorted(ansi), names
        rest = names[2 + len(ansi) :]
        assert rest == sorted(rest), names
        assert "onex-dark" not in rest, names
        headings = [
            str(listed.get_option_at_index(i).prompt).strip()
            for i, name in enumerate(ids)
            if not name
        ]
        assert headings == [
            words["themes_group_onex"],
            words["themes_group_terminal"],
            words["themes_group_others"],
        ], headings
        shown = text_in(the_app, listed)
        assert words["themes_group_onex"] in shown, shown
        # The open theme is the highlighted row, in sight.
        assert listed.get_option_at_index(listed.highlighted).id == "onex-dark"
        assert "onex-dark" in shown


@pytest.mark.parametrize("theme", ["onex-dark", "onex-light", "ansi-light"])
async def test_preview_shows_real_rows(theme: str) -> None:
    """T44b: a model row that is Ready, one Not working, and a key line, each
    in the colours the pages draw them in."""
    words = tui_design().words
    the_app = app()
    async with the_app.run_test(size=(120, 34)) as pilot:
        await start(pilot, theme)
        await command(pilot, "theme")
        the_app.theme = theme
        await settle(pilot)
        preview = one(the_app, "#tpreview")
        shown = text_in(the_app, preview)
        assert words["model_row_ready"] in shown, shown
        assert words["model_row_failed"] in shown, shown
        assert "esc back" in shown, shown
        for word in ("primary", "secondary"):
            assert f"  {word}" not in shown, shown
        colours = colours_for(the_app)
        region = preview.region
        seen: dict[str, str] = {}
        for strip in the_app.screen._compositor.render_strips()[
            region.y : region.bottom
        ]:
            for segment in strip:
                if segment.style and segment.style.color and segment.text.strip():
                    seen.setdefault(segment.text.strip(), segment.style.color.name)
        if not theme.startswith("ansi"):
            ready = next(v for k, v in seen.items() if words["model_row_ready"] in k)
            failed = next(v for k, v in seen.items() if words["model_row_failed"] in k)
            assert ready.lower() == colours.success.lower(), (ready, colours.success)
            assert failed.lower() == colours.error.lower(), (failed, colours.error)


async def test_earlier_lines_take_the_new_theme() -> None:
    """T44c: lines written in onex-dark read on onex-light's white page."""
    the_app = app()
    async with the_app.run_test(size=(120, 34)) as pilot:
        await start(pilot, "onex-dark")
        await command(pilot, "doctor")
        await pilot.press("escape")
        await settle(pilot)
        the_app.theme = "onex-light"
        await settle(pilot, 10)
        output = the_app._main().query_one("#output")
        assert output.blocks, "nothing was written to check"
        low = []
        for block in output.blocks:
            region = block.region
            for strip in the_app.screen._compositor.render_strips()[
                region.y : region.bottom
            ]:
                for segment in strip:
                    text = segment.text.strip()
                    style = segment.style
                    if not text or set(text) <= _MARKS or style is None:
                        continue
                    if style.color is None or style.bgcolor is None:
                        continue
                    fg = Color.parse(style.color.get_truecolor().hex)
                    bg = Color.parse(style.bgcolor.get_truecolor().hex)
                    if style.dim:
                        fg = bg.blend(fg, 0.5)
                    if contrast(fg, bg) < 4.5:
                        low.append(
                            (text[:30], fg.hex6, bg.hex6, round(contrast(fg, bg), 2))
                        )
        assert not low, low
