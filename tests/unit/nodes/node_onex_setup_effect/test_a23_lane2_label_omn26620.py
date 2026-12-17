# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23, item 19 (AC131): a model added by URL shows the catalogue's name.

Failure mode: ``onex models add local --url ... --key ...`` stores the provider as
``openai_compatible``; the onex TUI had no picker row for that id, so its label
fell back to the raw id and customers read "openai_compatible". The catalogue's
own label is "OpenAI-compatible" (OMN-27629, PROVIDERS-10-A: a keyed server is
OpenAI-compatible; "Local Provider" is the keyless local id), used everywhere.
"""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_onex_setup_effect import cli_tui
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

__all__ = ["offline"]
pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]


def test_a_provider_with_no_picker_row_still_gets_the_catalogue_label() -> None:
    assert cli_tui._label("openai_compatible") == "OpenAI-compatible"
    # Control: an id the catalogue does not name stays as it is.
    assert cli_tui._label("no-such-provider-xyz") == "no-such-provider-xyz"


async def test_the_models_table_names_a_url_added_model_by_the_catalogue_label() -> (
    None
):
    entry = model_entry(
        "my-model", provider="openai_compatible", url="http://192.0.2.10:8000"
    ).model_copy(update={"provider_label": None})
    made = app(Backend(), chosen=lambda: ModelTuiSelection(entries=(entry,)))
    async with made.run_test(size=(120, 34)) as pilot:
        await start(pilot)
        # Amended 2026-12-06 (OMN-26620, operator ruling: /config and /model only): /model opens the Models page; /models is no longer a command.
        await command(pilot, "model")
        await settle(pilot)
        shown = screen_text(made)
        assert "openai_compatible" not in shown
        assert "OpenAI-compatible" in " ".join(shown.split())
