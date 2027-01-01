# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The filler counts to the open places under the ceiling, not to the floor."""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.nodes.node_lane_fill_tick_effect.runtime_fill_tick import main
from tests.nodes.node_lane_fill_tick_effect.test_lane_fill_tick import (
    T0,
    _Lab,
    _settings,
)

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(("running", "places"), [(29, 11), (35, 5), (40, 0)])
def test_the_room_is_the_open_places(tmp_path: Path, running: int, places: int) -> None:
    """A dry run reads the room before the queue's worker count bounds what can start in time."""
    lab = _Lab(tmp_path, settings=_settings(ceiling=40), running=running)
    code = main(
        [
            "--state-dir",
            str(lab.state),
            "--plans-today-dir",
            str(lab.plans),
            "--min-lanes",
            "30",
            "--max-lanes",
            "40",
            "--dry-run",
        ],
        store=lab.store,
        environ={},
        read_lanes=lab._read_lanes,
        settle_lanes=lab._settle_lanes,
        make_placer=lab._make_placer,
        now=lambda: T0,
    )
    assert code == 0
    assert lab.kept()["room"] == places
