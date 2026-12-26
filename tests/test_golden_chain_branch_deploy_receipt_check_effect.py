# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Branch-deploy receipt gate: typed command through the in-memory runtime."""

from __future__ import annotations

import json
from importlib.resources import files
from pathlib import Path

import pytest
import yaml
from omnibase_core.enums.enum_workflow_result import EnumWorkflowResult

from omnimarket.nodes.node_branch_deploy_receipt_check_effect.models.model_branch_deploy_receipt_check import (
    ModelBranchDeployReceiptCheckResult,
)
from tests.runtime_local_compat import RuntimeLocal

pytestmark = pytest.mark.unit
CONTRACT = (
    Path(str(files("omnimarket.nodes.node_branch_deploy_receipt_check_effect")))
    / "contract.yaml"
)


def test_contract_declares_no_topic_the_check_does_not_use():
    contract = yaml.safe_load(CONTRACT.read_text())
    assert contract["event_bus"] == {"subscribe_topics": [], "publish_topics": []}
    assert "terminal_event" not in contract


@pytest.mark.asyncio
async def test_golden_chain_typed_request_refuses_a_tree_below_the_scan_floor(tmp_path):
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "changed_files": ["Dockerfile.runtime"],
                "hand_off_texts": ["Lab: ran it."],
                "head_sha": "0123456789abcdef0123456789abcdef01234567",
            }
        )
    )
    runtime = RuntimeLocal(
        workflow_path=CONTRACT,
        input_path=request,
        state_root=tmp_path / "state",
        backend_overrides={"event_bus": "inmemory"},
        timeout=10,
    )
    await runtime.run_async()
    result = runtime.handler_result
    assert isinstance(result, ModelBranchDeployReceiptCheckResult)
    assert result.admitted is False
    assert result.exit_code == 1
    assert "names no branch-deploy receipt" in result.output_lines[0]


@pytest.mark.asyncio
async def test_error_chain_refuses_an_invalid_request(tmp_path):
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps({"changed_files": [], "head_sha": "x", "unexpected": True})
    )
    runtime = RuntimeLocal(
        workflow_path=CONTRACT,
        input_path=request,
        state_root=tmp_path / "state",
        backend_overrides={"event_bus": "inmemory"},
        timeout=10,
    )
    assert await runtime.run_async() is EnumWorkflowResult.FAILED
    assert runtime.handler_result is None
