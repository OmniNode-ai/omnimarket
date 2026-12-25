# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The page improvements the operator approved on 2026-12-05 ("all", items 5-7).

Failure modes, each with a case below:
  D6  Docker's stack panel repeats the start key the key line already shows.
  D7  a provider you can add says nothing about what enter does.
  D8  ticking a found model with space leaves "Nothing ticked yet".
"""

from __future__ import annotations

import json

import pytest

from omnimarket.nodes.node_onex_setup_effect.cli_model_table import ModelTable
from omnimarket.nodes.node_onex_setup_effect.cli_tui import ModelTuiSelection
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    Backend,
    app,
    command,
    model_entry,
    offline,
    screen_text,
    settle,
    start,
)
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import _wait_for_models
from tests.unit.nodes.node_onex_setup_effect.test_provider_add_window_omn26620 import (
    _FIRST,
    _enter,
)

__all__ = ["offline"]
pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]


async def test_the_docker_panel_does_not_repeat_the_start_key() -> None:
    """D6."""
    backend = Backend()
    backend._by_command[("stack", "status")] = json.dumps({"stack": []})
    the_app = app(backend)
    async with the_app.run_test(size=(180, 46)) as pilot:
        await start(pilot)
        await command(pilot, "docker")
        await settle(pilot, 20)
        panel = str(the_app.screen.query_one("#docker-action").render())
        visible = the_app.screen.query_one("#docker-action").display
        hint = screen_text(the_app).splitlines()[-1]
    assert not visible or not panel.strip(), panel
    assert "s start" in hint, hint


async def test_a_provider_you_can_add_says_what_enter_does() -> None:
    """D7."""
    the_app = app()
    async with the_app.run_test(size=(180, 46)) as pilot:
        await start(pilot)
        await command(pilot, "config")
        await settle(pilot, 12)
        await pilot.press("down", "down")  # past the heading, onto Anthropic
        await settle(pilot, 6)
        # AC25 amended 2026-12-05: the selected row's bar is in the margin.
        lines = screen_text(the_app).replace("\u258c", " ").splitlines()
    # The list row, not the details panel titled "Anthropic" beside it.
    anthropic = next(line for line in lines if "│  Anthropic " in line)
    assert "add a key" in anthropic, anthropic


async def test_ticking_with_space_fills_the_basket() -> None:
    """D8."""
    backend = Backend()
    backend._by_command[("models", "discover")] = json.dumps(
        {"models": ["Qwen3.8-27B"]}
    )
    made = app(
        backend, chosen=lambda: ModelTuiSelection(entries=(model_entry(_FIRST),))
    )
    async with made.run_test(size=(180, 46)) as pilot:
        await _enter(pilot, made, "local")
        made.screen.query_one("#ks-field").value = "http://192.0.2.10"
        await pilot.press("enter")
        await _wait_for_models(pilot)
        found = made.screen.query_one("#found", ModelTable)
        found.query_one("#mt-rows").focus()
        await settle(pilot)
        await pilot.press("space")
        await settle(pilot, 8)
        basket = str(made.screen.query_one("#basket").render())
    assert "Nothing ticked yet" not in basket, basket
