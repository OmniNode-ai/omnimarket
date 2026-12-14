# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The model picker is a clean centred window (OMN-26620 Amendment 23, item 42, AC154).

Failure modes, listed before the test was written:
* The page under the picker shows through its margin: bits of the tabs, the
  page title and panel corners sit around the frame (the 60% see-through
  ground), so the window reads as clipped.
* The window touches an edge or sits off centre: no margin on one side.
* The margin is not dimmed: as light as, or lighter than, the window itself.
* onex-dark loses its true black ground around the window.
* The steps read unticked (the yaml add_rail) although the key works:
  the window opens on a provider whose saved key was tested, or straight after
  the key window proved a new key, and stays unticked until the list is read.
* The steps are ticked for a key the provider now refuses.
* The Capabilities column shows a title over empty cells when a model's
  capabilities are unknown, instead of the unknown mark "-".
"""

from __future__ import annotations

import time
from collections import Counter

import pytest
from rich.cells import cell_len

from omnimarket.nodes.node_onex_setup_effect.cli_tui import ProviderModelsScreen
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
    tui_design,
)
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    THEMES,
    offline,
    screen_lines,
    settle,
)
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import _wait_for_models
from tests.unit.nodes.node_onex_setup_effect.test_provider_add_window_omn26620 import (
    _FIRST,
    _NEW,
    _app,
    _enter,
)

__all__ = ["offline"]
pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

SIZES = ((80, 24), (120, 34))
_TICKED = " ".join(tui_design().words["add_rail_done"].split())
_UNTICKED = " ".join(tui_design().words["add_rail"].split())


def _cells(the_app) -> list[list[tuple[str, tuple[int, int, int] | None]]]:
    """Every cell of the screen on top: its character and its background."""
    rows = []
    for strip in the_app.screen._compositor.render_strips():
        row: list[tuple[str, tuple[int, int, int] | None]] = []
        for segment in strip:
            colour = segment.style.bgcolor if segment.style else None
            bg = tuple(colour.get_truecolor()) if colour is not None else None
            for char in segment.text:
                row.append((char, bg))
                row.extend(("", bg) for _ in range(cell_len(char) - 1))
        rows.append(row)
    return rows


def _luminance(rgb: tuple[int, int, int]) -> float:
    def channel(value: int) -> float:
        c = value / 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = map(channel, rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _rail(made) -> str:
    return " ".join(str(made.screen.query_one("#cfg-title").render()).split())


async def _open_picker(pilot, made, theme: str = "onex-dark") -> None:
    await _enter(pilot, made, "openrouter")
    made.theme = theme
    await _wait_for_models(pilot)
    await settle(pilot)


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("size", SIZES)
async def test_picker_window_has_a_clean_dimmed_margin(size, theme):
    width, height = size
    made, _ = _app()
    async with made.run_test(size=size) as pilot:
        await _open_picker(pilot, made, theme)
        assert isinstance(made.screen, ProviderModelsScreen)
        window = made.screen.query_one("#form").region
        hint_row = height - 1  # the key line is the screen's last row
        left, right = window.x, width - window.right
        top, bottom = window.y, hint_row - window.bottom
        # At least 2 columns and 1 row of margin on every side, centred.
        assert left >= 2, (size, window)
        assert right >= 2, (size, window)
        assert top >= 1, (size, window)
        assert bottom >= 1, (size, window)
        assert abs(left - right) <= 1, (size, window)
        assert abs(top - bottom) <= 1, (size, window)

        cells = _cells(made)
        margin = [
            (x, y)
            for y in range(hint_row)
            for x in range(width)
            if not window.contains(x, y)
        ]
        # Nothing of the page beneath shows in the margin: no tab, no title.
        shown = [(x, y, cells[y][x][0]) for x, y in margin if cells[y][x][0].strip()]
        assert not shown, shown[:12]
        lines = screen_lines(made)
        for word in ("Providers", "Models", "Delegation", "Dashboard", "Docker"):
            assert not any(
                word in line[: window.x] + line[window.right :]
                for line in lines[:hint_row]
            ), word
        # One flat dimmed colour, darker than the window's own ground.
        grounds = {cells[y][x][1] for x, y in margin}
        assert len(grounds) == 1, grounds
        (ground,) = grounds
        assert ground is not None
        inside = Counter(
            cells[y][x][1]
            for y in range(window.y + 1, window.bottom - 1)
            for x in range(window.x + 1, window.right - 1)
        ).most_common(1)[0][0]
        assert inside is not None
        assert _luminance(ground) < _luminance(inside), (ground, inside)
        if theme == "onex-dark":
            assert ground == (0, 0, 0)  # true black ground (AC10)


async def test_steps_ticked_when_the_saved_key_works():
    """OpenRouter is yours and its model is Ready: its key works, so the steps
    are ticked from the first frame, before the list is read again."""
    made, _ = _app()
    async with made.run_test(size=(80, 24)) as pilot:
        await _enter(pilot, made, "openrouter")
        assert isinstance(made.screen, ProviderModelsScreen)
        assert _rail(made) == _TICKED
        await _wait_for_models(pilot)
        assert _rail(made) == _TICKED
        assert _TICKED in " ".join(" ".join(screen_lines(made)).split())


async def test_steps_ticked_as_soon_as_a_new_key_works():
    """A new key the key window has just proved: the picker opens ticked."""
    made, _ = _app()
    async with made.run_test(size=(80, 24)) as pilot:
        await _enter(pilot, made, "anthropic")
        made.screen.query_one("#ks-field").value = "sample-" + "x" * 30
        await pilot.press("enter")
        deadline = time.monotonic() + 10
        while not isinstance(made.screen, ProviderModelsScreen):
            assert time.monotonic() < deadline, type(made.screen).__name__
            await pilot.pause(0.02)
        await pilot.pause()
        assert _rail(made) == _TICKED
        await _wait_for_models(pilot)
        assert _rail(made) == _TICKED


async def test_steps_not_ticked_for_a_key_now_refused():
    """The negative control: the saved key is refused now, so no tick."""
    made, _ = _app(refused=True)
    async with made.run_test(size=(80, 24)) as pilot:
        await _enter(pilot, made, "openrouter")
        await _wait_for_models(pilot)
        assert _rail(made) == _UNTICKED


async def test_unknown_capability_reads_dash():
    made, _ = _app()
    listing = made._list_models

    def models(provider, key):
        result = listing(provider, key)
        first, second = result.models
        return result.model_copy(
            update={
                "models": (
                    first.model_copy(update={"supported_parameters": ("tools",)}),
                    second,
                )
            }
        )

    made._list_models = models
    async with made.run_test(size=(120, 34)) as pilot:
        await _open_picker(pilot, made)
        lines = screen_lines(made)
        head = next(line for line in lines if "Capabilities" in line)
        at = head.index("Capabilities")

        def cell(model_id: str) -> str:
            row = next(i for i, line in enumerate(lines) if model_id in line)
            # The capability sits on the row's first line, the provider's name.
            name_line = lines[row - 1]
            return name_line[at : at + len("Capabilities")].strip()

        assert cell(_FIRST) == "tools"  # the positive control
        assert cell(_NEW) == tui_design().model_table.unknown_mark == "-"
