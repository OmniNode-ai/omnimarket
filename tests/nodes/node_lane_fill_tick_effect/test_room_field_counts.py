# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Each queue room field no run supports yet is named in the contract and counted by the fill pass (OMN-28830)."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_lab_fill_temporal_effect import (
    runtime_lane_queue_fill as fill,
)
from omnimarket.nodes.node_lane_fill_tick_effect.handlers import handler_fill_lane_plan
from tests.helpers.operating_limits import QUEUE_ROOM_LIMITS
from tests.nodes.node_lane_fill_tick_effect.test_fill_tick_rows_limit_fence_omn19998 import (
    _limits,
    _line,
    _Pass,
)

pytestmark = pytest.mark.unit


def _declared() -> set[str]:
    lane_queue_section = yaml.safe_load(fill.CONTRACT.read_text())["lane_queue"]
    return set(lane_queue_section["room_limits_not_measured"])


def _counts(lab: _Pass) -> dict[str, dict[str, object]]:
    stored = lab.queue.document(handler_fill_lane_plan.NOT_MEASURED_KEY)
    assert stored is not None
    return dict(yaml.safe_load(stored))


def test_every_named_field_is_a_field_of_the_record() -> None:
    declared = _declared()

    assert declared
    assert declared <= set(QUEUE_ROOM_LIMITS)


def test_two_passes_count_every_named_field_in_the_queue_store(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    lab = _Pass(tmp_path, "".join(_line(f"q-{n}", n) for n in range(1, 5)))
    lab.run(_limits({"max_parallel": 2}, room=dict(QUEUE_ROOM_LIMITS)))
    first = _counts(lab)

    lab.run(_limits({"max_parallel": 2}, room=dict(QUEUE_ROOM_LIMITS)))
    second = _counts(lab)

    assert set(first) <= _declared()
    assert _declared() - {"clock_skew_seconds"} <= set(first)
    assert first["max_attempts"]["passes"] == 1
    assert second["max_attempts"]["passes"] == 2
    assert second["max_attempts"]["since"] == first["max_attempts"]["since"]
    assert "lane-fill NOT-MEASURED {" in capsys.readouterr().err
