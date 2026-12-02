# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The start_worker step becomes one lab work unit; one per workflow, under the lane cap."""

from __future__ import annotations

import pytest
from omnibase_core.models.lane_work import ModelLaneWorkChange

from omnimarket.nodes.node_lab_work_unit_effect.models.model_lab_work_unit import (
    ModelLabWorkUnitRequest,
)
from omnimarket.nodes.node_lane_work_orchestrator.event_topics import (
    ROLE_WORKER_START,
    topic_for,
)

from .rig_lane_work import Rig

pytestmark = pytest.mark.unit


def _units(rig: Rig) -> list[ModelLabWorkUnitRequest]:
    return [
        ModelLabWorkUnitRequest.model_validate(out.payload)
        for result in rig.results
        for out in result.published
        if out.role == ROLE_WORKER_START
    ]


def test_start_publishes_one_worker_unit_on_the_lab_run_topic() -> None:
    rig = Rig()
    rig.send("start", worker_tier="claude-medium")
    units = _units(rig)
    assert len(units) == 1
    unit = units[0]
    assert unit.lane == "lw-omninode-ai-omnimarket-7-1"
    assert unit.argv[:3] == ["onex", "run-node", "node_remote_lane_start_orchestrator"]
    assert unit.argv[unit.argv.index("--lane") + 1] == unit.lane
    assert unit.argv[unit.argv.index("--model") + 1] == "sonnet"
    assert "claude-login" in unit.need_tools
    assert (
        topic_for(ROLE_WORKER_START) == "onex.cmd.omnimarket.lab-work-unit-requested.v1"
    )


def test_a_second_start_for_the_same_change_starts_no_second_worker() -> None:
    rig = Rig()
    rig.send("start", worker_tier="claude-medium")
    rig.send("start", worker_tier="claude-medium")
    assert len(_units(rig)) == 1


def test_the_lane_cap_refuses_a_start_with_no_worker() -> None:
    rig = Rig()
    cap = rig.orchestrator._overlay.worker_start.max_live_workers
    for number in range(100, 100 + cap):
        other = Rig(
            orchestrator=rig.orchestrator,
            change=ModelLaneWorkChange(
                owner="OmniNode-ai",
                repo="omnimarket",
                pr_number=number,
                ticket="OMN-26721",
            ),
        )
        other.send("start", worker_tier="claude-medium", input_id=f"cap-{number}")
        assert len(_units(other)) == 1
    over = Rig(orchestrator=rig.orchestrator)
    result = over.send("start", worker_tier="claude-medium", input_id="cap-over")
    assert result.outcome == "refused"
    assert (result.refusal or "").startswith("lane_cap_reached")
    assert _units(over) == []
