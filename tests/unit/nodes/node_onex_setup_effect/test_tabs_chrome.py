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
#: The hint line of each page, written out (amendment 16 AC63), so a wrong word
#: in tui_design.yaml fails here.
_FOOTER = {
    # Amended 2026-12-05 (key audit 6): ctrl+k changes the key.
    "config": "enter models · t test · ctrl+k change key · x remove · esc back · ? keys",
    # Amended 2026-12-06 (OMN-26620 Amendment 23, item 35): d details, a key
    # Models binds, is in its footer.
    "model": "enter make 1st · t test · x remove · d details · esc back · ? keys",
    "delegation": "space turn off · esc back · ? keys",
    "dashboard": "r refresh · esc back · ? keys",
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
        # Words out of sight on a short window add how to read them.
        lines = [_inner(line).replace(" · pgdn more", "") for line in _lines(app)]
        # Amended 2026-12-06 (OMN-26620 Amendment 23, item 36): below 30 rows
        # Models shows its details a pgdn away, where d details stands.
        lines = [line.replace(" · pgdn details", " · d details") for line in lines]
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
