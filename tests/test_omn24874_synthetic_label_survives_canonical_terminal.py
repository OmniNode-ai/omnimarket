# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-24874: a synthetic run keeps its experiment label when a canonical terminal lands second.

The delegate-skill terminal carries the run's provenance (traffic class synthetic) and folds to
``data_source = experiment``. The canonical delegation-completed terminal for the same correlation
carries no provenance, so it folded to the envelope's ``real`` and overwrote the label: the Runs
list read the synthetic run as organic and the tenant totals counted it (R8, runs up by
two, 2026-12-10T22:48Z and 23:01Z). A stored experiment label is kept unless the incoming
terminal states a data source of its own other than the default ``real``.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from omnimarket.adapters.asyncpg_adapter import AsyncpgAdapter
from omnimarket.nodes.node_projection_delegation.handlers.handler_delegation import (
    DelegationProjectionRunner,
)
from omnimarket.nodes.node_projection_delegation.handlers.handler_projection_delegation import (
    HandlerProjectionDelegation,
)
from omnimarket.projection.protocol_database import InmemoryDatabaseAdapter
from tests.helpers.tenant_registry import PROJECTION_TENANT_UUID, seed_tenant_registry
from tests.unit.projection.test_delegation_data_source_experiment_omn19448 import (
    recorded_terminal,
)


def _canonical_for(correlation_id: str) -> dict[str, Any]:
    return {
        "_event_type": "onex.evt.omnibase-infra.delegation-completed.v1",
        "correlation_id": correlation_id,
        "tenant_id": str(PROJECTION_TENANT_UUID),
        "task_type": "summarization",
        "model_used": "Qwen3.8-27B",
        "quality_passed": True,
        "operational_outcome": "completed",
        "content_verdict": "usable",
        "cumulative_attempt_cost": 0.0,
        "final_attempt_cost": 0.0,
        "prompt_tokens": 319,
        "completion_tokens": 154,
        "cost_tier_name": "local_qwen",
        "timestamp": "2099-01-01T00:00:00+00:00",
    }


@pytest.mark.unit
def test_sync_writer_keeps_experiment_when_canonical_lands_second() -> None:
    db = InmemoryDatabaseAdapter()
    seed_tenant_registry(db)
    payload = recorded_terminal("synthetic")
    payload["tenant_id"] = str(PROJECTION_TENANT_UUID)
    cid = str(payload["correlation_id"])
    handler = HandlerProjectionDelegation()
    handler.handle({**payload, "_db": db})
    assert db.query("delegation_events", {"correlation_id": cid})[0]["data_source"] == (
        "experiment"
    )
    handler.handle({**_canonical_for(cid), "_db": db})
    rows = db.query("delegation_events", {"correlation_id": cid})
    assert len(rows) == 1
    assert rows[0]["data_source"] == "experiment"


@pytest.mark.unit
def test_sync_writer_keeps_experiment_when_a_later_terminal_has_no_provenance() -> None:
    db = InmemoryDatabaseAdapter()
    seed_tenant_registry(db)
    payload = recorded_terminal("synthetic")
    payload["tenant_id"] = str(PROJECTION_TENANT_UUID)
    cid = str(payload["correlation_id"])
    handler = HandlerProjectionDelegation()
    handler.handle({**payload, "_db": db})
    later = {k: v for k, v in payload.items() if k != "provenance"}
    handler.handle({**later, "_db": db})
    rows = db.query("delegation_events", {"correlation_id": cid})
    assert len(rows) == 1
    assert rows[0]["data_source"] == "experiment"


@pytest.mark.unit
async def test_async_writer_keeps_experiment_when_canonical_lands_second() -> None:
    stored: dict[str, Any] = {"correlation_id": "c1", "data_source": "experiment"}
    db = MagicMock(spec=AsyncpgAdapter)
    db.execute = AsyncMock(return_value=[stored])
    runner = DelegationProjectionRunner()
    runner._db = db
    row: dict[str, object] = {"correlation_id": "c1", "data_source": "real"}
    await runner._preserve_existing_evidence_async(row)
    assert row["data_source"] == "experiment"


@pytest.mark.unit
async def test_async_writer_does_not_demote_a_fixture_seed() -> None:
    stored: dict[str, Any] = {"correlation_id": "c1", "data_source": "experiment"}
    db = MagicMock(spec=AsyncpgAdapter)
    db.execute = AsyncMock(return_value=[stored])
    runner = DelegationProjectionRunner()
    runner._db = db
    row: dict[str, object] = {"correlation_id": "c1", "data_source": "fixture"}
    await runner._preserve_existing_evidence_async(row)
    assert row["data_source"] == "fixture"
