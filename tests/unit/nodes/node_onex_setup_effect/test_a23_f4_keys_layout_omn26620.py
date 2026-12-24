# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23, fixer f4 (reviewer g8's findings): the keys window
names its page everywhere, no frame is cut above the key line, and the yaml
draws no symbol that has a colour-emoji form.

Failure modes:
  F1  ? in the model picker, or in a window over a page (remove, key, docker
      log), opens a window titled just "Keys" with no "This page"; a confirm
      dialog or the sign-in binds no ? at all.
  F2  Models at 80x24 draws the Details panel's top under the summary line
      and the key line cuts it: a "╭" with no "╰" (any page, any size).
  F3  d on Models opens a window with no title, and the page shows through
      under it ("│ Provider Local │" below its bottom border).
  F4  pgdn on a short Dashboard scrolls the 7-day panel's top border off,
      and the key line offers no pgup.
  F5  ctrl+p is listed twice in the start screen's keys; a long "tab"
      description wraps into the key column at 120x34.
  F6  ctrl+p from a page, then esc, lands on the start screen, not the page.
  F7  the information sign (U+2139) and ⚙ ▶ ↩ ↪ ↗ (symbols with colour-emoji forms) are in the words file.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from rich.cells import cell_len
from textual.binding import Binding
from textual.screen import Screen

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from tests.unit.nodes.node_onex_setup_effect import tui_parts
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    app,
    command,
    offline,
    screen_lines,
    settle,
    start,
    text_in,
)

__all__ = ["offline"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(180)]

PAGES = [
    "main",
    "config",
    "model",
    "delegation",
    "dashboard",
    "docker",
    "settings",
    "resume",
    "theme",
]
SIZES = [(80, 24), (120, 34), (200, 50)]


def cut_frames(lines: list[str]) -> list[tuple[int, int, str]]:
    """Every frame corner whose frame is not whole: walking down from a "╭"
    over "│" must reach a "╰", and walking up from a "╰" must reach a "╭"."""
    bad = []
    for y, line in enumerate(lines):
        for x, ch in enumerate(line):
            if ch not in "╭╰":
                continue
            step, want = (1, "╰") if ch == "╭" else (-1, "╭")
            at = y + step
            # Amended 2026-12-06 (OMN-26620, operator design 2026-12-06: welcome cards and tab icons): the How it works branch runs through its junction.
            # Amended 2026-12-06 (OMN-26620, welcome motion): the moving dot travels the branch.
            while 0 <= at < len(lines) and x < len(lines[at]) and lines[at][x] in "│┼●":
                at += step
            if not (
                0 <= at < len(lines) and x < len(lines[at]) and lines[at][x] == want
            ):
                bad.append((y, x, ch))
    return bad


def test_the_frame_scan_sees_a_cut_frame() -> None:
    """The instrument's positive control."""
    whole = ["╭─╮", "│ │", "╰─╯"]
    assert cut_frames(whole) == []
    assert cut_frames(whole[:2]) == [(0, 0, "╭")]  # bottom border cut
    assert cut_frames(whole[1:])  # top border scrolled off


def _keys_title(page: str) -> str:
    return tui_design().words["keys_title_page"].format(page=page)


# F1 ------------------------------------------------------------------------


def test_no_keys_window_without_its_page() -> None:
    """F1: every KeysScreen names the page or window it opened over."""
    source = tui_parts.source()
    assert "KeysScreen()" not in source
    assert 'push_screen("picker_keys")' not in source


def _binding_keys(screen: type[Screen[Any]]) -> set[str]:
    """Every key a screen binds: a binding is a ``Binding`` or a key tuple."""
    return {
        key.strip()
        for b in screen.BINDINGS
        for key in (b.key if isinstance(b, Binding) else b[0]).split(",")
    }


# Amended 2026-12-06 (OMN-26620 Amendment 23, fixer f12): SignInScreen is out.
# The sign-in gate wins: no key, ? included, opens a window behind it
# (test_onex_tui_sign_in_gate_omn25070::test_g1_no_key_gets_past).
@pytest.mark.parametrize(
    "name", ["SignedInScreen", "StopStackScreen", "QuitWhileBusyScreen"]
)
def test_confirm_dialogs_bind_question_mark(name: str) -> None:
    """F1: ? works in every dialog too."""
    keys = _binding_keys(getattr(cli_tui, name))
    assert "question_mark" in keys, (name, keys)


def test_the_sign_in_gate_does_not_bind_question_mark() -> None:
    """The sign-in gate wins over F1: ? opens nothing behind it."""
    keys = _binding_keys(cli_tui.SignInScreen)
    assert "question_mark" not in keys, keys


async def test_picker_keys_window_says_model_picker() -> None:
    from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import _wait_for_models
    from tests.unit.nodes.node_onex_setup_effect.test_provider_add_window_omn26620 import (
        _app,
        _enter,
    )

    made, _ = _app()
    async with made.run_test(size=(80, 24)) as pilot:
        await _enter(pilot, made, "openrouter")
        await _wait_for_models(pilot)
        await settle(pilot)
        await pilot.press("question_mark")
        await settle(pilot, 10)
        assert type(made.screen).__name__ == "KeysScreen"
        panel = made.screen.query_one("#keys-panel")
        assert str(panel.border_title) == _keys_title(tui_design().picker_keys.title)


async def test_remove_model_keys_window_names_models() -> None:
    the_app = app()
    async with the_app.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        await command(pilot, "model")
        await pilot.press("x")
        await settle(pilot, 10)
        assert type(the_app.screen).__name__ == "RemoveModelScreen"
        await pilot.press("question_mark")
        await settle(pilot, 10)
        panel = the_app.screen.query_one("#keys-panel")
        assert str(panel.border_title) == _keys_title(cli_tui._page_title("model"))
        assert tui_design().words["keys_this_page"] in "\n".join(screen_lines(the_app))


# F2 ------------------------------------------------------------------------


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize("page", PAGES)
async def test_no_frame_is_cut_above_the_key_line(
    page: str, size: tuple[int, int]
) -> None:
    the_app = app()
    async with the_app.run_test(size=size) as pilot:
        await start(pilot, "onex-dark")
        if page != "main":
            await command(pilot, page)
        await settle(pilot, 10)
        lines = screen_lines(the_app)[:-1]  # the key line
        assert not cut_frames(lines), (page, size, cut_frames(lines), "\n".join(lines))


async def test_models_details_below_the_fold_and_pgdn_shows_them_whole() -> None:
    the_app = app()
    async with the_app.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        await command(pilot, "model")
        await settle(pilot, 10)
        before = screen_lines(the_app)
        assert tui_design().words["model_details_more"] in before[-1]
        await pilot.press("pagedown")
        await settle(pilot, 10)
        lines = screen_lines(the_app)
        assert not cut_frames(lines[:-1]), "\n".join(lines)
        assert tui_design().words["model_list_more"] in lines[-1]


# F3 ------------------------------------------------------------------------


def _cells(the_app: cli_tui.OnexTui) -> list[list[tuple[str, tuple[int, ...] | None]]]:
    rows = []
    for y in range(the_app.size.height):
        row: list[tuple[str, tuple[int, ...] | None]] = []
        for seg in the_app.screen._compositor.render_strips()[y]:
            colour = seg.style.bgcolor if seg.style else None
            bg = tuple(colour.get_truecolor()) if colour is not None else None
            for char in seg.text:
                row.append((char, bg))
                row.extend(("", bg) for _ in range(cell_len(char) - 1))
        rows.append(row)
    return rows


@pytest.mark.parametrize("theme", ["onex-dark", "onex-light", "ansi-dark"])
async def test_model_details_window_is_titled_with_a_clean_margin(theme: str) -> None:
    the_app = app()
    async with the_app.run_test(size=(80, 24)) as pilot:
        await start(pilot, theme)
        await command(pilot, "model")
        await pilot.press("d")
        await settle(pilot, 10)
        assert type(the_app.screen).__name__ == "ModelDetailsScreen"
        box = the_app.screen.query_one("#md")
        assert "Qwen3.8-27B" in str(box.border_title), box.border_title
        window = box.region
        assert window.x >= 2, window
        assert the_app.size.width - window.right >= 2, window
        assert window.y >= 1, window
        cells = _cells(the_app)
        margin = [
            (x, y)
            for y in range(the_app.size.height)
            for x in range(the_app.size.width)
            if not window.contains(x, y)
        ]
        shown = [(x, y, cells[y][x][0]) for x, y in margin if cells[y][x][0].strip()]
        assert not shown, shown[:12]
        assert len({cells[y][x][1] for x, y in margin}) == 1


# F4 ------------------------------------------------------------------------


async def test_short_dashboard_pages_by_whole_panels() -> None:
    the_app = app()
    async with the_app.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        await command(pilot, "dashboard")
        await settle(pilot, 10)
        await pilot.press("pagedown")
        await settle(pilot, 12)
        lines = screen_lines(the_app)
        assert not cut_frames(lines[:-1]), "\n".join(lines)
        assert tui_design().words["dash_back_up"] in lines[-1], lines[-1]
        await pilot.press("pageup")
        await settle(pilot, 12)
        lines = screen_lines(the_app)
        assert not cut_frames(lines[:-1]), "\n".join(lines)
        assert tui_design().words["hint_more"] in lines[-1], lines[-1]


# F5 ------------------------------------------------------------------------


def test_ctrl_p_listed_once_and_tab_is_short() -> None:
    groups = tui_design().keys
    main = next(g for g in groups if g.page == "main")
    everywhere = next(g for g in groups if not g.page)
    assert "ctrl+p" not in [k for k, _ in main.rows]
    assert dict(everywhere.rows)["tab"] == "next page"


async def test_keys_window_has_no_wrapped_description_at_120() -> None:
    the_app = app()
    async with the_app.run_test(size=(120, 34)) as pilot:
        await start(pilot)
        await pilot.press("question_mark")
        await settle(pilot, 10)
        text = text_in(the_app, the_app.screen.query_one("#keys-panel"))
        assert "complete)" not in text
        assert text.count("ctrl+p") == 1, text


# F6 ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("page", "screen"), [("model", "ModelPickScreen"), ("dashboard", "DashboardScreen")]
)
async def test_esc_after_ctrl_p_goes_back_to_the_page(page: str, screen: str) -> None:
    the_app = app()
    async with the_app.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        await command(pilot, page)
        await pilot.press("ctrl+p")
        await settle(pilot, 12)
        assert the_app.screen is the_app._main()
        await pilot.press("escape")
        await settle(pilot, 12)
        assert type(the_app.screen).__name__ == screen


# F7 ------------------------------------------------------------------------

#: Symbols drawn as text by default but with a colour-emoji form (VS16).
EMOJI_FORMS = set("\u2139⚙▶↩↪↗")


def test_words_file_has_no_symbol_with_an_emoji_form() -> None:
    words = (Path(cli_tui.__file__).parent / "tui_design.yaml").read_text("utf-8")
    found = sorted({ch for ch in words if ch in EMOJI_FORMS})
    assert not found, found
