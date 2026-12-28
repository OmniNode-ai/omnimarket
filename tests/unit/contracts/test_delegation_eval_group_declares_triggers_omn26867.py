# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Five delegation evaluation and gate nodes declare the caller that runs them; seven are dead candidates (OMN-26867 AC17).

The trigger declaration check refused each of the twelve nodes of the group as a node nothing runs. Each node below has
a production file that imports its handler, declared as ``runtime_dispatch.callers``. The other seven have no caller
outside their own directory, tests, benchmarks and baselines, so they stay refused and are listed in the pull request.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.nodes.node_trigger_declaration_check_effect.handlers.handler_trigger_declaration_check import (
    HandlerTriggerDeclarationCheck,
)
from omnimarket.nodes.node_trigger_declaration_check_effect.models.model_trigger_declaration_check import (
    ModelTriggerCheckRequest,
    ModelTriggerCheckResult,
)

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[3]
DECLARED = (
    "node_delegation_answer_gate_compute",
    "node_delegation_client_verdict_compute",
    "node_delegation_escalation_decision_compute",
    "node_delegation_eval_run_orchestrator",
    "node_delegation_gate_eval_compute",
)
DEAD_CANDIDATES = (
    "node_delegation_ab_runner",
    "node_delegation_acceptance_judged_replay_compute",
    "node_delegation_arm_compare_compute",
    "node_delegation_availability_report_compute",
    "node_delegation_experiment_record_compute",
    "node_delegation_failure_explanation_compute",
    "node_delegation_ground_truth_label_compute",
)


def _check(node: str) -> ModelTriggerCheckResult:
    return HandlerTriggerDeclarationCheck().handle(
        ModelTriggerCheckRequest(
            root=str(ROOT),
            contracts=(f"src/omnimarket/nodes/{node}/contract.yaml",),
        )
    )


@pytest.mark.parametrize("node", DECLARED)
def test_a_declared_node_passes_the_trigger_declaration_check(node: str) -> None:
    result = _check(node)
    assert result.needing_trigger == 1
    assert result.findings == ()


@pytest.mark.parametrize("node", DEAD_CANDIDATES)
def test_a_dead_candidate_is_still_refused_not_declared_around(node: str) -> None:
    result = _check(node)
    assert [f.node for f in result.findings] == [node]
