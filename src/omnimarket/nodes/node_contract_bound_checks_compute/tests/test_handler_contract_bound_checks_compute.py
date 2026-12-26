# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
from omnimarket.nodes.node_contract_bound_checks_compute.handlers.handler_contract_bound_checks_compute import (
    HandlerContractBoundChecksCompute,
)
from omnimarket.nodes.node_contract_bound_checks_compute.models.model_contract_bound_checks_compute import (
    ModelContractBoundChecksComputeRequest,
)


def test_handle_counts_bound_check_for_added_item() -> None:
    item = {
        "id": "a",
        "binds_ac": ["AC1"],
        "checks": [{"check_type": "command", "check_value": "x"}],
    }
    request = ModelContractBoundChecksComputeRequest(before=[], after=[item])
    result = HandlerContractBoundChecksCompute().handle(request)
    assert result.bound_checks == 1
    assert result.items == ["a"]
