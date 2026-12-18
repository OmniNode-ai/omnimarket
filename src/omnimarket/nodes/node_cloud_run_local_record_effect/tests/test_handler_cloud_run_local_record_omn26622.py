# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26622: the recorder reaches the projection only through its container.

The end-to-end behaviour (a run showing on the Runs page) is tested in
tests/unit/cli/test_cloud_run_on_local_runs_omn26622.py. What only this node can fail:
a handler that builds the projection writer itself instead of asking its container for
``ProtocolCloudRunProjection`` (the handler-DI rule), and one that asks for it before the
cheap refusals, so a run that is already stored, or a receipt that cannot be written,
loads the projection contract for nothing.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import pytest

from omnimarket.cloud.model_cloud_delegation import ModelCloudDelegationReceipt
from omnimarket.nodes.node_cloud_run_local_record_effect.container.container_cloud_run_local_record import (
    build_handler,
)
from omnimarket.nodes.node_cloud_run_local_record_effect.handlers.handler_cloud_run_local_record import (
    CloudRunNotRecordableError,
)
from omnimarket.nodes.node_cloud_run_local_record_effect.models.model_cloud_run_record import (
    ModelCloudRunRecordRequest,
)
from omnimarket.projection.sqlite_database import SqliteDatabaseAdapter

pytestmark = pytest.mark.unit


class _Projection:
    """Stands in for the projection writer; remembers what it was handed."""

    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    def handle(self, payload: dict[str, Any]) -> object:
        self.events.append(payload)
        return None


def _db(tmp_path: Path) -> SqliteDatabaseAdapter:
    return SqliteDatabaseAdapter(tmp_path / "delegation.sqlite")


def _with_split(**update: Any) -> ModelCloudDelegationReceipt:
    """A completed receipt as the gateway serves it since OMN-27553, with the split and cost."""
    fields: dict[str, Any] = {
        "workflow_id": str(uuid.uuid4()),
        "tenant_id": str(uuid.uuid4()),
        "correlation_id": str(uuid.uuid4()),
        "workflow_type": "delegation-inference",
        "status": "completed",
        "submitted_at": "2026-08-29T15:00:00Z",
        "completed_at": "2026-08-29T15:00:08Z",
        "terminal_model_used": "receipt-model-under-test",
        "terminal_total_tokens": 99,
        "terminal_latency_ms": 1083,
        "result_content": "A delegation receipt proves what ran.",
        "event_count": 4,
        "projection_row_hash": "31266a6d",
        "terminal_event_hash": "9fe84da7",
        "verifier": "my-laptop",
        "prompt_tokens": 60,
        "completion_tokens": 39,
        "cost_usd": 0.5,
    }
    fields.update(update)
    return ModelCloudDelegationReceipt.model_validate(fields)


def test_the_run_is_written_through_the_container_projection(tmp_path: Path) -> None:
    projection = _Projection()
    receipt = _with_split()
    wrote = build_handler(projection).record(
        receipt, task_type="summarization", endpoint_url="u", db=_db(tmp_path)
    )
    assert wrote is True
    assert [e["correlation_id"] for e in projection.events] == [
        str(receipt.correlation_id)
    ]
    assert projection.events[0]["prompt_tokens"] == 60


@pytest.mark.parametrize("update", [{"prompt_tokens": None}, {"prompt_tokens": 1}])
def test_a_receipt_that_cannot_be_written_never_reaches_the_projection(
    tmp_path: Path, update: dict[str, Any]
) -> None:
    projection = _Projection()
    with pytest.raises(CloudRunNotRecordableError):
        build_handler(projection).record(
            _with_split(**update),
            task_type="summarization",
            endpoint_url="u",
            db=_db(tmp_path),
        )
    assert projection.events == []


def test_the_runtime_entry_records_the_receipt_and_says_so() -> None:
    """The contract's handler must expose handle(): without it every dispatch raises."""
    projection = _Projection()
    result = build_handler(projection).handle(
        ModelCloudRunRecordRequest(receipt=_with_split(), endpoint_url="u")
    )
    assert result.recorded is True
    assert len(projection.events) == 1
    assert projection.events[0]["task_type"] == "unknown"
