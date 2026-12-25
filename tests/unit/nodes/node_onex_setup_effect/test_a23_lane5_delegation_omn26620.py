# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23, item 39 (AC151): Delegation is inset like the other
pages; Recent tasks caps the title column; an unknown cost shows "-".

Failure modes:
  D39a  at 80x24 the page starts at column 0, touching the edge.
"""

from __future__ import annotations

import pytest

from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    app,
    command,
    offline,
    one,
    screen_lines,
    start,
)

__all__ = ["offline"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]


@pytest.mark.parametrize("size", [(80, 24), (120, 34), (200, 50)])
@pytest.mark.parametrize("theme", ["onex-dark", "onex-light", "ansi-dark"])
async def test_delegation_is_inset_like_models(
    size: tuple[int, int], theme: str
) -> None:
    """D39a: every panel row leaves column 0 blank, as Models does."""
    for page in ("model", "delegation"):
        the_app = app()
        async with the_app.run_test(size=size) as pilot:
            await start(pilot, theme)
            await command(pilot, page)
            lines = screen_lines(the_app)
            hint_y = one(the_app, "#hint").region.y
            body = lines[5:hint_y]
            touching = [y for y, ln in enumerate(body, 5) if ln[:1].strip()]
            assert not touching, (page, touching, body[touching[0] - 5])
            # Amended 2026-12-06 (OMN-26620 Amendment 23, item 2): at 80x24 the
            # Models Details sit below the fold, so the inset frame looked for
            # includes Order's top border on row 4.
            assert any(ln[1:2] == "╭" for ln in lines[4:hint_y]), (page, body)
