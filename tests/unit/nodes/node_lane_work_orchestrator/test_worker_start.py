# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The start_worker step becomes one lab work unit; one per workflow, under the lane cap."""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest
from omnibase_core.models.lane_work import ModelLaneWorkChange

from omnimarket.models.overlay_documents.model_lane_work_orchestrator_overlay import (
    load_orchestrator_overlay,
)
from omnimarket.nodes.node_lab_work_unit_effect.models.model_lab_work_unit import (
    ModelLabWorkUnitRequest,
)
from omnimarket.nodes.node_lane_work_orchestrator.event_topics import (
    ROLE_WORKER_START,
    topic_for,
)
from omnimarket.nodes.node_lane_work_orchestrator.models.model_lane_work_ingress import (
    ModelLaneWorkIngress,
)

from .rig_brief_chain import ContractBus
from .rig_lane_work import (
    TEST_WORKER_SETTINGS,
    Rig,
    make_orchestrator,
    worker_ready_overlay,
)

pytestmark = pytest.mark.unit


def _units(rig: Rig) -> list[ModelLabWorkUnitRequest]:
    """The launch units the start step published: the start's brief request carried through the brief
    node and the brief writer (over the contracts' topics), so a unit appears only once the file is written."""
    bus = ContractBus(rig.orchestrator)
    for result in rig.results:
        bus.emit(result)
    bus.run()
    return [
        ModelLabWorkUnitRequest.model_validate(d.payload) for d in bus.launch_units()
    ]


def _briefed_rig(tmp_path: Path) -> Rig:
    overlay = worker_ready_overlay(brief_path=str(tmp_path / "briefs"))
    return Rig(orchestrator=make_orchestrator(overlay=overlay))


def test_start_publishes_one_worker_unit_on_the_lab_run_topic(tmp_path: Path) -> None:
    rig = _briefed_rig(tmp_path)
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


def test_a_second_start_for_the_same_change_starts_no_second_worker(
    tmp_path: Path,
) -> None:
    rig = _briefed_rig(tmp_path)
    rig.send("start", worker_tier="claude-medium")
    rig.send("start", worker_tier="claude-medium")
    assert len(_units(rig)) == 1


def test_the_lane_cap_refuses_a_start_with_no_worker(tmp_path: Path) -> None:
    rig = _briefed_rig(tmp_path)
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


def _launch_receipt(rig: Rig, **fields: object) -> object:
    """The lab work unit result for the start_worker action, as the intake handler shapes it."""
    action = rig.outstanding("start_worker")
    assert action is not None
    assert rig.workflow_id is not None
    payload = {"action_id": action, "head_sha": None, **fields}
    status = payload.get("status")
    return rig.orchestrator.handle(
        ModelLaneWorkIngress(
            correlation_id=uuid4(),
            workflow_id=rig.workflow_id,
            result_kind="lab_work_unit_result",
            payload=payload,
            input_id=f"lab-{action}-{status}",
        )
    )


def test_the_launch_argv_takes_the_sha_and_host_paths_from_the_settings(
    tmp_path: Path,
) -> None:
    rig = _briefed_rig(tmp_path)
    rig.send("start", worker_tier="claude-medium")
    unit = _units(rig)[0]
    assert unit.commit_sha == TEST_WORKER_SETTINGS["commit_sha"]
    for key, flag in (
        ("start_overlay_path", "--overlay"),
        ("ledger_path", "--ledger"),
        ("pool_snapshot_path", "--pool-snapshot"),
    ):
        assert unit.argv[unit.argv.index(flag) + 1] == TEST_WORKER_SETTINGS[key]
    # The brief directory is the settings store's; the launch reads the file written under it.
    brief = Path(unit.argv[unit.argv.index("--brief") + 1])
    assert brief.parent == tmp_path / "briefs"
    assert brief.is_file()


def test_a_start_with_the_sha_or_a_host_path_unset_is_refused_with_no_worker() -> None:
    bare = load_orchestrator_overlay()
    assert bare.worker_start.unset() == (
        "commit_sha",
        "start_overlay_path",
        "ledger_path",
        "pool_snapshot_path",
        "brief_path",
    )
    rig = Rig(orchestrator=make_orchestrator(overlay=bare))
    result = rig.send("start", worker_tier="claude-medium")
    assert result.outcome == "refused"
    assert (result.refusal or "").startswith("worker_start_unset")
    assert "commit_sha" in (result.refusal or "")
    assert _units(rig) == []


def test_a_launch_that_failed_ends_the_workflow_at_once_with_its_own_failure() -> None:
    rig = Rig()
    rig.send("start", worker_tier="claude-medium")
    assert rig.name == "awaiting_worker"
    result = _launch_receipt(
        rig,
        status="failed",
        exit_code=2,
        detail="placement refused: no pool host has claude-login",
    )
    assert rig.name == "blocked"
    assert result.outcome == "transition"
    terminal = [out.payload for out in result.published if out.role == "terminal"]
    assert len(terminal) == 1
    assert terminal[0]["reason"] == "worker_never_started"
    assert "placement refused: no pool host has claude-login" in str(
        terminal[0]["decision_needed"]
    )
    assert "exit 2" in str(terminal[0]["decision_needed"])


def test_a_launch_receipt_that_completed_keeps_the_workflow_waiting_for_the_worker() -> (
    None
):
    rig = Rig()
    rig.send("start", worker_tier="claude-medium")
    result = _launch_receipt(rig, status="completed", exit_code=0)
    assert result.outcome == "acknowledged"
    assert rig.name == "awaiting_worker"
    rig.send("worker_started", lane_name="lane-x")
    assert rig.name == "confirming_claim"


def test_a_completed_launch_with_a_nonzero_exit_is_a_failed_launch() -> None:
    rig = Rig()
    rig.send("start", worker_tier="claude-medium")
    _launch_receipt(
        rig, status="completed", exit_code=1, output_tail="no claim written"
    )
    assert rig.name == "blocked"


def test_a_launch_receipt_after_the_worker_started_folds_nothing() -> None:
    rig = Rig()
    rig.send("start", worker_tier="claude-medium")
    action = rig.outstanding("start_worker")
    rig.send("worker_started", lane_name="lane-x")
    assert action is not None
    assert rig.workflow_id is not None
    late = rig.orchestrator.handle(
        ModelLaneWorkIngress(
            correlation_id=uuid4(),
            workflow_id=rig.workflow_id,
            result_kind="lab_work_unit_result",
            payload={"action_id": action, "status": "failed", "exit_code": 1},
            input_id="late-launch",
        )
    )
    assert late.outcome == "acknowledged"
    assert rig.name == "confirming_claim"
