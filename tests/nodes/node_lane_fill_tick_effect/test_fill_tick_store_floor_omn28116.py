# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The fill-tick's floor and ceiling come from the settings store record ``lane_queue_limits`` when it holds them.

Every test runs ``main``, the CronJob's own entry, with the command line naming floor 30 and ceiling 40.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from omnimarket.models.lane_settlement import ModelOpenClaim
from tests.nodes.node_lane_fill_tick_effect.test_fill_tick_rows_limit_fence_omn19998 import (
    _limits,
    _line,
    _Pass,
)

pytestmark = pytest.mark.unit


def _running(count: int) -> tuple[ModelOpenClaim, ...]:
    at = datetime(2026, 12, 20, 23, 0, tzinfo=UTC)
    return tuple(
        ModelOpenClaim(
            lane=f"r-{n}",
            at=at,
            host="host-a",
            run=f"rlane-r-{n}",
            ticket=f"OMN-{1000 + n}",
        )
        for n in range(count)
    )


@pytest.mark.parametrize(
    ("held", "floor", "ceiling", "floor_source", "ceiling_source"),
    [
        ({}, 30, 40, "command-line", "command-line"),
        ({"min_lanes": 36}, 36, 40, "store", "command-line"),
        ({"max_lanes": 35}, 30, 35, "command-line", "store"),
        ({"min_lanes": 38, "max_lanes": 39}, 38, 39, "store", "store"),
        ({"max_lanes": 34}, 30, 34, "command-line", "store"),
    ],
)
def test_the_store_holds_the_floor_and_ceiling(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    held: dict[str, int],
    floor: int,
    ceiling: int,
    floor_source: str,
    ceiling_source: str,
) -> None:
    lab = _Pass(tmp_path, "".join(_line(f"q-{n}", n) for n in range(1, 4)))
    lab.running = _running(34)
    assert lab.run(_limits({"max_parallel": 1, **held})) == 0
    first = capsys.readouterr().out.splitlines()[0]
    assert f" floor={floor} ceiling={ceiling} " in first
    assert f"floor-source={floor_source} ceiling-source={ceiling_source}" in first
    assert bool(lab.sent) is (ceiling > 34), (
        "a pass places only under the ceiling in force"
    )


def test_a_stored_running_limit_under_the_command_line_ceiling_is_named_store(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    lab = _Pass(tmp_path, _line("q-1", 1))
    assert lab.run(_limits({"max_parallel": 1, "max_lanes": 52})) == 0
    first = capsys.readouterr().out.splitlines()[0]
    assert " ceiling=40 " in first, "the placement settings' max_running_lanes binds"
    assert "ceiling-source=store" in first
