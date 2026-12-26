# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-19260: nodes whose second run would repeat an outside write say so.

The bus delivers a record again when its handler raised, or was cancelled by a
stop. Each node here was read and would then comment, push, start, publish or
pay a model provider a second time. Remove a node from this list only with the change that makes its
second run safe. Nineteen more nodes are like these but nothing runs them today;
the pull request lists them, and each needs the key when it gets a caller.
"""

from __future__ import annotations

from importlib.resources import files

import pytest
import yaml

pytestmark = pytest.mark.unit

NOT_REPEAT_SAFE = (
    "node_baseline_cluster_ticket_effect",
    "node_branch_deploy_command_effect",
    "node_ci_rerun_effect",
    "node_create_ticket",
    "node_delegated_code_edit_orchestrator",
    "node_dod_sweep_orchestrator",
    "node_github_repo_write_effect",
    "node_lab_alarm_deliver_effect",
    "node_lab_rollout_scheduled_effect",
    "node_linear_ticket_write_effect",
    "node_linear_triage",
    "node_llm_delegation_call_effect",
    "node_pipeline_fill",
    "node_pr_landing_github_effect",
    "node_pr_lifecycle_fix_effect",
    "node_pr_polish",
    "node_repo_health_repair_effect",
    "node_silent_failure_alarm_effect",
)


def _declared(node: str) -> object:
    contract = files(f"omnimarket.nodes.{node}").joinpath("contract.yaml")
    return yaml.safe_load(contract.read_text(encoding="utf-8")).get("failed_delivery")


@pytest.mark.parametrize("node", NOT_REPEAT_SAFE)
def test_a_node_that_is_not_repeat_safe_declines_redelivery(node: str) -> None:
    declared = _declared(node)
    assert isinstance(declared, dict), f"{node} would be delivered again"
    assert set(declared) == {"redeliver", "reason"}
    assert declared["redeliver"] is False
    assert declared["reason"].startswith("A second run ")


@pytest.mark.parametrize(
    ("node", "repeated"),
    [
        ("node_baseline_cluster_ticket_effect", "comment"),
        ("node_lab_alarm_deliver_effect", "message"),
    ],
)
def test_second_run_blocks_and_names_what_repeats(node: str, repeated: str) -> None:
    declared = _declared(node)
    assert isinstance(declared, dict), f"{node} would be delivered again"
    assert declared["redeliver"] is False
    assert declared["reason"].startswith("A second run ")
    assert repeated in declared["reason"]
