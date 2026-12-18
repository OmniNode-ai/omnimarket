# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The event-driven read nodes of the not-running units declare a smoke_request a reading lane can publish (OMN-22478)."""

from __future__ import annotations

import importlib
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.models.integration_reading import ModelSmokeTriggerRequest
from omnimarket.models.model_smoke_request import parse_contract_smoke_request
from omnimarket.nodes.node_integration_projection_compute.handlers.handler_smoke_trigger_step import (
    HandlerSmokeTriggerStep,
)

pytestmark = pytest.mark.unit

NODES = Path(__file__).resolve().parents[3] / "src" / "omnimarket" / "nodes"

# node -> (input model module, class, keys the cell adds beyond the model's required fields)
READ_NODES = {
    "node_lab_story_log_effect": (
        "omnimarket.nodes.node_lab_story_log_effect.models.model_lab_story_log",
        "ModelLabStoryLogRequest",
        {"dry_run"},
    ),
    "node_ledger_reconcile_compute": (
        "omnimarket.models.ledger_reconcile.model_ledger_reconcile_ops",
        "ModelReconcileDecideRequest",
        set(),
    ),
    "node_owner_summary_effect": (
        "omnimarket.nodes.node_owner_summary_effect.models.model_owner_summary_request",
        "ModelOwnerSummaryRequest",
        set(),
    ),
    "node_private_hosted_minutes_watch_effect": (
        "omnimarket.nodes.node_private_hosted_minutes_watch_effect.models.model_hosted_minutes_watch_request",
        "ModelHostedMinutesWatchRequest",
        set(),
    ),
}


def contract(node: str) -> dict[str, Any]:
    doc: dict[str, Any] = yaml.safe_load((NODES / node / "contract.yaml").read_text())
    return doc


@pytest.mark.parametrize("node", sorted(READ_NODES))
def test_the_node_declares_a_cell_on_its_own_command_topic(node: str) -> None:
    doc = contract(node)
    cell = parse_contract_smoke_request(doc)
    assert cell is not None, f"{node} declares no smoke_request"
    assert cell.topic == doc["runtime_dispatch"]["command_topic"]
    assert cell.topic in doc["event_bus"]["subscribe_topics"]
    assert cell.service_principal_ref.startswith("settings:")


@pytest.mark.parametrize("node", sorted(READ_NODES))
def test_the_payload_shape_is_the_input_models_required_fields(node: str) -> None:
    module, name, extra = READ_NODES[node]
    model = getattr(importlib.import_module(module), name)
    required = {n for n, f in model.model_fields.items() if f.is_required()}
    cell = parse_contract_smoke_request(contract(node))
    assert cell is not None
    assert set(cell.payload_shape) == required | extra
    assert extra <= set(model.model_fields)


@pytest.mark.parametrize("node", sorted(READ_NODES))
def test_a_payload_of_the_declared_keys_becomes_the_command(node: str) -> None:
    cell = parse_contract_smoke_request(contract(node))
    assert cell is not None
    payload = dict.fromkeys(cell.payload_shape, "x")
    result = HandlerSmokeTriggerStep().handle(
        ModelSmokeTriggerRequest.model_validate(
            {
                "node": node,
                "smoke_request": cell.model_dump(),
                "payload": payload,
                "correlation_id": "corr-1",
            }
        )
    )
    assert result.startable, result.refusal
    assert result.topic == cell.topic
    assert result.service_principal_ref == cell.service_principal_ref
