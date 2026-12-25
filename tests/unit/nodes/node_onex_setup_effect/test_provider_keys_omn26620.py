# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Providers row-accurate hints and ? keys help in remove windows (OMN-26620).

Terminal walkthrough findings 4 and 5 (c9008873):
  (4) On Providers, an unconfigured row under AVAILABLE TO ADD advertises
      "enter models · t test · k change key · x remove" although t and x do
      nothing there and enter adds it instead.
  (5) In RemoveProviderScreen and RemoveModelScreen, ? does nothing although
      the Keys window lists ? under Everywhere.

Failure modes:
  PK1  selecting an available provider on Providers still shows t, k, x or
       "enter models" in the footer.
  PK2  selecting the empty-state row or a local provider advertises keys that
       do nothing for that row.
  PK3  pressing ? in RemoveProviderScreen does not open KeysScreen, or
       removes the provider.
  PK4  pressing ? in RemoveModelScreen does not open KeysScreen, or removes
       the model.
"""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_onex_setup_effect.cli_tui import ModelTuiSelection
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    Backend,
    app,
    command,
    offline,
    one,
    screen_lines,
    screen_text,
    settle,
    start,
)

__all__ = ["offline"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

_SIZES = ((120, 34), (80, 24))


def _hint(the_app) -> str:
    return screen_lines(the_app)[-1].strip()


async def _select_provider(pilot, the_app, key: str) -> None:
    table = one(the_app, "#providers")
    keys = [str(row_key.value) for row_key in table.rows]
    table.move_cursor(row=keys.index(key))
    table.focus()
    await settle(pilot)


@pytest.mark.parametrize("size", _SIZES)
async def test_available_provider_hint_shows_only_working_keys(
    size: tuple[int, int],
) -> None:
    """PK1: an unconfigured row shows only enter add · esc back · ? keys."""
    the_app = app()
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "config")
        assert _hint(the_app) == (
            # Amended 2026-12-05 (key audit 6, operator approved): ctrl+k changes the key.
            "enter models · t test · ctrl+k change key · x remove · esc back · ? keys"
        )
        await _select_provider(pilot, the_app, "anthropic")
        hint = _hint(the_app)
        assert hint == "enter add · esc back · ? keys", hint
        # Amended 2026-12-05 (key audit 6, operator approved): ctrl+k changes the key.
        for inactive in ("t test", "ctrl+k change key", "x remove", "enter models"):
            assert inactive not in hint, (inactive, hint)
        await _select_provider(pilot, the_app, "openrouter")
        assert _hint(the_app) == (
            # Amended 2026-12-05 (key audit 6, operator approved): ctrl+k changes the key.
            "enter models · t test · ctrl+k change key · x remove · esc back · ? keys"
        )


async def test_empty_providers_row_hint_hides_row_actions() -> None:
    """PK2: with no provider added, the page opens on the first provider to
    add, and its hint advertises only Enter (add), never t, k or x."""
    the_app = app(chosen=ModelTuiSelection)
    async with the_app.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        await command(pilot, "config")
        hint = _hint(the_app)
        assert hint == "enter add · esc back · ? keys", hint
        # Amended 2026-12-05 (key audit 6, operator approved): ctrl+k changes the key.
        for inactive in ("t test", "ctrl+k change key", "x remove"):
            assert inactive not in hint, (inactive, hint)
        await _select_provider(pilot, the_app, "anthropic")
        assert _hint(the_app) == "enter add · esc back · ? keys"


async def test_local_provider_hint_omits_change_key() -> None:
    """PK2: Local Model has no key, so k change key is omitted from its footer."""
    the_app = app()
    async with the_app.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        await command(pilot, "config")
        await _select_provider(pilot, the_app, "local")
        hint = _hint(the_app)
        assert hint == "enter models · t test · x remove · esc back · ? keys", hint
        # Amended 2026-12-05 (key audit 6, operator approved): ctrl+k changes the key.
        assert "change key" not in hint, hint  # ctrl+k since 2026-12-05


@pytest.mark.parametrize("size", _SIZES)
async def test_question_mark_opens_keys_from_remove_provider(
    size: tuple[int, int],
) -> None:
    """PK3: ? in RemoveProviderScreen opens KeysScreen without removing."""
    backend = Backend()
    the_app = app(backend)
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "config")
        await pilot.press("x")
        await settle(pilot, 10)
        assert type(the_app.screen).__name__ == "RemoveProviderScreen", the_app.screen
        await pilot.press("question_mark")
        await settle(pilot, 10)
        assert type(the_app.screen).__name__ == "KeysScreen", the_app.screen
        assert "Everywhere" in screen_text(the_app)
        await pilot.press("escape")
        await settle(pilot, 10)
        assert type(the_app.screen).__name__ == "RemoveProviderScreen", the_app.screen
        await pilot.press("escape")
        await settle(pilot, 10)
        assert type(the_app.screen).__name__ == "ProvidersScreen", the_app.screen
    assert [c for c in backend.calls if c[:2] == ("models", "remove")] == []


@pytest.mark.parametrize("size", _SIZES)
async def test_question_mark_opens_keys_from_remove_model(
    size: tuple[int, int],
) -> None:
    """PK4: ? in RemoveModelScreen opens KeysScreen without removing."""
    backend = Backend()
    the_app = app(backend)
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "model")
        await pilot.press("x")
        await settle(pilot, 10)
        assert type(the_app.screen).__name__ == "RemoveModelScreen", the_app.screen
        await pilot.press("question_mark")
        await settle(pilot, 10)
        assert type(the_app.screen).__name__ == "KeysScreen", the_app.screen
        assert "Everywhere" in screen_text(the_app)
        await pilot.press("escape")
        await settle(pilot, 10)
        assert type(the_app.screen).__name__ == "RemoveModelScreen", the_app.screen
        await pilot.press("escape")
        await settle(pilot, 10)
        assert type(the_app.screen).__name__ == "ModelPickScreen", the_app.screen
    assert [c for c in backend.calls if c[:2] == ("models", "remove")] == []
