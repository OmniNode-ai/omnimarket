# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The landing workflow contract and the controller inventory (OMN-23393, rebuild piece 9).

The workflow contract composes one landing tick from existing nodes; every step must name a
node that exists and the command topic that node's own contract declares. The inventory maps
every controller function to an existing node, a node to build, or dead code; its counts must
match its rows, and every node an "exists" row names in omnimarket must exist. Every recorded
scenario tick (S1 to S20 and the later ones) must replay equal through the tick orchestrator.
"""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path
from uuid import uuid4

import pytest
import yaml

from omnimarket.nodes.node_pr_landing_tick_orchestrator.handlers.handler_pr_landing_tick_orchestrator import (
    HandlerPrLandingTickOrchestrator,
)
from omnimarket.nodes.node_pr_landing_tick_orchestrator.handlers.tick_ports import (
    InMemoryTickPublisher,
)
from omnimarket.nodes.node_pr_landing_tick_orchestrator.models.model_tick_orchestrator import (
    EnumTickMode,
    EnumTickStatus,
    ModelTickRequest,
    ModelTickSnapshot,
)

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[3]
NODES = REPO / "src" / "omnimarket" / "nodes"
WORKFLOW = (
    REPO
    / "src"
    / "omnimarket"
    / "contracts"
    / "landing_workflow"
    / "landing_workflow.v1.yaml"
)
INVENTORY = REPO / "docs" / "reference" / "landing_controller_inventory.yaml"
REPLAY = REPO / "tests" / "fixtures" / "pr_landing_tick_replay"
CLASSES = {"exists", "to_build", "dead"}
WHERE = {"omnimarket", "runtime", "private", "-"}


def _load(path: Path) -> dict[str, object]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _workflow() -> dict[str, object]:
    return _load(WORKFLOW)


def _rows() -> list[dict[str, object]]:
    rows = _load(INVENTORY)["rows"]
    assert isinstance(rows, list)
    return rows


def test_every_workflow_step_names_an_existing_node_and_its_own_command_topic() -> None:
    steps = _workflow()["steps"]
    assert isinstance(steps, list)
    assert steps
    for step in steps:
        contract = NODES / step["node"] / "contract.yaml"
        assert contract.is_file(), f"step {step['id']}: no node {step['node']}"
        topic = step.get("command_topic")
        if topic:
            assert topic in contract.read_text(encoding="utf-8"), (
                f"step {step['id']}: {step['node']} declares no topic {topic}"
            )


def test_the_workflow_writes_only_through_the_github_landing_effect() -> None:
    workflow = _workflow()
    writers = [s for s in workflow["steps"] if s["id"] == "write"]
    assert [s["node"] for s in writers] == ["node_pr_landing_github_effect"]
    assert workflow["overlay"]["keys"]["act_enabled"].startswith("false")


def test_the_post_decision_github_writes_are_a_step_on_the_github_landing_effect() -> (
    None
):
    """OMN-27675: the step that replaces the script's close, comment, retarget and re-run writes."""
    steps = {s["id"]: s for s in _workflow()["steps"]}
    assert "class_writes" in steps
    step = steps["class_writes"]
    assert step["node"] == "node_pr_landing_github_effect"
    contract = (NODES / step["node"] / "contract.yaml").read_text(encoding="utf-8")
    assert step["command_topic"] in contract
    for operation in (
        "close",
        "comment",
        "retarget",
        "rerun_cancelled_job",
        "rerun_summary_job",
        "rerun_check_copy",
    ):
        assert f"- name: {operation}\n" in contract, operation


def test_to_build_nodes_are_not_built_yet_and_private_nodes_are_not_in_omnimarket() -> (
    None
):
    workflow = _workflow()
    for item in workflow["to_build"]:
        node = item.get("node")
        if node:
            assert not (NODES / node).exists(), f"{node} exists: move it to steps"
        else:
            assert (NODES / item["host_node"] / "contract.yaml").is_file()
    for node in workflow["private_nodes_to_move"]:
        if node == "node_idle_slot_fill_effect":
            continue  # the omnimarket node exists; only the private copy's scope reads move
        assert not (NODES / node).exists(), f"{node} already moved: list it as a step"


def test_the_inventory_counts_match_its_rows_and_every_function_is_classed_once() -> (
    None
):
    inventory = _load(INVENTORY)
    rows = _rows()
    names = [str(r["function"]) for r in rows]
    assert len(names) == len(set(names)) == inventory["functions"]
    for row in rows:
        assert row["class"] in CLASSES, row
        assert row["where"] in WHERE, row
        assert re.fullmatch(r"\d+-\d+", str(row["lines"])), row
        assert str(row["maps_to"]).strip(), row
    by_class = Counter(str(r["class"]) for r in rows)
    by_where = Counter(str(r["where"]) for r in rows if r["class"] == "exists")
    counts = inventory["counts"]
    assert counts["exists"] == by_class["exists"]
    assert counts["to_build"] == by_class["to_build"]
    assert counts["dead"] == by_class["dead"]
    assert counts["exists_omnimarket"] == by_where["omnimarket"]
    assert counts["exists_runtime"] == by_where["runtime"]
    assert counts["exists_private_to_move"] == by_where["private"]


def test_every_node_an_inventory_row_names_exists_or_is_declared_by_the_workflow() -> (
    None
):
    workflow = _workflow()
    declared = {i["node"] for i in workflow["to_build"] if i.get("node")}
    private = set(workflow["private_nodes_to_move"])
    for row in _rows():
        for node in row["nodes"]:
            if row["where"] == "omnimarket" and row["class"] == "exists":
                assert (NODES / node / "contract.yaml").is_file(), (
                    row["function"],
                    node,
                )
            elif row["where"] == "private":
                assert node in private, (row["function"], node)
            elif row["class"] == "to_build":
                assert node in declared or (NODES / node).is_dir(), (
                    row["function"],
                    node,
                )


SCENARIOS = sorted(REPLAY.glob("*.json"))


def test_the_recorded_scenarios_s1_to_s20_are_all_present() -> None:
    numbers = {
        int(m.group(1))
        for p in SCENARIOS
        if (m := re.match(r"scenario_s(\d+)", p.name))
    }
    assert set(range(1, 21)) <= numbers


@pytest.mark.parametrize("path", SCENARIOS, ids=[p.stem for p in SCENARIOS])
def test_every_recorded_tick_replays_equal_through_the_workflow(path: Path) -> None:
    snapshot = ModelTickSnapshot.model_validate_json(path.read_text(encoding="utf-8"))
    publisher = InMemoryTickPublisher()
    result = HandlerPrLandingTickOrchestrator(publisher=publisher).handle(
        ModelTickRequest(
            correlation_id=uuid4(),
            mode=EnumTickMode.OBSERVE,
            facts=snapshot.facts,
            recorded_decision=snapshot.decision,
            fair_share=snapshot.fair_share,
        )
    )
    assert result.status is EnumTickStatus.COMPARED
    assert result.equal is True, (
        f"{path.name} diverges on {[d.subject for d in result.divergences]}"
    )
    assert all(e.writes_performed == 0 for _, e in publisher.published)


def test_the_worker_spawn_step_replaces_the_controller_dispatch_and_rebuild_steps() -> (
    None
):
    """OMN-27680: the lease effect is a step with the command topic its own contract declares."""
    rows = _workflow()["steps"]
    assert isinstance(rows, list)
    steps = {s["id"]: s for s in rows}
    step = steps["worker_spawn"]
    assert step["node"] == "node_pr_landing_worker_lease_effect"
    assert (
        step["command_topic"]
        == "onex.cmd.omnimarket.pr-landing-worker-lease-requested.v1"
    )
    assert "dispatch_worker" in step["role"]
    assert "companion_rebuild" in step["role"]


def test_the_contract_heal_step_replaces_the_controller_step_with_its_own_topic() -> (
    None
):
    steps = [s for s in _workflow()["steps"] if s["id"] == "contract_heal"]
    assert [s["node"] for s in steps] == ["node_pr_landing_heal_effect"]
    contract = (NODES / "node_pr_landing_heal_effect" / "contract.yaml").read_text(
        encoding="utf-8"
    )
    assert steps[0]["command_topic"] in contract
    assert "contract_heals" in steps[0]["role"]


@pytest.mark.parametrize(
    ("step_id", "controller_step"),
    [
        ("window_heal", "window_heals"),
        ("merge_conflict_heal", "merge_conflict_heals"),
        ("autobind_redrive", "autobind_redrives"),
    ],
)
def test_the_heal_steps_replace_the_controller_steps_with_the_node_topic(
    step_id: str, controller_step: str
) -> None:
    steps = {s["id"]: s for s in _workflow()["steps"]}
    assert step_id in steps, f"the workflow has no {step_id} step"
    step = steps[step_id]
    assert step["node"] == "node_pr_landing_heal_effect"
    contract = (NODES / step["node"] / "contract.yaml").read_text(encoding="utf-8")
    assert step["command_topic"] in contract
    assert f"- operation: {step_id}\n" in contract
    assert controller_step in step["role"]


QUEUE_STEPS = {
    "queue_plan": (
        "node_pr_landing_queue_plan_compute",
        "onex.cmd.omnimarket.pr-landing-queue-plan-requested.v1",
    ),
    "green_requeue": (
        "node_landing_green_requeue_compute",
        "onex.cmd.omnimarket.landing-green-requeue-requested.v1",
    ),
}

JUDGE_STEPS = {
    "judge_touch": (
        "node_pr_landing_judge_touch_effect",
        "onex.cmd.omnimarket.pr-landing-judge-touch-requested.v1",
    ),
    "hostile_report": (
        "node_landing_hostile_report_effect",
        "onex.cmd.omnimarket.landing-hostile-report-requested.v1",
    ),
}


STRICT_UNIT_STEPS = {
    "strict_slot": (
        "node_pr_landing_strict_slot_effect",
        "onex.cmd.omnimarket.pr-landing-strict-slot-requested.v1",
    ),
    "rerun_turn": (
        "node_pr_landing_rerun_request_compute",
        "onex.cmd.omnimarket.pr-landing-rerun-decision-requested.v1",
    ),
    "cascade_rerun": (
        "node_pr_landing_cascade_rerun_plan_compute",
        "onex.cmd.omnimarket.pr-landing-cascade-rerun-plan-requested.v1",
    ),
}


def test_queue_steps_replace_the_controller_queue_moves_with_their_own_command_topic() -> (
    None
):
    steps = {s["id"]: s for s in _workflow()["steps"]}
    for step_id, (node, topic) in QUEUE_STEPS.items():
        assert step_id in steps, f"the workflow has no {step_id} step"
        assert steps[step_id]["node"] == node
        assert steps[step_id]["command_topic"] == topic
        assert topic in (NODES / node / "contract.yaml").read_text(encoding="utf-8")
    workflow = _workflow()
    assert "node_landing_green_requeue_compute" not in workflow["private_nodes_to_move"]


def test_the_escalation_plan_node_is_the_step_that_replaces_the_controller_escalation_step() -> (
    None
):
    """Falsifier (OMN-27686 AC2): the step is absent, or names another node or a topic its contract does not declare."""
    steps = {s["id"]: s for s in _workflow()["steps"]}
    step = steps["escalation_plan"]
    assert step["node"] == "node_pr_landing_escalation_plan_compute"
    assert (
        step["command_topic"]
        == "onex.cmd.omnimarket.pr-landing-escalation-plan-requested.v1"
    )
    contract = (NODES / step["node"] / "contract.yaml").read_text(encoding="utf-8")
    assert step["command_topic"] in contract
    assert "escalation_plan" not in {i["id"] for i in _workflow()["to_build"]}


def test_ledger_relay_step_replaces_the_controller_ledger_writes() -> None:
    """OMN-27687 AC2: the workflow names the node that performs the landing ledger writes; absent, this fails."""
    steps = {s["id"]: s for s in _workflow()["steps"]}
    assert "ledger_relay" in steps
    step = steps["ledger_relay"]
    assert step["node"] == "node_pr_landing_ledger_relay_effect"
    assert (
        step["command_topic"]
        == "onex.cmd.omnimarket.pr-landing-ledger-relay-requested.v1"
    )
    contract = (NODES / step["node"] / "contract.yaml").read_text(encoding="utf-8")
    assert step["command_topic"] in contract
    assert "replaces" in step["role"]


def test_tick_state_step_replaces_the_controller_step_with_its_own_command_topic() -> (
    None
):
    """OMN-27691: the workflow names the node that keeps the tick state; absent, this fails."""
    steps = {s["id"]: s for s in _workflow()["steps"]}
    assert "tick_state" in steps
    step = steps["tick_state"]
    assert step["node"] == "node_pr_landing_bus_tick_effect"
    assert (
        step["command_topic"]
        == "onex.cmd.omnimarket.pr-landing-tick-state-requested.v1"
    )
    assert "replaces" in step["role"]


def test_workflow_names_the_superseded_run_sweep_step_omn27690() -> None:
    all_steps = _workflow()["steps"]
    assert isinstance(all_steps, list)
    steps = [s for s in all_steps if s["node"] == "node_superseded_run_sweep_effect"]
    assert len(steps) == 1, "the landing workflow names no superseded-run sweep step"
    contract = _load(NODES / "node_superseded_run_sweep_effect" / "contract.yaml")
    dispatch = contract["runtime_dispatch"]
    assert isinstance(dispatch, dict)
    assert steps[0]["command_topic"] == dispatch["command_topic"]
    assert not [
        s for s in all_steps if s["node"] == "node_superseded_run_cancel_effect"
    ], "the sweep step starts the cancel node; a second step would cancel twice"
    started = steps[0]["starts"]
    cancel = _load(NODES / str(started["node"]) / "contract.yaml")
    cancel_dispatch = cancel["runtime_dispatch"]
    assert isinstance(cancel_dispatch, dict)
    assert started["command_topic"] == cancel_dispatch["command_topic"]
    assert started["transport"] == "in_process"


def test_the_lab_prover_step_replaces_the_controller_lab_step_with_its_own_topic() -> (
    None
):
    """OMN-27689: a step names the lab prover node and the command topic its own contract declares."""
    steps = {s["id"]: s for s in _workflow()["steps"]}
    assert "lab_prover" in steps, "the landing workflow has no lab prover step"
    step = steps["lab_prover"]
    assert step["node"] == "node_pr_landing_lab_prover_effect"
    assert (
        step["command_topic"]
        == "onex.cmd.omnimarket.pr-landing-lab-prover-requested.v1"
    )
    contract = (NODES / step["node"] / "contract.yaml").read_text(encoding="utf-8")
    assert step["command_topic"] in contract


@pytest.mark.parametrize("step_id", sorted(JUDGE_STEPS))
def test_the_workflow_names_the_judge_touch_and_hostile_report_steps(
    step_id: str,
) -> None:
    """OMN-27688: the node replaces the controller step, with the command topic its own contract declares."""
    node, topic = JUDGE_STEPS[step_id]
    steps = {s["id"]: s for s in _workflow()["steps"]}
    assert step_id in steps, f"the workflow has no {step_id} step"
    assert steps[step_id]["node"] == node
    assert steps[step_id]["command_topic"] == topic
    assert topic in (NODES / node / "contract.yaml").read_text(encoding="utf-8")


def test_the_strict_unit_nodes_are_workflow_steps_that_replace_a_controller_step() -> (
    None
):
    """OMN-27678 AC2: a step absent from the workflow fails here, with the topic its own contract declares."""
    steps = {s["id"]: s for s in _workflow()["steps"]}
    for step_id, (node, topic) in STRICT_UNIT_STEPS.items():
        assert step_id in steps, f"the workflow has no {step_id} step"
        step = steps[step_id]
        assert step["node"] == node
        assert str(step["replaces"]).startswith("the landing controller script's")
        assert step["command_topic"] == topic
        declared = yaml.safe_load(
            (NODES / node / "contract.yaml").read_text(encoding="utf-8")
        )["runtime_dispatch"]["command_topic"]
        assert declared == topic


def test_the_criteria_hold_node_is_the_step_that_replaces_the_controller_criteria_hold() -> (
    None
):
    """OMN-27677: the step is present, names its node and the command topic that node's own contract declares."""
    rows = _workflow()["steps"]
    assert isinstance(rows, list)
    steps = {s["id"]: s for s in rows}
    step = steps.get("criteria_hold")
    assert step is not None, "the landing workflow has no criteria_hold step"
    assert step["node"] == "node_pr_landing_criteria_hold_compute"
    assert step["command_topic"] == (
        "onex.cmd.omnimarket.pr-landing-criteria-hold-requested.v1"
    )
    assert "criteria_check" in steps, "the criteria hold has no read step before it"
    assert list(steps).index("criteria_check") < list(steps).index("criteria_hold")


def test_the_worker_release_node_is_the_step_that_replaces_the_controller_release_step() -> (
    None
):
    """OMN-27682: the step exists and names the command topic the node's own contract declares."""
    steps = {s["id"]: s for s in _workflow()["steps"]}
    step = steps["worker_release"]
    assert step["node"] == "node_pr_landing_worker_release_effect"
    contract = _load(NODES / step["node"] / "contract.yaml")
    assert step["command_topic"] == contract["runtime_dispatch"]["command_topic"]
