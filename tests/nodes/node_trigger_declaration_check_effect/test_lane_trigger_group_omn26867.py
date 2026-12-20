# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Each of the merged nodes names what runs it, in its contract, checked against the repository.

Five nodes pass the trigger check (needing_trigger == 1 and no findings). Seven dead candidates stay refused with
reason NO_TRIGGER_DECLARED. The tests hold the names to the host installer's unit table and to the files of this
repository, so a renamed unit or a removed caller turns a test red.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.models.model_node_trigger import (
    ModelHostUnitTrigger,
    ModelRuntimeDispatchTriggers,
)
from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    load_units,
)
from omnimarket.nodes.node_trigger_declaration_check_effect.handlers import (
    HandlerTriggerDeclarationCheck,
)
from omnimarket.nodes.node_trigger_declaration_check_effect.models import (
    EnumTriggerFindingReason,
    ModelTriggerCheckRequest,
)

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[3]

# --- Five nodes that must pass the trigger check ---
LANE_CLOSEOUT_SWEEP_EFFECT = "node_lane_closeout_sweep_effect"
LANE_CLOSEOUT_EFFECT = "node_lane_closeout_effect"
LANE_BRIEF_PARSE_COMPUTE = "node_lane_brief_parse_compute"
CLAUDE_REVIEW_BUDGET_COMPUTE = "node_claude_review_budget_compute"
CLAUDE_REVIEW_BUDGET_REDUCER = "node_claude_review_budget_reducer"

# --- Seven dead candidates that stay refused ---
LANE_BRIEF_DRAFT_COMPUTE = "node_lane_brief_draft_compute"
LANE_BRIEF_GATE_ORCHESTRATOR = "node_lane_brief_gate_orchestrator"
LANE_BRIEF_PR_GATE_COMPUTE = "node_lane_brief_pr_gate_compute"
LANE_BRIEF_SECTION_COMPUTE = "node_lane_brief_section_compute"
LANE_CLOSEOUT_ORCHESTRATOR = "node_lane_closeout_orchestrator"
CLAUDE_REVIEW_BATCH_EFFECT = "node_claude_review_batch_effect"
CLAUDE_REVIEW_BUDGET_ADMISSION_EFFECT = "node_claude_review_budget_admission_effect"

# --- Caller paths ---
LANE_CLOSEOUT_SWEEP_CALLER = (
    "src/omnimarket/nodes/node_lane_closeout_sweep_effect/"
    "handlers/handler_lane_closeout_sweep.py"
)
LANE_BRIEF_GATE_RUN_CALLER = (
    "src/omnimarket/nodes/node_lane_brief_gate_orchestrator/"
    "handlers/handler_lane_brief_gate_run.py"
)
REVIEW_BUDGET_ADMISSION_CALLER = (
    "src/omnimarket/nodes/node_claude_review_budget_admission_effect/"
    "handlers/handler_review_budget_admission.py"
)


def _contract_path(node: str) -> str:
    return f"src/omnimarket/nodes/{node}/contract.yaml"


def _triggers(node: str) -> ModelRuntimeDispatchTriggers:
    contract: dict[str, Any] = yaml.safe_load(
        (REPO_ROOT / _contract_path(node)).read_text(encoding="utf-8")
    )
    return ModelRuntimeDispatchTriggers.model_validate(contract["runtime_dispatch"])


@pytest.mark.parametrize(
    "node",
    [
        LANE_CLOSEOUT_SWEEP_EFFECT,
        LANE_CLOSEOUT_EFFECT,
        LANE_BRIEF_PARSE_COMPUTE,
        CLAUDE_REVIEW_BUDGET_COMPUTE,
        CLAUDE_REVIEW_BUDGET_REDUCER,
    ],
)
def test_each_node_that_needs_a_trigger_declares_one(node: str) -> None:
    result = HandlerTriggerDeclarationCheck().handle(
        ModelTriggerCheckRequest(root=str(REPO_ROOT), contracts=(_contract_path(node),))
    )
    assert result.needing_trigger == 1
    assert [(f.node, f.reason.value, f.detail) for f in result.findings] == []


def test_lane_closeout_sweep_effect_host_unit_runs_the_node() -> None:
    host_unit = _triggers(LANE_CLOSEOUT_SWEEP_EFFECT).host_unit
    assert host_unit is not None
    assert host_unit.unit == "lane-closeout-sweep-systemd"
    assert host_unit.runs_node(load_units(), LANE_CLOSEOUT_SWEEP_EFFECT) is True


@pytest.mark.parametrize(
    ("node", "caller_path"),
    [
        (LANE_CLOSEOUT_EFFECT, LANE_CLOSEOUT_SWEEP_CALLER),
        (LANE_BRIEF_PARSE_COMPUTE, LANE_BRIEF_GATE_RUN_CALLER),
        (CLAUDE_REVIEW_BUDGET_COMPUTE, REVIEW_BUDGET_ADMISSION_CALLER),
        (CLAUDE_REVIEW_BUDGET_REDUCER, REVIEW_BUDGET_ADMISSION_CALLER),
    ],
)
def test_caller_declarations_name_the_calling_file(node: str, caller_path: str) -> None:
    callers = [caller.path for caller in _triggers(node).callers]
    assert caller_path in callers


@pytest.mark.parametrize(
    "node",
    [
        LANE_BRIEF_DRAFT_COMPUTE,
        LANE_BRIEF_GATE_ORCHESTRATOR,
        LANE_BRIEF_PR_GATE_COMPUTE,
        LANE_BRIEF_SECTION_COMPUTE,
        LANE_CLOSEOUT_ORCHESTRATOR,
        CLAUDE_REVIEW_BATCH_EFFECT,
        CLAUDE_REVIEW_BUDGET_ADMISSION_EFFECT,
    ],
)
def test_dead_candidate_is_refused_with_no_trigger_declared(node: str) -> None:
    result = HandlerTriggerDeclarationCheck().handle(
        ModelTriggerCheckRequest(root=str(REPO_ROOT), contracts=(_contract_path(node),))
    )
    assert [(f.node, f.reason) for f in result.findings] == [
        (node, EnumTriggerFindingReason.NO_TRIGGER_DECLARED)
    ]


def test_a_host_unit_that_does_not_exist_is_refused() -> None:
    assert (
        ModelHostUnitTrigger(unit="no-such-unit").runs_node(
            load_units(), LANE_CLOSEOUT_SWEEP_EFFECT
        )
        is False
    )


def test_a_contract_that_names_nothing_is_refused(tmp_path: Path) -> None:
    node = "node_nothing_runs_me"
    contract = tmp_path / "src" / "omnimarket" / "nodes" / node / "contract.yaml"
    contract.parent.mkdir(parents=True)
    contract.write_text(
        f"name: {node}\nevent_bus:\n  subscribe_topics: []\n", encoding="utf-8"
    )
    result = HandlerTriggerDeclarationCheck().handle(
        ModelTriggerCheckRequest(root=str(tmp_path), contracts=(_contract_path(node),))
    )
    assert [(f.node, f.reason) for f in result.findings] == [
        (node, EnumTriggerFindingReason.NO_TRIGGER_DECLARED)
    ]
