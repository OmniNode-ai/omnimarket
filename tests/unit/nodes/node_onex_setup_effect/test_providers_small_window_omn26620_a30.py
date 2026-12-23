# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The Providers page shows every provider, in a small window too (OMN-26620 AC192).

At 80x24, the size most terminals open at, the page showed one of the ten and an empty
Details panel. Each case reads the names off the drawn screen.

Failure modes, listed before the code:

W1  a provider is out of sight: with none set up, with some set up, at any window size
W2  what Enter does on the chosen one is not on the screen, or is not what Enter does
W3  how to get the chosen one's key is not on the screen
W4  text that does not fit under the list is cut with nothing saying so
W5  the search line, drawn only once it is used, cannot be reached or stays behind
W6  a window made larger or smaller keeps the other size's layout
W7  a message about one provider stays over the next one's details
W8  the Details are read three lines at a time, or the list does not come back
"""

from __future__ import annotations

import pytest
from textual.pilot import Pilot
from textual.widgets import Input

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_tui import ModelTuiSelection, OnexTui
from omnimarket.nodes.node_onex_setup_effect.models.model_setup_provider_traits import (
    setup_provider_traits,
)
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    GEMINI,
    app,
    command,
    offline,
    one,
    screen_lines,
    selection,
    settle,
    start,
    text_in,
)

pytestmark = pytest.mark.unit

__all__ = ["offline", "pytestmark"]

SMALL = (80, 24)
SIZES = [SMALL, (80, 30), (100, 30), (100, 40), (120, 24), (120, 30), (130, 38)]
TEN = tuple(sorted(p.label for p in setup_provider_traits().offered()))
CHOSEN = {"none set up": ModelTuiSelection, "some set up": selection}


@pytest.fixture(autouse=True)
def _signed_in(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli_tui, "sign_in_required", lambda: False)


async def _open(pilot: Pilot[int], times: int = 12) -> None:
    await start(pilot)
    await command(pilot, "config")
    await settle(pilot, times)


def _names(the_app: OnexTui) -> list[str]:
    """The first column of the list as drawn, top to bottom."""
    rows = []
    for line in text_in(the_app, one(the_app, "#providers")).splitlines():
        name = line.replace("▌", " ").strip().split("  ")[0].strip()
        if name:
            rows.append(name)
    return rows


def _chosen_row(the_app: OnexTui) -> str:
    [row] = [line for line in screen_lines(the_app) if "▌" in line]
    return row


def _details(the_app: OnexTui) -> str:
    return text_in(the_app, one(the_app, "#details-panel"))


@pytest.mark.parametrize("size", SIZES, ids=lambda s: f"{s[0]}x{s[1]}")
@pytest.mark.parametrize("have", CHOSEN)
async def test_ac192_all_ten_providers_are_on_the_screen(
    size: tuple[int, int], have: str
) -> None:
    """W1."""
    assert len(TEN) == 10
    the_app = app(chosen=CHOSEN[have])
    async with the_app.run_test(size=size) as pilot:
        await _open(pilot)
        shown = _names(the_app)
        assert set(TEN) <= set(shown), (sorted(set(TEN) - set(shown)), shown)
        for _ in range(9):  # and none leaves the screen as the bar moves down
            await pilot.press("down")
            await settle(pilot, 3)
            assert set(TEN) <= set(_names(the_app))
        assert len(screen_lines(the_app)) == size[1]


async def test_ac192_the_screen_says_what_enter_does_on_each_provider() -> None:
    """W2, W3: at 80x24, going down the ten."""
    the_app = app(chosen=ModelTuiSelection)
    async with the_app.run_test(size=SMALL) as pilot:
        await _open(pilot)
        seen = []
        for _ in TEN:
            row = _chosen_row(the_app)
            seen.append(row.replace("▌", " ").strip(" │").split("  ")[0])
            asks = (
                "address"
                if seen[-1] in ("Local Provider", "OpenAI-Compatible")
                else "key"
            )
            assert "enter to add" in row, row
            assert asks in row, row
            inside = [line.strip(" │") for line in _details(the_app).splitlines()[1:-1]]
            assert inside[0], (seen[-1], inside)  # how to get its key, or what it is
            await pilot.press("down")
            await settle(pilot, 3)
        assert tuple(sorted(seen)) == TEN


@pytest.mark.parametrize("have", CHOSEN)
async def test_ac192_enter_does_what_the_screen_says(have: str) -> None:
    """W2 control: a key window for one to add, its models for one of yours."""
    the_app = app(chosen=CHOSEN[have])
    async with the_app.run_test(size=SMALL) as pilot:
        await _open(pilot)
        said = screen_lines(the_app)
        await pilot.press("enter")
        await settle(pilot, 12)
        opened = type(the_app.screen).__name__
    if have == "none set up":
        assert "enter to add a key" in "\n".join(said)
        assert opened == "KeyScreen"
    else:
        assert "enter models" in "\n".join(said)
        assert opened == "ProviderModelsScreen"


async def test_ac192_details_out_of_sight_are_pointed_to_and_reached() -> None:
    """W4: OpenRouter's facts are longer than what is left under the list."""
    the_app = app()
    async with the_app.run_test(size=SMALL) as pilot:
        await _open(pilot)
        assert "1 of 3 not working" in _details(the_app)
        assert "pgdn" in _details(the_app).splitlines()[-1]
        assert "Stored" not in _details(the_app)
        read = _details(the_app)
        for _ in range(8):
            await pilot.press("pagedown")
            await settle(pilot, 3)
            read += _details(the_app)
        assert "Stored" in read
        assert GEMINI_READY in " ".join(read.split())
        assert "pgdn" not in _details(the_app).splitlines()[-1]


GEMINI_READY = f"{GEMINI} Ready"


async def test_ac192_pgdn_opens_the_details_and_pgup_brings_the_list_back() -> None:
    """W8."""
    the_app = app()
    async with the_app.run_test(size=SMALL) as pilot:
        await _open(pilot)
        before = screen_lines(the_app)
        few = len(_details(the_app).splitlines())
        await pilot.press("pagedown")
        await settle(pilot, 4)
        assert len(_details(the_app).splitlines()) >= 2 * few
        assert _chosen_row(the_app)  # the bar is still in sight
        await pilot.press("pageup")
        await settle(pilot, 4)
        assert screen_lines(the_app) == before
        await pilot.press("pagedown", "down")
        await settle(pilot, 4)
        assert set(TEN) <= set(_names(the_app))


async def test_ac192_details_that_fit_have_no_cue() -> None:
    """W4 control."""
    the_app = app(chosen=ModelTuiSelection)
    async with the_app.run_test(size=(130, 38)) as pilot:
        await _open(pilot)
        assert "pgdn" not in _details(the_app)


async def test_ac192_the_search_line_comes_when_it_is_used_and_goes_after() -> None:
    """W5."""
    the_app = app(chosen=ModelTuiSelection)
    async with the_app.run_test(size=SMALL) as pilot:
        await _open(pilot)
        search = one(the_app, "#provider-search")
        assert not search.display
        await pilot.press("z", ".", "a")
        await settle(pilot, 6)
        assert isinstance(the_app.focused, Input)
        assert "z.a" in "\n".join(screen_lines(the_app))
        assert _names(the_app)[-1] == "Z.AI"
        await pilot.press("backspace", "backspace", "backspace", "down")
        await settle(pilot, 6)
        assert not search.display
        assert set(TEN) <= set(_names(the_app))
        await pilot.press(*["up"] * 10)  # the bar is on the tenth: to the first, and on
        await settle(pilot, 6)
        assert search.display
        assert the_app.focused is search


async def test_ac192_the_layout_follows_the_window() -> None:
    """W6."""
    the_app = app()
    async with the_app.run_test(size=(130, 38)) as pilot:
        await _open(pilot)
        large = screen_lines(the_app)
        await pilot.resize_terminal(*SMALL)
        await settle(pilot, 10)
        assert set(TEN) <= set(_names(the_app))
        small = screen_lines(the_app)
        await pilot.resize_terminal(130, 38)
        await settle(pilot, 10)
        assert screen_lines(the_app) == large
        await pilot.resize_terminal(*SMALL)
        await settle(pilot, 10)
        assert screen_lines(the_app) == small


async def test_ac192_a_message_goes_when_the_bar_moves_on() -> None:
    """W7: the three lines under the list are the next provider's own."""
    the_app = app()
    async with the_app.run_test(size=SMALL) as pilot:
        await _open(pilot)
        the_app.screen._note("This is about OpenRouter only.")
        await settle(pilot, 4)
        assert "about OpenRouter only" in _details(the_app)
        assert set(TEN) <= set(_names(the_app))
        await pilot.press("down", "down")
        await settle(pilot, 4)
        own = _details(the_app)
        assert "about OpenRouter only" not in own
        assert "Anthropic" in own
        assert "Create a key at" in own
