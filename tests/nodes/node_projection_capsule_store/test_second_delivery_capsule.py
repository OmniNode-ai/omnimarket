# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28338: a score record given twice leaves the capsule row as one delivery does."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml
from omnibase_core.enums.enum_context_factor import EnumContextFactor

from omnimarket.nodes.node_projection_capsule_store.handlers.handler_capsule_store_projection import (
    HandlerCapsuleStoreProjection,
    ModelCapsuleScoredEvent,
)
from omnimarket.nodes.node_projection_capsule_store.models.model_capsule_identity import (
    EnumCapsuleSchemaVersion,
)
from omnimarket.projection.protocol_database import InmemoryDatabaseAdapter

pytestmark = pytest.mark.unit

_HANDLER = HandlerCapsuleStoreProjection()
_T0 = datetime(2026, 6, 8, 12, 0, tzinfo=UTC)


def _score(hours: int, rate: float) -> ModelCapsuleScoredEvent:
    return ModelCapsuleScoredEvent(
        factor=EnumContextFactor.EXEMPLAR,
        content="exemplar body",
        source_artifact="exemplars/foo.py",
        source_commit="abc123",
        schema_version=EnumCapsuleSchemaVersion.V1,
        validity_scope="repo:omnimarket",
        final_success_rate=rate,
        first_pass_rate=rate,
        cost_per_success_usd=0.42,
        event_timestamp=_T0 + timedelta(hours=hours),
    )


def _row(db: InmemoryDatabaseAdapter) -> dict[str, Any]:
    (row,) = db.query("capsule_store")
    return dict(row)


def test_second_delivery_capsule_leaves_one_delivery() -> None:
    db = InmemoryDatabaseAdapter()
    _HANDLER.project(_score(0, 0.8), db)
    once = _row(db)

    result = _HANDLER.project(_score(0, 0.8), db)

    assert result.rows_upserted == 0
    assert _row(db) == once


def test_second_delivery_capsule_after_a_later_score_changes_nothing() -> None:
    db = InmemoryDatabaseAdapter()
    _HANDLER.project(_score(0, 0.8), db)
    _HANDLER.project(_score(1, 0.3), db)
    later = _row(db)
    assert later["hit_count"] == 2
    assert later["success_rate"] == 0.3

    _HANDLER.project(_score(0, 0.8), db)

    assert _row(db) == later


def test_second_delivery_capsule_counts_a_later_score_over_a_stored_datetime() -> None:
    # Postgres returns TIMESTAMPTZ as a datetime, not as the text the handler wrote.
    db = InmemoryDatabaseAdapter()
    _HANDLER.project(_score(0, 0.8), db)
    db.tables["capsule_store"][0]["last_scored"] = _T0

    assert _HANDLER.project(_score(0, 0.8), db).rows_upserted == 0
    assert _HANDLER.project(_score(2, 0.9), db).rows_upserted == 1
    assert _row(db)["hit_count"] == 2


def test_second_delivery_capsule_is_declared_idempotent() -> None:
    contract = yaml.safe_load(
        (
            Path(__file__).resolve().parents[3]
            / "src/omnimarket/nodes/node_projection_capsule_store/contract.yaml"
        ).read_text()
    )
    assert contract["descriptor"]["idempotent"] is True
