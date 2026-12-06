# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23, item 34 (AC146): ctrl+p opens the onex / menu, the
same rows in the same order; there is no emoji anywhere.

Failure modes:
  P34a  ctrl+p opens Textual's stock command palette ("Search for commands",
        A-Z, two lines a command), not the / menu.
  P34b  ctrl+p on a page does nothing, or opens a list unlike /.
  P34c  an emoji (the palette's magnifier, or one in the words file) is drawn.
  P34d  ctrl+p over a task being typed loses the typed words.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    app,
    command,
    offline,
    screen_text,
    settle,
    start,
)

__all__ = ["offline"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

#: The characters Unicode presents as emoji by default in the BMP, the
#: variation selector that turns a symbol into one, and the pictograph planes.
_BMP_EMOJI = set(
    "\u231a\u231b\u23e9\u23ea\u23eb\u23ec\u23f0\u23f3\u25fd\u25fe"
    "\u2614\u2615\u2648\u2649\u264a\u264b\u264c\u264d\u264e\u264f"
    "\u2650\u2651\u2652\u2653\u267f\u2693\u26a1\u26aa\u26ab\u26bd"
    "\u26be\u26c4\u26c5\u26ce\u26d4\u26ea\u26f2\u26f3\u26f5\u26fa"
    "\u26fd\u2705\u270a\u270b\u2728\u274c\u274e\u2753\u2754\u2755"
    "\u2757\u2795\u2796\u2797\u27b0\u27bf\u2b1b\u2b1c\u2b50\u2b55"
    "\ufe0f"
    # Amended 2026-12-06 (OMN-26620 Amendment 23, item 7): the finder also catches symbols drawn as colour emoji by some terminals (U+2139 ⚙ ▶ ↩ ↪ ↗).
    "\u2139\u2699\u25b6\u21a9\u21aa\u2197"
)


def emoji_in(text: str) -> list[str]:
    return sorted({ch for ch in text if ch in _BMP_EMOJI or ord(ch) >= 0x1F000})


def test_the_emoji_finder_finds_emoji() -> None:
    """The instrument's positive control: it sees the palette's own magnifier."""
    assert emoji_in("\U0001f50e Search for commands") == ["\U0001f50e"]
    assert emoji_in("\u2705 done") == ["\u2705"]
    # Amended 2026-12-06 (OMN-26620 Amendment 23, item 7): ⚙ has a colour-emoji form and is now caught.
    assert emoji_in("\u2713 \u2715 \u271a \u2261 \u25cf \u25b8 \u2192") == []
    assert emoji_in("\u2699 \u25b6 \u2139") == ["\u2139", "\u25b6", "\u2699"]


def test_the_words_file_has_no_emoji() -> None:
    """P34c, over the whole design file."""
    words = (Path(cli_tui.__file__).parent / "tui_design.yaml").read_text("utf-8")
    assert not emoji_in(words), emoji_in(words)


def _menu_rows(the_app: cli_tui.OnexTui) -> list[str]:
    menu = the_app._main().query_one("#palette")
    assert menu.display, "the / menu is not open"
    return [
        str(menu.get_option_at_index(i).prompt).split()[1]
        for i in range(menu.option_count)
    ]


@pytest.mark.parametrize("size", [(80, 24), (120, 34)])
async def test_ctrl_p_opens_the_slash_menu(size: tuple[int, int]) -> None:
    """P34a, P34c."""
    the_app = app()
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await pilot.press("slash")
        await settle(pilot)
        by_slash = _menu_rows(the_app)
        await pilot.press("escape")
        await settle(pilot)
        await pilot.press("ctrl+p")
        await settle(pilot)
        assert the_app.screen is the_app._main(), the_app.screen
        assert _menu_rows(the_app) == by_slash
        shown = screen_text(the_app)
        assert "Search for commands" not in shown
        assert not emoji_in(shown), emoji_in(shown)


@pytest.mark.parametrize("page", ["model", "delegation", "settings"])
async def test_ctrl_p_on_a_page_opens_the_slash_menu(page: str) -> None:
    """P34b: from a page the menu opens over the prompt, as / does there."""
    the_app = app()
    async with the_app.run_test(size=(120, 34)) as pilot:
        await start(pilot)
        await command(pilot, page)
        assert the_app.screen is not the_app._main()
        await pilot.press("ctrl+p")
        await settle(pilot, 12)
        assert the_app.screen is the_app._main(), the_app.screen
        by_ctrl_p = _menu_rows(the_app)
        await pilot.press("escape")
        await settle(pilot, 12)
        # Amended 2026-12-06 (OMN-26620 Amendment 23, item 6): esc after ctrl+p
        # goes back to the page it came from; esc again closes the page.
        assert the_app.screen is not the_app._main(), the_app.screen
        await pilot.press("escape")
        await settle(pilot, 12)
        await pilot.press("slash")
        await settle(pilot)
        assert _menu_rows(the_app) == by_ctrl_p
        for key in "help":
            await pilot.press(key)
        await pilot.press("enter")
        await settle(pilot, 12)
        log = "\n".join(
            str(line) for line in the_app._main().query_one("#output").lines
        )
        assert cli_tui.tui_design().help.split(".")[0] in " ".join(log.split())


async def test_ctrl_p_keeps_the_task_being_typed() -> None:
    """P34d: esc gives the typed words back."""
    the_app = app()
    async with the_app.run_test(size=(120, 34)) as pilot:
        await start(pilot)
        for key in "fix it":
            await pilot.press("space" if key == " " else key)
        await pilot.press("ctrl+p")
        await settle(pilot)
        assert _menu_rows(the_app)
        await pilot.press("escape")
        await settle(pilot)
        assert the_app._main().query_one("#prompt").value == "fix it"
