# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The operator asks for working search, sortable columns and highlighted saved models.

Failure modes (OMN-26620 amendment 17): typing does nothing, Escape loses a
search, sorting changes no rows, saved models lose their ticks or status,
filters ignore a price, Enter changes ticks, or a narrow window hides controls.
"""

from __future__ import annotations

from contextlib import asynccontextmanager

import pytest

from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    offline,
    screen_text,
    settle,
)
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import _wait_for_models
from tests.unit.nodes.node_onex_setup_effect.test_provider_add_window_omn26620 import (
    _FIRST,
    _NEW,
    _app,
    _changes,
    _enter,
)

__all__ = ["offline"]
pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]


@asynccontextmanager
async def _picker(size=(120, 34), *, existing=True, extra_models=0):
    made, backend = _app()
    listing = made._list_models

    def models(provider, key):
        result = listing(provider, key)
        first, second = result.models
        return result.model_copy(
            update={
                "models": (
                    first.model_copy(
                        update={
                            "context_tokens": 1_048_576,
                            "input_usd_per_million": 0.035,
                            "supported_parameters": ("tools", "reasoning"),
                        }
                    ),
                    second.model_copy(
                        update={
                            "output_usd_per_million": 0.0,
                            "input_modalities": ("image",),
                        }
                    ),
                    *(
                        second.model_copy(
                            update={
                                "id": f"example/long-model-name-for-wrapping-{i:03}"
                            }
                        )
                        for i in range(extra_models)
                    ),
                )
            }
        )

    made._list_models = models
    async with made.run_test(size=size) as pilot:
        await _enter(pilot, made, "openrouter" if existing else "anthropic")
        if not existing:
            made.screen.query_one("#ks-field").value = "sample-" + "x" * 30
            await pilot.press("enter")
        await _wait_for_models(pilot)
        yield pilot, made, made.screen.query_one("#found"), backend


async def test_typing_on_the_list_searches():
    async with _picker() as (pilot, made, table, backend):
        await pilot.press("q", "w", "e", "n")
        assert table.query_one("#mt-search").value == "qwen"
        assert "1 of 2" in screen_text(made)
        await pilot.press("z")
        # Amended 2026-12-06 (operator: key names lowercase in sentences too).
        assert (
            "No model matches 'qwenz'. Press esc to clear the search."
            in screen_text(made)
        )
        await pilot.press("escape", "k", "7")
        assert table.query_one("#mt-search").value == "k7"
        await pilot.press("ctrl+s")
        assert made.screen.query("#providers")
        assert not _changes(backend)


async def test_esc_clears_search_then_goes_back():
    async with _picker() as (pilot, made, table, backend):
        window = made.screen
        await pilot.press("slash", "q", "escape")
        assert made.screen is window
        assert table.query_one("#mt-search").value == ""
        await pilot.press("escape")
        await settle(pilot)
        assert made.screen.query("#providers")
        assert not _changes(backend)


async def test_sort_dropdown_reorders():
    async with _picker(existing=False) as (pilot, made, table, _):
        sort = made.screen.query_one("#picker-sort")
        await pilot.press("shift+tab", "shift+tab")
        assert made.focused is sort
        await pilot.press("enter", "down", "enter")
        assert sort.value == "context"
        rows = table.query_one("#mt-rows")
        assert rows.get_row_index("anthropic\t" + _FIRST) < rows.get_row_index(
            "anthropic\t" + _NEW
        )
        assert "Context ▾" in screen_text(made)


async def test_column_title_sorts():
    async with _picker(existing=False) as (pilot, made, table, _):
        rows = table.query_one("#mt-rows")
        assert "price_in" in rows.columns
        x = sum(
            col.get_render_width(rows)
            for col in list(rows.columns.values())[
                : list(rows.columns).index("price_in")
            ]
        )
        await pilot.click(rows, offset=(x + 1, 0))
        await settle(pilot)
        assert "In $/1M ▾" in screen_text(made)
        assert made.screen.query_one("#picker-sort").value == "input"


async def test_no_s_key_in_picker():
    async with _picker() as (pilot, _made, table, _):
        sort = table._sort
        await pilot.press("s")
        assert table._sort == sort
        assert table.query_one("#mt-search").value == "s"


async def test_your_models_first_ticked_with_status():
    async with _picker() as (pilot, made, table, _):
        shown = screen_text(made)
        assert (
            shown.index("YOUR MODELS")
            < shown.index(_FIRST)
            < shown.index("ALL MODELS")
            < shown.index(_NEW)
        )
        # Amended 2026-12-06 (OMN-26620 Amendment 22, AC110): full ids, never cut.
        # The status is on the provider's name, the line above the full id.
        lines = shown.splitlines()
        at = next(i for i, line in enumerate(lines) if _FIRST in line)
        assert "Ready" in lines[at - 1] or "Ready" in lines[at], lines[at - 1 : at + 1]
        assert [e.model_id for e in table.ticked] == [_FIRST]
        made.screen.query_one("#note").focus()
        # Amended 2026-12-05 (operator chose ctrl+k): a letter on the list
        # searches, so the key is changed with ctrl+k from anywhere.
        await pilot.press("ctrl+k")
        assert made.screen.query("#ks-field")


async def test_untick_yours_removes_on_save():
    async with _picker() as (pilot, made, _table, backend):
        await pilot.press("space", "down", "space")
        assert _NEW in str(made.screen.query_one("#basket").render())
        assert not _changes(backend)
        await pilot.press("ctrl+s")
        await settle(pilot, 15)
        assert ("models", "remove", "openrouter", "--model", _FIRST) in _changes(
            backend
        )


async def test_show_filter_free():
    async with _picker() as (pilot, made, _table, _):
        show = made.screen.query_one("#picker-show")
        show.focus()
        await pilot.press("enter", "down", "enter")
        assert show.value == "free"
        assert "1 of 2" in screen_text(made)
        assert _NEW in screen_text(made)
        await pilot.press("slash", "q")
        assert "0 of 2" in screen_text(made)
        await pilot.press("escape")
        for kind, model in (("tools", _FIRST), ("vision", _NEW), ("reason", _FIRST)):
            show.value = kind
            await settle(pilot)
            assert "1 of 2" in screen_text(made)
            assert model in screen_text(made)
        show.value = "all"
        await settle(pilot)
        assert "2 of 2" in screen_text(made)


async def test_picker_tidy_words():
    async with _picker(existing=False) as (pilot, made, table, _):
        shown = screen_text(made)
        # Amended 2026-12-06 (operator fix 4, 2026-12-05): the bottom line
        # shows only after a change; nothing is saved or ticked here yet.
        assert "Nothing ticked yet" not in shown
        assert "$0.035" in shown
        assert "1.0M" not in shown
        assert "models found" not in shown
        assert "Selected  none" not in shown
        await pilot.press("enter")
        assert type(made.screen).__name__ == "ModelDetailsScreen"
        assert "Description" in screen_text(made)
        assert "hosted model available through Anthropic" in screen_text(made)
        await pilot.press("escape")
        assert not table.ticked


async def test_picker_fits_80x24():
    async with _picker((80, 24), extra_models=434) as (pilot, made, table, _):
        search = table.query_one("#mt-search")
        sort = table.query_one("#picker-sort")
        show = table.query_one("#picker-show")
        assert search.region.bottom <= sort.region.y == show.region.y
        assert show.region.right <= 80
        rows = table.query_one("#mt-rows")
        assert "status" in rows.columns
        assert "capabilities" not in rows.columns
        assert "436 of 436" in screen_text(made)
        assert "esc back · ? keys" in screen_text(made)
        for _ in range(8):
            await pilot.press("down", "space")
        await settle(pilot)
        basket = made.screen.query_one("#basket-view")
        assert basket.max_scroll_y > 0
        basket.scroll_end(animate=False)
        await settle(pilot)
        assert "long-model-name-for-wrapping-007" in screen_text(made)
        form = made.screen.query_one("#form")
        save = made.screen.query_one("#picker-save")
        assert save.region.bottom < form.region.bottom <= 24
        assert "esc back · ? keys" in screen_text(made)
