# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27629 AC16, screen 2 as approved on 2026-12-16 18:20Z: the Local Provider window shows examples.

Failure modes, listed before the code:
  P1 the Local Provider window gives no example address, so a person guesses the form (and the /v1)
  P2 the examples are shown for a hosted provider, whose box takes a key, not an address
  P3 at 80x24 the examples push the Test button off the screen
  P4 the examples or the card name a real machine on our network (public repository; placeholders only)
  P5 the /config card still says only "a server you name by URL", not where it can run
"""

from __future__ import annotations

import re

import pytest
from textual.widgets import Button, Static

from omnimarket.nodes.node_onex_setup_effect.cli_tui import KeyScreen
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from tests.unit.nodes.node_onex_setup_effect.dplus_support import settle, start
from tests.unit.nodes.node_onex_setup_effect.test_provider_add_window_omn26620 import (
    _app,
)

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

WORDS = tui_design().words
EXAMPLES = (
    ("Ollama", "http://localhost:11434"),
    ("LM Studio", "http://localhost:1234"),
    ("vLLM", "http://localhost:8000"),
    ("llama.cpp", "http://localhost:8080"),
)


async def _window(pilot: object, made: object, provider: str) -> KeyScreen:
    await start(pilot)
    backend = made._runner  # type: ignore[attr-defined]
    made.push_screen(  # type: ignore[attr-defined]
        KeyScreen(provider, change=False, runner=backend, list_models=None)
    )
    await settle(pilot)
    screen = made.screen  # type: ignore[attr-defined]
    assert isinstance(screen, KeyScreen)
    return screen


async def test_p1_the_local_provider_window_shows_the_examples() -> None:
    made, _backend = _app()
    async with made.run_test(size=(140, 40)) as pilot:
        screen = await _window(pilot, made, "local")
        shown = str(screen.query_one("#ks-examples", Static).render())
        for name, address in EXAMPLES:
            assert re.search(rf"{re.escape(name)}\s+{re.escape(address)}", shown), shown
        assert "Another machine" in shown
        assert "/v1" not in shown
        # Greyed, as the hint above it.
        assert (
            screen.query_one("#ks-examples").styles.color
            == screen.query_one("#ks-hint").styles.color
        )


async def test_p2_control_a_hosted_provider_shows_no_examples() -> None:
    made, _backend = _app()
    async with made.run_test(size=(140, 40)) as pilot:
        screen = await _window(pilot, made, "openrouter")
        assert not screen.query("#ks-examples")


async def test_p3_the_examples_and_the_test_button_fit_80x24() -> None:
    made, _backend = _app()
    async with made.run_test(size=(80, 24)) as pilot:
        screen = await _window(pilot, made, "local")
        for widget in (
            screen.query_one("#ks-examples", Static),
            screen.query_one("#ks-save", Button),
        ):
            region = widget.region
            assert region.height > 0, widget
            assert region.bottom <= 24, (widget, region)


def test_p4_no_example_names_a_real_machine() -> None:
    text = WORDS["local_examples"] + WORDS["card_local"]
    assert not re.search(
        r"\.ts\.net|\b100\.\d+\.\d+\.\d+|\b192\.168\.|\b10\.\d+\.\d+\.\d+", text
    )
    hosts = set(re.findall(r"https?://(<[^>]+>|[^/:\s]+)", text))
    assert hosts <= {"localhost", "<its name or address>"}, hosts


def test_p5_the_card_says_where_a_local_provider_can_run() -> None:
    assert WORDS["card_local"] == (
        "Any server that speaks the OpenAI API, on this computer, your network or "
        "your tailnet. Nothing is sent anywhere else."
    )
