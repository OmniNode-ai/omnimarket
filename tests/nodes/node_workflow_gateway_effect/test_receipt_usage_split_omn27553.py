# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Receipt and status models expose the prompt/completion token split (OMN-27553).

Exemplar: tests/nodes/node_workflow_gateway_effect/test_workflow_receipt_render.py
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from hashlib import sha256
from typing import cast
from uuid import UUID

import pytest

from omnimarket.nodes.node_workflow_gateway_effect.handlers.handler_workflow_status_read import (
    HandlerWorkflowStatusRead,
)
from omnimarket.nodes.node_workflow_gateway_effect.handlers.workflow_receipt_render import (
    render_workflow_receipt,
)
from omnimarket.nodes.node_workflow_gateway_effect.models.model_workflow_envelope import (
    ModelWorkflowReceipt,
    ModelWorkflowStatus,
)
from omnimarket.nodes.node_workflow_gateway_effect.models.model_workflow_http import (
    ModelWorkflowCaller,
    ModelWorkflowStatusCommand,
)
from omnimarket.nodes.node_workflow_gateway_effect.models.model_workflow_store import (
    ModelWorkflowRow,
)
from omnimarket.nodes.node_workflow_gateway_effect.protocols.protocol_workflow_store import (
    ProtocolWorkflowStore,
)
from tests.nodes.node_workflow_gateway_effect.fakes import SKILL_TOPIC

pytestmark = pytest.mark.unit

SUBMITTED = datetime(2026, 11, 13, 12, 0, tzinfo=UTC)
FINISHED = datetime(2026, 11, 13, 12, 1, tzinfo=UTC)

# ── frozen field sets (must not regress) ──────────────────────────────────────

FROZEN_RECEIPT_FIELDS: frozenset[str] = frozenset(
    {
        "workflow_id",
        "tenant_id",
        "correlation_id",
        "workflow_type",
        "status",
        "submitted_at",
        "completed_at",
        "terminal_model_used",
        "terminal_total_tokens",
        "terminal_latency_ms",
        "route",
        "provider",
        "credential_source",
        "cost_usd",
        "cost_measurement_source",
        "result_content",
        "terminal_failure_class",
        "terminal_failure_code",
        "terminal_failure_reason",
        "terminal_remediation",
        "rule_evaluations",
        "tests_outcome",
        "event_count",
        "projection_row_hash",
        "terminal_event_hash",
        "verifier",
    }
)

FROZEN_STATUS_FIELDS: frozenset[str] = frozenset(
    {
        "workflow_id",
        "workflow_type",
        "status",
        "envelope_id",
        "correlation_id",
        "command_topic",
        "submitted_at",
        "updated_at",
        "terminal_model_used",
        "terminal_total_tokens",
        "terminal_latency_ms",
        "terminal_failure_class",
        "terminal_failure_code",
        "terminal_failure_reason",
        "terminal_remediation",
        "rule_evaluations",
        "tests_outcome",
    }
)


# ── row factory (mirrors exemplar) ───────────────────────────────────────────


def _row(**changes: object) -> ModelWorkflowRow:
    fields: dict[str, object] = {
        "workflow_id": UUID(int=1),
        "tenant_id": UUID(int=2),
        "workflow_type": "delegate-skill",
        "status": "completed",
        "envelope_id": UUID(int=3),
        "correlation_id": UUID(int=4),
        "command_topic": SKILL_TOPIC,
        "submitted_at": SUBMITTED,
        "updated_at": FINISHED,
        "terminal_model_used": "qwen",
        "terminal_total_tokens": 1063,
        "terminal_latency_ms": 340,
        "result_content": "alive",
    }
    fields.update(changes)
    return ModelWorkflowRow.model_validate(fields)


# ── tests ─────────────────────────────────────────────────────────────────────

_NEW = ("prompt_tokens", "completion_tokens", "cost_usd")


class _OneRowStore:
    def __init__(self, row: ModelWorkflowRow) -> None:
        self._row = row

    async def fetch(self, *, workflow_id: UUID, tenant_id: UUID) -> ModelWorkflowRow:
        return self._row


async def _status_body(row: ModelWorkflowRow) -> dict[str, object]:
    handler = HandlerWorkflowStatusRead(
        store=cast(ProtocolWorkflowStore, _OneRowStore(row))
    )
    caller = ModelWorkflowCaller(
        tenant_id=row.tenant_id, principal_id="p", authenticated_user_id="u"
    )
    response = await handler.handle(
        ModelWorkflowStatusCommand(caller=caller, workflow_id=str(row.workflow_id))
    )
    assert response.status_code == 200
    return dict(response.body)


def test_receipt_of_a_completed_workflow_carries_the_split_and_the_cost_key() -> None:
    row = _row(terminal_prompt_tokens=700, terminal_completion_tokens=363)
    dumped = render_workflow_receipt(row, "ci-run-1").model_dump(mode="json")
    for name in _NEW:
        assert name in dumped
    assert dumped["prompt_tokens"] == 700
    assert dumped["completion_tokens"] == 363
    assert dumped["terminal_total_tokens"] == 1063


def test_receipt_without_a_stored_split_has_the_keys_with_null_split() -> None:
    dumped = render_workflow_receipt(_row(), "ci-run-1").model_dump(mode="json")
    for name in _NEW:
        assert name in dumped
    assert dumped["prompt_tokens"] is None
    assert dumped["completion_tokens"] is None
    assert dumped["cost_usd"] is None


@pytest.mark.asyncio
async def test_status_of_a_completed_workflow_carries_the_split_and_the_cost_key() -> (
    None
):
    body = await _status_body(
        _row(terminal_prompt_tokens=700, terminal_completion_tokens=363)
    )
    for name in _NEW:
        assert name in body
    assert body["prompt_tokens"] == 700
    assert body["completion_tokens"] == 363
    assert body["terminal_total_tokens"] == 1063
    assert body["cost_usd"] is None  # no route, so no price: null, never invented


@pytest.mark.asyncio
async def test_status_without_a_stored_split_has_the_keys_with_null_split() -> None:
    body = await _status_body(_row())
    for name in _NEW:
        assert name in body
    assert body["prompt_tokens"] is None
    assert body["completion_tokens"] is None


def test_the_old_field_sets_survive_and_the_pinned_hash_does_not_move() -> None:
    receipt_fields = frozenset(ModelWorkflowReceipt.model_fields)
    status_fields = frozenset(ModelWorkflowStatus.model_fields)
    assert receipt_fields >= FROZEN_RECEIPT_FIELDS
    assert status_fields >= FROZEN_STATUS_FIELDS
    assert receipt_fields - FROZEN_RECEIPT_FIELDS == {
        "prompt_tokens",
        "completion_tokens",
        # OMN-28107: only a receipt the tenant's own machine answered carries these two.
        "answering_backend",
        "target_runtime_id",
        # OMN-27599: only a request routed while the tenant's machine was away carries this one.
        "own_machine_away",
    }
    assert status_fields - FROZEN_STATUS_FIELDS == set(_NEW)

    with_split = render_workflow_receipt(
        _row(terminal_prompt_tokens=700, terminal_completion_tokens=363), "r"
    )
    without = render_workflow_receipt(_row(), "r")
    pinned = {
        "correlation_id": str(UUID(int=4)),
        "status": "completed",
        "terminal_model_used": "qwen",
        "terminal_total_tokens": 1063,
        "terminal_latency_ms": 340,
    }
    expected = sha256(
        json.dumps(pinned, sort_keys=True, default=str).encode()
    ).hexdigest()
    assert with_split.terminal_event_hash == without.terminal_event_hash == expected
    assert with_split.projection_row_hash == without.projection_row_hash
