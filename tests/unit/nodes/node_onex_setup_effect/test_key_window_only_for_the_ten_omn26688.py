# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The TUI opens no key window for a provider outside the ten (OMN-26688 AC7).

A window sends a typed key to the provider's model list before Save is pressed, so a
refusal by the command that saves it comes too late.

Failure modes, listed before the tests:
  R4  a key window opens for a saved provider outside the ten, by any way in: Ctrl+K on
      the Config tab, Ctrl+K on its Models page, a click on that page's key line, or
      "add another"; or nothing says why it does not
  R6  a key window no longer opens for one of the ten
  R9  the window for a Z.AI key does not say that only a Standard API Key may be used
      and why, or another provider's window says it (AC14)
"""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import SecretStr
from textual.widgets import Static

from omnimarket.handlers.routing.byok_model_listing import ModelByokModelListing
from omnimarket.nodes.node_onex_setup_effect.cli_model_table import ProviderModelTable
from omnimarket.nodes.node_onex_setup_effect.cli_tui import (
    KeyScreen,
    ModelTuiSelection,
)
from omnimarket.nodes.node_onex_setup_effect.tui_models import ProviderModelsScreen
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    Backend,
    app,
    command,
    model_entry,
    offline,
    one,
    screen_text,
    settle,
    start,
    until,
)
from tests.unit.nodes.node_onex_setup_effect.test_provider_add_window_omn26620 import (
    _app,
)

__all__ = ["offline"]  # an autouse fixture

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

_SAVED = "made-up-saved-key-of-the-test-000"
_REFUSED = "is not a provider onex can set up"


@pytest.fixture(autouse=True)
def _count_lists_read(monkeypatch: pytest.MonkeyPatch) -> None:
    """A Models page's ``_lists_read`` grows when a read of its list has ended."""
    find = ProviderModelsScreen._find

    async def counted(page: Any) -> None:
        await find(page)
        page._lists_read += 1

    monkeypatch.setattr(ProviderModelsScreen, "_lists_read", 0, raising=False)
    monkeypatch.setattr(ProviderModelsScreen, "_find", counted)


async def _config_ctrl_k(pilot: Any) -> None:
    await pilot.press("ctrl+k")


async def _models_page(pilot: Any) -> None:
    await pilot.press("enter")
    assert await until(pilot, lambda: bool(pilot.app.screen.query("#picker-save")))
    # The page first reads the saved key's list and says what came of it on the same line,
    # so an answer that comes after the key press would take the refusal's place.
    page = pilot.app.screen
    assert await until(pilot, lambda: page._lists_read, seconds=30), (
        "the Models page did not finish reading its first list within 30 s"
    )
    await settle(pilot)


async def _models_ctrl_k(pilot: Any) -> None:
    await _models_page(pilot)
    await pilot.press("ctrl+k")


async def _models_key_line(pilot: Any) -> None:
    await _models_page(pilot)
    await pilot.click("#note")


async def _models_add_another(pilot: Any) -> None:
    await _models_page(pilot)
    table = pilot.app.screen.query_one("#found", ProviderModelTable)
    table.post_message(ProviderModelTable.AddAnotherEndpointChosen())


_WAYS = pytest.mark.parametrize(
    "way",
    [_config_ctrl_k, _models_ctrl_k, _models_key_line, _models_add_another],
    ids=["config-ctrl-k", "models-ctrl-k", "models-key-line", "models-add-another"],
)


async def _after(way: Any, provider: str) -> tuple[bool, str, list[tuple[str, bool]]]:
    """Whether a key window is open after ``way``, the screen's words, and each model
    list asked for with whether it got a key other than the saved one."""
    asked: list[tuple[str, bool]] = []

    def listing(name: str, key: str) -> ModelByokModelListing:
        asked.append((name, key != _SAVED))
        return ModelByokModelListing(provider=name, outcome="rejected")

    entry = model_entry("fixture-model-1", provider=provider, status="untested")
    tui = app(Backend(), chosen=lambda: ModelTuiSelection(entries=(entry,)))
    tui._list_models = listing
    tui._stored_key = lambda _provider: SecretStr(_SAVED)
    async with tui.run_test(size=(140, 60)) as pilot:
        await start(pilot)
        await command(pilot, "config")
        table: Any = one(tui, "#providers")
        rows = [str(key.value) for key in table.rows]
        table.move_cursor(row=rows.index(provider))
        table.focus()
        await settle(pilot)
        await way(pilot)
        answered = await until(
            pilot,
            lambda: (
                isinstance(tui.screen, KeyScreen)
                or _REFUSED in " ".join(screen_text(tui).split())
            ),
            seconds=30,
        )
        assert answered, (
            "neither a key window nor the refusal came within 30 s:\n"
            + screen_text(tui)
        )
        await settle(pilot, 15)
        return isinstance(tui.screen, KeyScreen), screen_text(tui), asked


@_WAYS
@pytest.mark.parametrize("provider", ["deepseek", "hopscotch"])
async def test_ac7_no_key_window_opens_for_a_provider_outside_the_ten(
    provider: str, way: Any
) -> None:
    """R4."""
    opened, words, asked = await _after(way, provider)
    assert not opened, words
    assert _REFUSED in " ".join(words.split())
    # A Models page asks for its list once, with the saved key; the Config tab asks for none.
    assert asked == ([] if way is _config_ctrl_k else [(provider, False)])


@_WAYS
async def test_ac7_the_key_window_still_opens_for_one_of_the_ten(way: Any) -> None:
    """R6, and the control for R4: each way in is a real one."""
    opened, words, _ = await _after(way, "openai")
    assert opened, words


@pytest.mark.parametrize("change", [False, True], ids=["new-key", "changed-key"])
@pytest.mark.parametrize(("provider", "said"), [("glm", True), ("openai", False)])
async def test_r9_the_zai_window_says_which_key_may_be_used(
    provider: str, said: bool, change: bool
) -> None:
    new_app: Any = _app  # that older helper has no types
    made, _backend = new_app()
    async with made.run_test(size=(140, 40)) as pilot:
        await start(pilot)
        window = KeyScreen(
            provider, change=change, runner=made._runner, list_models=None
        )
        made.push_screen(window)
        await settle(pilot)
        shown = str(window.query_one("#ks-hint", Static).render())
        assert window.query("#ks-save"), "the window that saves the key"

    assert ("Standard API Key" in shown) is said
    assert (
        "A Coding Plan key may not be used here: Z.AI allows it only" in shown
    ) is said
