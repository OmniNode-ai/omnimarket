# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27474 AC4: the Runs read serves the run duration a cloud run records.

A run answered in the cloud reaches ``delegation_events`` through the canonical
terminal (``_canonical_result_to_task_delegated_payload``), which stores its
duration in ``delegation_latency_ms`` only. A local run goes through the
delegate-skill terminal, which fills both ``latency_ms`` and
``delegation_latency_ms``. The decisions read (Runs, Workflow, Delegation
Evidence) served ``latency_ms`` alone, so on dev.dash.omninode.ai on 2026-12-17
every one of 19 runs read "Not measured" for its duration while the row held it.

Failure modes this file is written against:

* the decisions read does not serve ``delegation_latency_ms``, so a cloud run's
  stored duration never reaches the page (the bug);
* the canonical terminal stops storing its duration, so the column the page
  reads is empty for a reason this file would not otherwise see;
* serving the new column changes what a local run's row serves for
  ``latency_ms``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from omnimarket.nodes.node_projection_delegation.handlers.handler_projection_delegation import (
    TABLE,
    HandlerProjectionDelegation,
)
from omnimarket.nodes.node_projection_read_effect.handlers.handler_projection_read import (
    HandlerProjectionRead,
)
from omnimarket.nodes.node_projection_read_effect.models import (
    ModelProjectionReadRequest,
)
from omnimarket.projection.discovery import build_projection_topic_map
from omnimarket.projection.sqlite_database import SqliteDatabaseAdapter
from tests.helpers.tenant_registry import (
    PROJECTION_TENANT_SLUG,
    seed_tenant_registry,
)

_OVERLAY_ENV = "OMNIMARKET_PROJECTION_RUNTIME_BINDING_OVERLAY"
_DECISIONS = "onex.snapshot.projection.delegation.decisions.v1"
# The duration of run 78daec6b on dev.dash.omninode.ai, read 2026-12-17 13:33Z.
_CLOUD_DURATION_MS = 15636


def _canonical_terminal() -> dict[str, Any]:
    """A cloud run's terminal, as the gateway's canonical result reaches the projection."""
    return {
        "tenant_id": PROJECTION_TENANT_SLUG,
        "_event_type": "delegation-completed",
        "correlation_id": str(uuid4()),
        "task_type": "test",
        "model_used": "nvidia/nemotron-3.5-super-vl:free",
        "quality_passed": True,
        "route": "byok-openrouter",
        "latency_ms": _CLOUD_DURATION_MS,
    }


def _skill_terminal(duration_ms: int) -> dict[str, Any]:
    """A local run's delegate-skill terminal."""
    return {
        "tenant_id": PROJECTION_TENANT_SLUG,
        "status": "completed",
        "correlation_id": str(uuid4()),
        "task_type": "test",
        "provider": "local",
        "model_name": "qwen3.8-27b",
        "response": "ok",
        "quality_gate_passed": True,
        "quality_gates_failed": [],
        "attempts": [],
        "metrics": {
            "input_tokens": 10,
            "output_tokens": 20,
            "total_tokens": 30,
            "tokens_to_compliance": 30,
            "compliance_attempts": 1,
            "cost_usd": 0.0,
            "cost_savings_usd": 0.0,
            "latency_ms": duration_ms,
        },
    }


def _write(db: SqliteDatabaseAdapter, payload: dict[str, Any]) -> dict[str, Any]:
    seed_tenant_registry(db)
    HandlerProjectionDelegation().handle({**payload, "_db": db})
    (row,) = db.query(TABLE, {"correlation_id": payload["correlation_id"]})
    return dict(row)


async def _read_decisions(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, db_path: Path, tenant_id: str
) -> list[dict[str, Any]]:
    overlay = tmp_path / "projection_binding.yaml"
    overlay.write_text(
        f"kafka_bootstrap_servers: inmemory\ndatabase_url: 'sqlite:///{db_path}'\n",
        encoding="utf-8",
    )
    monkeypatch.setenv(_OVERLAY_ENV, str(overlay))
    cfg = build_projection_topic_map()[_DECISIONS]
    handler = HandlerProjectionRead(topic_map={_DECISIONS: cfg})
    try:
        result = await handler.handle(
            ModelProjectionReadRequest(topic=_DECISIONS, tenant_id=tenant_id)
        )
    finally:
        await handler.close()
    assert result.ok is True, result
    return [dict(row) for row in result.rows]


@pytest.mark.unit
def test_a_cloud_run_stores_its_duration_in_delegation_latency_ms_only(
    tmp_path: Path,
) -> None:
    row = _write(SqliteDatabaseAdapter(tmp_path / "local.db"), _canonical_terminal())
    assert row["delegation_latency_ms"] == _CLOUD_DURATION_MS
    assert row["latency_ms"] is None


@pytest.mark.unit
async def test_the_decisions_read_serves_a_cloud_runs_duration(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    db_path = tmp_path / "local.db"
    stored = _write(SqliteDatabaseAdapter(db_path), _canonical_terminal())
    (served,) = await _read_decisions(
        monkeypatch, tmp_path, db_path, str(stored["tenant_id"])
    )
    assert served.get("delegation_latency_ms") == _CLOUD_DURATION_MS


@pytest.mark.unit
async def test_a_local_runs_served_duration_is_unchanged(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    db_path = tmp_path / "local.db"
    stored = _write(SqliteDatabaseAdapter(db_path), _skill_terminal(4200))
    (served,) = await _read_decisions(
        monkeypatch, tmp_path, db_path, str(stored["tenant_id"])
    )
    assert served["latency_ms"] == stored["latency_ms"]
    assert served["latency_ms"] is not None
