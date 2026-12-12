# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26622 AC1: a gateway run's terminal event reaches the local dashboard's Runs exposure.

A recorded gateway terminal (the canonical ``delegation-completed.v1`` wire object the
gateway's workflow row is closed by) is written by the delegation projection writer into the
local SQLite store, then read back through ``onex dashboard``'s served Runs exposure
(``delegation.decisions.v1``) as the local install reads it. The run id on the page is the
receipt's correlation id; model and tokens are the receipt's.
"""

from __future__ import annotations

from pathlib import Path
from urllib.parse import quote
from uuid import UUID

import pytest
import yaml
from fastapi.testclient import TestClient

from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_result import (
    ModelDelegationResult,
)
from omnimarket.nodes.node_local_dashboard_serve_effect.handlers.handler_local_dashboard_serve import (
    create_dashboard_app,
)
from omnimarket.nodes.node_projection_delegation.handlers.handler_projection_delegation import (
    HandlerProjectionDelegation,
)
from omnimarket.nodes.node_projection_read_effect.handlers.handler_projection_read import (
    HandlerProjectionRead,
)
from omnimarket.nodes.node_projection_read_effect.ports.sqlite_row_source import (
    SqliteTableRowSource,
)
from omnimarket.projection.discovery import load_projection_exposures_from_contract
from omnimarket.projection.sqlite_database import SqliteDatabaseAdapter
from omnimarket.projection.tenant_registry_resolution import (
    TenantRegistryResolutionError,
)

_LOCAL_TENANT = "0af28cd0-0654-42e0-a050-358ee8240940"
_OTHER_TENANT = "7d1c9a52-3b0e-4c7e-8f55-0b6f0d7c1a11"
_RUN_ID = "5e0c1f6a-2b7d-4c3e-9a41-26622000a001"
_OTHER_RUN_ID = "5e0c1f6a-2b7d-4c3e-9a41-26622000b002"
_RUNS = "onex.snapshot.projection.delegation.decisions.v1"
_COMPLETED = "onex.evt.omnibase-infra.delegation-completed.v1"
_CONTRACT = (
    Path(__file__).resolve().parents[2]
    / "src/omnimarket/nodes/node_projection_delegation/contract.yaml"
)
_TOPICS = {
    cfg.topic: cfg
    for cfg in load_projection_exposures_from_contract(
        yaml.safe_load(_CONTRACT.read_text(encoding="utf-8")),
        "node_projection_delegation",
        _CONTRACT,
    )
}


def _gateway_terminal(*, run_id: str, tenant_id: str) -> dict[str, object]:
    """A recorded gateway terminal: the producer's own ModelDelegationResult, on the wire."""
    result = ModelDelegationResult(
        correlation_id=UUID(run_id),
        task_type="reasoning",
        model_used="gateway-model-a",
        endpoint_url="https://gateway.invalid/v1",
        route="gateway",
        provider="gateway-provider",
        content="answer",
        quality_passed=True,
        latency_ms=812,
        prompt_tokens=120,
        completion_tokens=33,
        total_tokens=153,
        fallback_to_claude=False,
        cumulative_attempt_cost=0.0042,
        cost_tier_name="cloud",
        tenant_id=tenant_id,
    )
    return {**result.model_dump(mode="json"), "_db": None, "_event_type": _COMPLETED}


def _mirror(db: SqliteDatabaseAdapter, tenant: str) -> None:
    """Give the local store the registry mirror row the writer confirms a tenant UUID against."""
    with db._connect() as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS tenant_registry_mirror "
            "(tenant_uuid TEXT PRIMARY KEY, tenant_slug TEXT)"
        )
        conn.execute(
            "INSERT OR REPLACE INTO tenant_registry_mirror VALUES (?, ?)",
            (tenant, f"slug-{tenant[:8]}"),
        )


def _write(db: SqliteDatabaseAdapter, run_id: str, tenant: str) -> None:
    payload = _gateway_terminal(run_id=run_id, tenant_id=tenant)
    payload["_db"] = db
    HandlerProjectionDelegation().handle(payload)


def _client(path: Path) -> TestClient:
    source = SqliteTableRowSource(path)
    return TestClient(
        create_dashboard_app(
            handler=HandlerProjectionRead(topic_map=_TOPICS, row_source=source),
            tenant=_LOCAL_TENANT,
            topic_map=_TOPICS,
            row_source=source,
        )
    )


def _runs(client: TestClient) -> list[dict[str, object]]:
    response = client.get(f"/projection/{_RUNS}?tenant={quote(_LOCAL_TENANT)}")
    assert response.status_code == 200, response.json()
    rows: list[dict[str, object]] = response.json()["rows"]
    return rows


def test_gateway_terminal_is_refused_by_the_local_store_with_the_named_cause(
    tmp_path: Path,
) -> None:
    """The absence, named: the bus-less local store has no tenant registry mirror.

    ``onex dashboard`` reads ``default_evidence_db_path()``, a SQLite file only the
    in-process ``onex delegate`` writers fill; no consumer carries a bus terminal into
    it. Handing the gateway's terminal to the same writer is refused because the
    gateway's verified tenant UUID is confirmed against ``tenant_registry_mirror``
    (OMN-16831), a relation the local store does not have. The run never reaches Runs.
    """
    path = tmp_path / "local.sqlite"
    db = SqliteDatabaseAdapter(path)
    with pytest.raises(TenantRegistryResolutionError, match="tenant_registry_mirror"):
        _write(db, _RUN_ID, _LOCAL_TENANT)
    assert [r for r in _runs(_client(path)) if r.get("correlation_id") == _RUN_ID] == []


def test_with_the_tenant_mirrored_the_gateway_run_shows_with_the_receipts_fields(
    tmp_path: Path,
) -> None:
    path = tmp_path / "local.sqlite"
    db = SqliteDatabaseAdapter(path)
    _mirror(db, _LOCAL_TENANT)
    _write(db, _RUN_ID, _LOCAL_TENANT)
    shown = [r for r in _runs(_client(path)) if r.get("correlation_id") == _RUN_ID]
    assert len(shown) == 1
    assert shown[0]["model_name"] == "gateway-model-a"
    assert shown[0]["tokens_input"] == 120
    assert shown[0]["tokens_output"] == 33


def test_another_tenants_run_and_an_unknown_id_never_show(tmp_path: Path) -> None:
    path = tmp_path / "local.sqlite"
    db = SqliteDatabaseAdapter(path)
    _mirror(db, _LOCAL_TENANT)
    _mirror(db, _OTHER_TENANT)
    _write(db, _RUN_ID, _LOCAL_TENANT)
    _write(db, _OTHER_RUN_ID, _OTHER_TENANT)
    ids = {r.get("correlation_id") for r in _runs(_client(path))}
    assert _RUN_ID in ids
    assert _OTHER_RUN_ID not in ids
    assert "unknown-run" not in ids
