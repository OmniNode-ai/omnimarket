# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23 items 20 and 21 (AC132, AC133): the first run.

Failure modes this catches:
- item 20: the "no providers" sentence sits in the narrow name column of a
  one-row-high table row and is cut ("No providers adde"); a provider not added
  yet says only "enter adds it" and not where its key goes.
- item 21: the first-launch tip says the same thing whatever the setup state, so
  a person with nothing set up is never told where to start; the Setup Guide
  shows only at 40 rows or more and names four tabs with no state.
"""

from __future__ import annotations

from typing import Any

import pytest

from omnimarket.nodes.node_onex_setup_effect.cli_tui import (
    ModelTuiSelection,
    ModelTuiStatus,
    OnexTui,
)
from tests.unit.nodes.node_onex_setup_effect import dplus_support as sup
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    app,
    command,
    one,
    screen_lines,
    screen_text,
    start,
)

SIZES = ((80, 24), (120, 34))
NONE_YET = "No providers yet. Pick one below and press enter."


@pytest.mark.parametrize("size", SIZES)
async def test_no_providers_yet_spans_the_row_uncut(size: tuple[int, int]) -> None:
    the_app = app(chosen=ModelTuiSelection)
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "config")
        lines = screen_lines(the_app)
        assert any(NONE_YET in line for line in lines), "\n".join(lines)
        assert "No providers adde" not in "\n".join(lines).replace(NONE_YET, "")


@pytest.mark.parametrize("size", SIZES)
async def test_a_provider_not_added_yet_says_where_its_key_goes(
    size: tuple[int, int],
) -> None:
    the_app = app(chosen=ModelTuiSelection)
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "config")
        provider = the_app.screen.current()
        assert provider == "anthropic", provider
        said = " ".join(str(one(the_app, "#details").render()).split())
        assert "Create a key at platform.claude.com/settings/keys." in said, said
        assert "Your key is sent only to api.anthropic.com." in said, said
        assert "Its models are read once your key is in." in said, said
        assert "enter adds it" in said, said


def _first_run(models: int, delegation: str) -> OnexTui:
    """A first launch whose setup read says ``models`` and ``delegation``."""

    async def status() -> ModelTuiStatus:
        return ModelTuiStatus(
            model="Qwen3.8-27B" if models else None,
            models=models,
            delegation=delegation,  # type: ignore[arg-type]
            hooks={"prompt_hook": "installed"} if delegation == "hook" else {},
            signed_in=True,
            account="sample.person@example.test",
        )

    async def load_usage() -> Any:
        return sup.no_usage()

    return OnexTui(
        root=sup._root,
        runner=sup.Backend(),
        load_status=status,
        load_usage=load_usage,
    )


STATES = (
    # Amended 2026-12-06 (OMN-26620, operator ruling: /config and /model only): the command is /config or /model; /providers and /models are no longer commands.
    (0, "off", "Start here: type /config to add a provider and its key."),
    (
        2,
        "off",
        "Next: type /delegation and turn it on, so Claude Code can use your models.",
    ),
    (2, "hook", "Type a task and press enter, or keep working in Claude Code."),
)


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize(("models", "delegation", "tip"), STATES)
async def test_the_first_tip_follows_the_setup_state(
    size: tuple[int, int], models: int, delegation: str, tip: str
) -> None:
    the_app = _first_run(models, delegation)
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        shown = screen_text(the_app)
        assert tip in shown, shown
        assert "try /config or /doctor" not in shown


GUIDE = (
    (
        0,
        "off",
        # Amended 2026-12-06 (OMN-26620, operator ruling: /config and /model only): the command is /config or /model; /providers and /models are no longer commands.
        ("1 Add a provider  /config  ○", "2 Turn on delegation  /delegation  ○"),
    ),
    (
        2,
        "off",
        # Amended 2026-12-06 (OMN-26620, operator ruling: /config and /model only): the command is /config or /model; /providers and /models are no longer commands.
        ("1 Add a provider  /config  ✓", "2 Turn on delegation  /delegation  ○"),
    ),
    (
        2,
        "hook",
        # Amended 2026-12-06 (OMN-26620, operator ruling: /config and /model only): the command is /config or /model; /providers and /models are no longer commands.
        ("1 Add a provider  /config  ✓", "2 Turn on delegation  /delegation  ✓"),
    ),
)


@pytest.mark.parametrize(("models", "delegation", "steps"), GUIDE)
async def test_the_setup_guide_shows_at_34_rows_with_each_steps_state(
    models: int, delegation: str, steps: tuple[str, str]
) -> None:
    the_app = _first_run(models, delegation)
    async with the_app.run_test(size=(120, 34)) as pilot:
        await start(pilot)
        shown = screen_text(the_app)
        for step in steps:
            assert step in shown, shown
        assert "3 Use Claude Code as usual" in shown, shown
        # The guide, the diagram and the tip all fit above the prompt.
        prompt = one(the_app, "#prompt")
        assert prompt.region.bottom <= 34
