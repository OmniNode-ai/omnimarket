# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A reading lane starts the event-driven node it reads through its declared smoke_request (OMN-22478)."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from omnimarket.models.integration_reading import (
    ModelSmokeTriggerRequest,
    ModelSmokeTriggerResult,
)
from omnimarket.models.model_smoke_request import parse_contract_smoke_request
from omnimarket.nodes.node_integration_projection_compute.handlers.handler_smoke_trigger_step import (
    HandlerSmokeTriggerStep,
)

pytestmark = pytest.mark.unit

NODES = Path(__file__).resolve().parents[3] / "src" / "omnimarket" / "nodes"
PUBLISH = "node_integration_reading_publish_effect"


def declared_cell() -> dict[str, object]:
    contract = yaml.safe_load((NODES / PUBLISH / "contract.yaml").read_text())
    cell = parse_contract_smoke_request(contract)
    assert cell is not None
    return cell.model_dump()


PAYLOAD = {
    "as_of": "2026-12-14T00:00:00Z",
    "origin": "reading-lane:test",
    "readings": [],
}


def handle(**fields: object) -> ModelSmokeTriggerResult:
    base: dict[str, object] = {
        "node": PUBLISH,
        "smoke_request": declared_cell(),
        "payload": PAYLOAD,
        "correlation_id": "corr-1",
    }
    return HandlerSmokeTriggerStep().handle(
        ModelSmokeTriggerRequest.model_validate({**base, **fields})
    )


def test_a_declared_cell_becomes_the_command_a_reading_lane_publishes() -> None:
    result = handle()
    assert result.startable is True
    assert (
        result.topic == "onex.cmd.omnimarket.integration-reading-publish-requested.v1"
    )
    assert result.service_principal_ref == "settings:smoke/integration-reading-publish"
    assert result.payload == PAYLOAD
    assert result.correlation_id == "corr-1"


def test_a_node_with_no_smoke_request_has_no_trigger_step() -> None:
    result = handle(smoke_request=None)
    assert result.startable is False
    assert PUBLISH in result.refusal
    assert result.topic == ""


def test_a_payload_that_does_not_match_the_declared_shape_is_refused() -> None:
    result = handle(payload={"as_of": "2026-12-14T00:00:00Z"})
    assert result.startable is False
    assert "origin" in result.refusal
    assert "readings" in result.refusal


def test_an_extra_payload_key_is_refused() -> None:
    result = handle(payload={**PAYLOAD, "extra": 1})
    assert result.startable is False
    assert "extra" in result.refusal
