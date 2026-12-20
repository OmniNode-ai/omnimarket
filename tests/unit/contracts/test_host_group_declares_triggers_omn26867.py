# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Host nodes declare their triggers so the trigger declaration check passes (OMN-26867).

The eight nodes of the host group that have a caller, command or timer pass the trigger declaration check with
no findings, and the job claim node names the host installer unit that runs it. The four with none stay listed as
dead candidates in the pull request.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_trigger_declaration_check_effect.handlers.handler_trigger_declaration_check import (
    HandlerTriggerDeclarationCheck,
)
from omnimarket.nodes.node_trigger_declaration_check_effect.models.model_trigger_declaration_check import (
    ModelTriggerCheckRequest,
)

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[3]

PASSING_NODES = [
    "node_host_disk_decision_compute",
    "node_host_down_compute",
    "node_host_gap_unit_effect",
    "node_host_install_file_effect",
    "node_host_install_readback_compute",
    "node_host_installer_serve_units",
    "node_host_introspection_compute",
    "node_host_job_claim_compute",
]


def _contract_path(node: str) -> str:
    return f"src/omnimarket/nodes/{node}/contract.yaml"


def _dispatch(node: str) -> dict[str, Any]:
    loaded = yaml.safe_load((ROOT / _contract_path(node)).read_text("utf-8"))
    return dict(loaded["runtime_dispatch"])


@pytest.mark.parametrize("node", PASSING_NODES)
def test_trigger_declaration_check_passes_for_live_nodes(node: str) -> None:
    result = HandlerTriggerDeclarationCheck().handle(
        ModelTriggerCheckRequest(root=str(ROOT), contracts=(_contract_path(node),))
    )
    assert result.findings == (), f"{node} has unexpected findings: {result.findings}"
    assert result.needing_trigger == 1


def test_job_claim_compute_declares_host_unit() -> None:
    dispatch = _dispatch("node_host_job_claim_compute")
    host_unit = dispatch["host_unit"]
    assert host_unit["unit"] == "host-job-claim-systemd"
