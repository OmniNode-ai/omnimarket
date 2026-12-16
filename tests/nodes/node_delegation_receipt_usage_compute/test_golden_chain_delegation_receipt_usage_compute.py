# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27692: contract-resolved usage request -> compute -> typed receipt usage."""

from __future__ import annotations

import importlib
import json
from pathlib import Path
from typing import Any

import pytest
import yaml

import omnimarket.nodes.node_delegation_receipt_usage_compute as node_package
from omnimarket.models.delegation.model_delegation_receipt_usage import (
    ModelDelegationReceiptUsage,
    ModelDelegationReceiptUsageRequest,
)

pytestmark = pytest.mark.unit

NODE_DIR = Path(node_package.__file__).parent


def _contract() -> dict[str, Any]:
    return dict(yaml.safe_load((NODE_DIR / "contract.yaml").read_text()))


def test_golden_chain_json_round_trip() -> None:
    contract = _contract()
    handler_binding = contract["handler"]
    handler_type = getattr(
        importlib.import_module(handler_binding["module"]), handler_binding["class"]
    )
    assert issubclass(node_package.NodeDelegationReceiptUsageCompute, handler_type)
    request = ModelDelegationReceiptUsageRequest.model_validate_json(
        json.dumps(
            {
                "engine": "claude",
                "usage": {
                    "input_tokens": 2,
                    "output_tokens": 10,
                    "cache_read_input_tokens": 5,
                    "cache_creation_input_tokens": 3,
                },
            }
        )
    )
    result = node_package.NodeDelegationReceiptUsageCompute().handle(request)
    assert isinstance(result, ModelDelegationReceiptUsage)
    assert (
        ModelDelegationReceiptUsage.model_validate_json(
            result.model_dump_json()
        ).total_tokens
        == 20
    )
    topics = contract["event_bus"]
    assert contract["runtime_dispatch"]["command_topic"] in topics["subscribe_topics"]
    assert contract["terminal_event"] in topics["publish_topics"]
    assert (
        contract["terminal_event"]
        == "onex.evt.omnimarket.delegation-receipt-usage-built.v1"
    )
