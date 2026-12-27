# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The start screen: the large welcome in a roomy terminal, the compact header in
a small one, with the full tips there only on the first launch. OMN-26620 AC2 (D5)
had the compact header at every size; the operator kept the large welcome on
2026-12-01 (YES ONEX-FIX-A, OMN-25070). Since 2026-12-24 (OMN-26620 AC217) every
window from 60x24 has the big logo until the first task (test_start_screen_omn26620_a32),
so "small" means a lower or a narrower one here.

Failure modes:
  D5-F1  the large welcome is drawn in a small terminal, or missing in a roomy one.
  D5-F2  the Setup Guide or the How it works diagram is drawn in a small terminal.
  D5-F3  the first-launch tips show again on a second launch.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from tests.unit.nodes.node_onex_setup_effect import tabs_redesign_support as sup
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import _Runner

pytestmark = pytest.mark.unit

_SMALL = [(80, 23), (59, 30)]


@pytest.fixture(autouse=True)
def _launches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli_tui.LaunchStore, "_path", tmp_path / "launches")


async def _start(size: tuple[int, int]) -> tuple[str, int]:
    app = sup.app(_Runner([]))
    async with app.run_test(size=size) as pilot:
        await sup.settle(pilot)
        shown = sup.screen_text(app)
        header = app.query_one("#header")
        summary = app.query_one("#summary")
        assert header.display
        assert summary.display
        assert not app.query_one("#welcome").display
        rows = header.region.height + summary.region.height
        return shown, rows


@pytest.mark.parametrize("size", _SMALL)
async def test_the_start_screen_is_the_compact_header(size: tuple[int, int]) -> None:
    shown, rows = await _start(size)
    design = tui_design()
    assert rows <= 4, (rows, shown)
    # Amended 2026-12-06 (OMN-26620, operator design 2026-12-06: welcome cards and tab icons): a small terminal draws the Setup guide cards and the one-line How it works under the compact header; the large headline stays away.
    assert design.welcome.headline not in shown, shown
    assert design.welcome.guide.title in shown, shown
    assert "your task → onex →" in shown, shown


@pytest.mark.parametrize("size", _SMALL)
async def test_the_tips_show_on_the_first_launch_only(size: tuple[int, int]) -> None:
    # Amended 2026-12-06 (OMN-26620 Amendment 23, item 21): the first tip follows
    # the setup state; models and delegation on read as ready (AC133).
    # Amended 2026-12-06 (OMN-26620, screen review R1-10): the next-step line shows on every launch, not the first only.
    tips = tui_design().words["next_ready"]
    first, _ = await _start(size)
    second, _ = await _start(size)
    assert tips in first, first
    assert tips in second, second


@pytest.mark.parametrize("size", [(120, 40), (140, 40)])
async def test_a_roomy_terminal_gets_the_large_welcome(size: tuple[int, int]) -> None:
    """D5-F1."""
    app = sup.app(_Runner([]))
    async with app.run_test(size=size) as pilot:
        await sup.settle(pilot)
        assert app.query_one("#welcome").display
        assert not app.query_one("#header").display
        assert tui_design().welcome.headline in sup.screen_text(app)
