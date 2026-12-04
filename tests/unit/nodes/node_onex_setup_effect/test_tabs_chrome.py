# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Tab bar and chrome shared by the four tabs (OMN-26620 AC12, mockups pages 4 to 7).

Failure modes this suite is written against (enumerated before the code):
  A1-A3 (the top tab strip) were replaced by AC22 (D+): the sidebar, tested in
      test_dplus_shell_omn26620.py.
  A4  a tab's footer line shows the old keycap list (capital keys, many
      actions) instead of the mockup's lowercase hints with middle dots.
  A5  the keys in the footer are not bold, so the key does not stand out.
  A6  the footer wraps onto a second line at 80x24.
  A7  the "N models" summary line, absent from the mockups, is still drawn.
"""

from __future__ import annotations

import pytest

from tests.unit.nodes.node_onex_setup_effect import tabs_redesign_support as sup

pytestmark = pytest.mark.unit

_TABS = ["config", "model", "delegation", "dashboard"]
#: The footer line of each tab, exactly as the approved mockups print it.
_FOOTER = {
    # OMN-26688: /config is the providers table; + on Model adds models.
    "config": "enter open · ←→ switch tab · k key · t test · x remove · esc close",
    "model": "↑↓ move · enter first · + add · d info · esc close",
    "delegation": "↑↓ navigate · space toggle · esc close",
    "dashboard": "s start · esc close",
}


def _lines(app: object) -> list[str]:
    return sup.screen_text(app).splitlines()


def _inner(line: str) -> str:
    """The line without the borders of the form and of the screen behind it."""
    return line.replace("│", " ")


@pytest.mark.parametrize("size", sup.SIZES)
@pytest.mark.parametrize("tab", _TABS)
async def test_footer_is_the_mockups_hint_line(size: tuple[int, int], tab: str) -> None:
    """A4, A6: one line, lowercase keys, middle-dot separators."""
    app = sup.app()
    async with app.run_test(size=size) as pilot:
        await sup.open_tab(pilot, app, tab)
        lines = [_inner(line) for line in _lines(app)]
    hits = [line for line in lines if _FOOTER[tab] in line]
    assert len(hits) == 1, (_FOOTER[tab], lines)


@pytest.mark.parametrize("tab", _TABS)
async def test_footer_keys_are_bold(tab: str) -> None:
    """A5: each key is drawn bold; the words after it are not."""
    app = sup.app()
    async with app.run_test(size=(140, 40)) as pilot:
        await sup.open_tab(pilot, app, tab)
        bold = sup.bold_words(app)
    keys = [part.strip().split(" ")[0] for part in _FOOTER[tab].split(" · ")]
    for key in keys:
        assert key in bold, (key, sorted(bold))


@pytest.mark.parametrize("tab", _TABS)
async def test_no_models_summary_line_is_drawn(tab: str) -> None:
    """A7: the mockups have no "3 models · first" line under the tabs."""
    app = sup.app()
    async with app.run_test(size=(140, 40)) as pilot:
        await sup.open_tab(pilot, app, tab)
        text = sup.screen_text(app)
    assert "3 models ·" not in text, text
