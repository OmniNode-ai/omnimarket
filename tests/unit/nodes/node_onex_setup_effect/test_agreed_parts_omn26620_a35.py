# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The agreed parts of the start screen and of each page are there, whole, in a small and in
a large window (OMN-26620 AC2, AC12, AC14, AC164).

Failure modes, listed before the tests:

  P1  a card, an outcome, the next step or the prompt is cut off or left out in one of the two
      windows, on the first start or on a later one.
  P2  a page loses a part, or cuts it, in one of the two windows.
  P3  "every command" is promised again.
  P4  a provider that is added in the data is not offered, stands at the end instead of in the
      order of the letters, or before the ones that are set up.
  P5  the search does not narrow the list in a small window.
  P6  a sentence about Docker says what is wrong and not what to do.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_onex_setup_effect.models import model_setup_provider_traits
from omnimarket.nodes.node_onex_setup_effect.models.model_setup_provider_traits import (
    setup_provider_traits,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    GEMINI,
    QWEN,
    Backend,
    app,
    command,
    offline,
    one,
    replies,
    screen_lines,
    screen_text,
    settle,
    start,
    until,
)
from tests.unit.nodes.node_onex_setup_effect.test_pages_without_numbers_omn26620_a31 import (
    REPORT,
)
from tests.unit.nodes.node_onex_setup_effect.test_start_screen_omn26620_a32 import _logo

__all__ = ["offline", "pytestmark"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

WINDOWS = [(80, 24), (140, 40)]
TABS = ("Providers", "Models", "Delegation", "Dashboard", "Docker")
PAGES = {
    "config": (
        *TABS,
        "Your providers",
        "OpenRouter          3 models   ● 1 of 3 not working",
        "Local Provider      1 model    ● Ready",
        "AVAILABLE TO ADD",
        "Anthropic",
        "aion-labs/aion-2.0: its last test failed.",
        "enter models · t test · ctrl+k change key · x remove · esc back · ? keys",
    ),
    "model": (
        *TABS,
        "#  Model                  Provider    Price / 1M     Status",
        f"1  {QWEN:<23}Local       $0             ● Ready",
        "2  aion-labs/aion-3.0     OpenRouter  $3.00 / $6.00  ● Not tested",
        f"3  {GEMINI:<23}OpenRouter  $0.08 / $0.30  ● Ready",
        "1 is your pick. If it fails, 2 is tried, then 3, then Claude Code.",
        "SKIPPED: NOT WORKING",
        "aion-labs/aion-2.0     OpenRouter  $0.80 / $1.60  ● Not working",
        "enter make 1st · t test · x remove",
        "esc back · ? keys",
    ),
    "delegation": (
        *TABS,
        "Delegation is on",
        "│ ON    ████ │",
        "Claude Code sends tasks to your models through the onex",
        f"Tasks try {QWEN} first.",
        "Models ▸",
        "Your tasks and savings are on the dashboard.",
        "Dashboard ▸",
        "space turn off · esc back · ? keys",
    ),
    "dashboard": (
        *TABS,
        "Local dashboard",
        "● Running since",
        "http://127.0.0.1:8765",
        "enter open in browser  ·  s stop",
        "Cloud",
        "Open dash.omninode.ai",
        "enter open · c open cloud · s stop · esc back · ? keys",
    ),
    "doctor": (
        "Setup check",
        "2 need attention · 4 passed",
        "! needs attention  Local model     no answer  Fix: run onex update, then",
        "/doctor again.",
        "! needs attention  OpenRouter      1 of 3 not working  Fix: run /model.",
        "✓ ok               Python          version 3.12",
        "✓ ok               Sign-in         signed in",
        "✓ ok               Delegation      on",
        "✓ ok               Local provider  Ready",
    ),
    "metering": ("a-model", "another-model", "$2.25"),
    "": (
        "/config       providers, keys and models",
        "/model        pick the model to try first",
        "/delegation   Claude Code on or off",
        "/dashboard    open the local dashboard",
        "/docker       start the self-hosted stack",
        "/doctor       check your setup",
        "↓ 8 more",
    ),
}


@pytest.mark.parametrize("window", WINDOWS)
async def test_ac2_the_start_screen_has_all_its_parts(window: tuple[int, int]) -> None:
    """P1: the tips show on the first start only."""
    for _ in ("the first start", "a later start"):
        made = app()
        async with made.run_test(size=window) as pilot:
            await start(pilot)
            await settle(pilot, 6)
            shown = screen_text(made)
            assert _logo(made), shown
            for number, step, how in (
                ("①", "Add provider", "/config"),
                ("②", "Choose models", "/model"),
                ("③", "Turn on delegation", "/delegation"),
                ("④", "Use Claude Code", "code as usual"),
            ):
                for part in (number, step, how):
                    assert part in shown, shown
                if window == (80, 24):  # one line for each card
                    (line,) = (row for row in screen_lines(made) if number in row)
                    assert line.index(step) < line.index(how), shown
            for outcome in ("ower cost", "aster", "ight model"):
                assert outcome in shown, shown
            assert "You're set. Use Claude Code as usual." in shown, shown
            prompt = one(made, "#prompt").region
            assert prompt.height == 1
            assert prompt.bottom < window[1], shown
            assert screen_lines(made)[-1].lstrip().startswith("Local"), shown


@pytest.mark.parametrize("window", WINDOWS)
@pytest.mark.parametrize("page", PAGES)
async def test_ac12_a_page_has_all_its_parts(
    page: str, window: tuple[int, int]
) -> None:
    """P2, P3."""
    answers = {**replies(), ("metering", "--json"): json.dumps(REPORT)}
    made = app(Backend(by_command=answers))
    async with made.run_test(size=window) as pilot:
        await start(pilot)
        if page:
            await command(pilot, page)
        else:
            await pilot.press("slash")
        await until(pilot, lambda: PAGES[page][-1] in screen_text(made))
        await settle(pilot, 4)
        shown = screen_text(made)
        assert [part for part in PAGES[page] if part not in shown] == [], shown
        assert "every command" not in shown.lower()


@pytest.fixture
def one_more() -> Iterator[None]:
    """One more entry in the data of the providers, and no change of code."""
    real = yaml.safe_load

    def with_one(text: Any) -> Any:
        read = real(text)
        read["picker"].append(
            {"provider": "middlewood", "label": "Middlewood", "hint": "Create a key."}
        )
        return read

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(model_setup_provider_traits.yaml, "safe_load", with_one)
        setup_provider_traits.cache_clear()
        setup_provider_traits()
    yield
    setup_provider_traits.cache_clear()


@pytest.mark.parametrize("window", WINDOWS)
async def test_ac14_a_provider_in_the_data_is_offered_in_its_place(
    one_more: None, window: tuple[int, int]
) -> None:
    """P4, P5."""
    made = app()

    def names() -> list[str]:
        """The names in the list, from the top."""
        rows = [row[2:60].strip(" │▌") for row in screen_lines(made)]
        labels = {one.label for one in setup_provider_traits().offered()}
        known = {*labels, "Local Provider", "OpenRouter", "AVAILABLE TO ADD"}
        return [name for row in rows if (name := row.split("  ")[0]) in known]

    async with made.run_test(size=window) as pilot:
        await start(pilot)
        await command(pilot, "config")
        await until(pilot, lambda: "AVAILABLE TO ADD" in screen_text(made))
        await settle(pilot, 6)
        yours, rest = names()[:3], names()[3:]
        assert yours == ["OpenRouter", "Local Provider", "AVAILABLE TO ADD"]
        assert "Middlewood" in rest, screen_text(made)
        assert rest == sorted(rest, key=str.casefold)
        await pilot.press(*"middle")
        await settle(pilot, 6)
        assert names() in (["Middlewood"], ["AVAILABLE TO ADD", "Middlewood"]), (
            screen_text(made)
        )


@pytest.mark.parametrize(
    ("name", "fix"),
    [
        ("stack_docker_permission", "Ask for access to Docker, then try again."),
        ("stack_docker_off", "Start Docker, then try again."),
        ("stack_docker_timeout", "Start Docker, then try again."),
        ("stack_docker_quit_failed", "Quit it from the Docker menu."),
    ],
)
def test_ac164_a_sentence_about_docker_says_what_to_do(name: str, fix: str) -> None:
    """P6: other tests read which of these sentences a command shows."""
    assert str(tui_design().words[name]).endswith(fix)
