# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Dashboard (OMN-26620 AC77): a state that cannot be read.

Failure mode:
  D3  the page says nothing, shows the raw answer, or gives the fix twice.
"""

from __future__ import annotations

import pytest

from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    Backend,
    app,
    command,
    offline,
    panels,
    replies,
    start,
    text_in,
)

__all__ = ["offline"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]


async def test_unreadable_status_names_problem_and_refresh() -> None:
    """R6. An invalid status gets the approved failure wording and one fix."""
    backend = Backend(by_command={**replies(), ("dashboard", "status"): "{}"})
    the_app = app(backend)
    async with the_app.run_test(size=(120, 34)) as pilot:
        await start(pilot)
        await command(pilot, "dashboard")
        card = text_in(the_app, panels(the_app)["Local dashboard"])
        assert "Not working: dashboard status unavailable" in card
        assert card.count("Press r to refresh.") == 1
