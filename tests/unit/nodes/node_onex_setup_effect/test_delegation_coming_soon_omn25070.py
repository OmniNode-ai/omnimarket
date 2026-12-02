# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The Delegation tab shows only the agent that works today, Claude Code.

Operator 2026-12-01: "other than claude all coming soon", then "remove Coming
soon (19)".

Failure modes:
  C1  an agent that comes later has a row, a switch or its name on the page.
  C2  the Coming soon row, or the mark no row carries, is still shown.
  C3  one switched on before still counts as enabled though it has no switch.
"""

from __future__ import annotations

import json

import pytest

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_toggle import ToggleSwitch
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from tests.unit.nodes.node_onex_setup_effect import tabs_redesign_support as sup

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("size", sup.SIZES)
async def test_only_claude_code_is_on_the_page(size: tuple[int, int]) -> None:
    """C1, C2, C3."""
    cli_tui.AgentStore._path.parent.mkdir(parents=True, exist_ok=True)
    cli_tui.AgentStore._path.write_text(json.dumps({"kilo": True, "codex": True}))
    app = sup.app(delegation="off")
    async with app.run_test(size=size) as pilot:
        await sup.open_tab(pilot, app, "delegation")
        keys = [s.name for s in app.screen.query(ToggleSwitch)]
        legend = app.screen.query_one("#dlegend").display
        text = sup.screen_text(app)
    assert keys == ["claude_code"], keys
    assert legend is False
    assert "0/1 enabled" in text, text
    assert "Coming soon" not in text, text
    later = [a.name for a in tui_design().delegation.agents if a.soon]
    assert len(later) == 19, later
    assert not [n for n in later if n in text and n not in ("Pi", "Amp")], text
