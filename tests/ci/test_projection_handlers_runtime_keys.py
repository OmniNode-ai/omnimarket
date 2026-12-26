# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28344: three projection handlers accept the runtime's injected keys.

The runtime's projection arm hands ``handle`` the payload plus every key in
``RUNTIME_INJECTED_KEYS``. Each handler must write what it writes for the bare
record.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from omnimarket.models.evidence_pipeline.wire.model_evidence_validation_result import (
    ModelEvidenceValidationResult,
)
from omnimarket.nodes.node_deployment_evidence_reducer import (
    HandlerDeploymentEvidenceReducer,
)
from omnimarket.nodes.node_evidence_dashboard_reducer.handlers.handler_evidence_dashboard_reducer import (
    HandlerEvidenceDashboardReducer,
)
from omnimarket.nodes.node_projection_delegation_capability_map.handlers import (
    HandlerDelegationCapabilityMapWriter,
)
from omnimarket.nodes.node_projection_delegation_capability_map.lab_run import (
    build_map_run,
)
from omnimarket.projection.handler_shim import RUNTIME_INJECTED_KEYS
from omnimarket.projection.protocol_database import InmemoryDatabaseAdapter
from tests.node_overlay_support import CAPABILITY_MAP_OVERLAY, install_node_overlay

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _capability_map_overlay(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    install_node_overlay(
        monkeypatch,
        tmp_path / "capability_map_overlay_root",
        "node_projection_delegation_capability_map",
        CAPABILITY_MAP_OVERLAY,
    )


_TENANT = UUID("11111111-1111-1111-1111-111111111111")
_T0 = datetime(2026, 10, 1, tzinfo=UTC)
_KEY = (
    "tenant_id",
    "map_run_id",
    "model_key",
    "backend_id",
    "configuration_id",
    "task_class",
    "size_band",
)


def _items(
    n: int, adequate: int, *, task_class: str = "code_review", **extra: Any
) -> list[dict[str, Any]]:
    return [
        {
            "item_key": f"{task_class}-{i}:0",
            "task_class": task_class,
            "label": "adequate" if i < adequate else "inadequate",
            "prompt_snapshot": f"Review this hunk {i}: def f(x): return x + 1",
            "observed_at": _T0 + timedelta(minutes=i),
            "rubric_version": "ev4-blind-v1",
            "rater_role": "blind_model:test-rater",
            "model_key": "test-model",
            "backend_id": "local-url",
        }
        | extra
        for i in range(n)
    ]


class _Store:
    """Loop-bound adapter double that keeps the table's conflict key and guard."""

    def __init__(self) -> None:
        self.rows: dict[tuple[Any, ...], dict[str, Any]] = {}
        self.loop: asyncio.AbstractEventLoop | None = None

    async def connect(self) -> None:
        assert self.loop is None
        self.loop = asyncio.get_running_loop()

    async def close(self) -> None:
        self.loop = None

    async def execute(
        self, query: str, *params: Any, tenant: str | None = None
    ) -> list[dict[str, Any]]:
        assert self.loop is asyncio.get_running_loop()
        assert (
            "ON CONFLICT (tenant_id, map_run_id, model_key, backend_id, configuration_id,"
            in query
        )
        assert "observed_at < EXCLUDED.observed_at" in query
        columns = query.split("(", 1)[1].split(")", 1)[0].replace("\n", "").split(",")
        row = dict(zip([c.strip() for c in columns], params, strict=True))
        assert isinstance(row["tenant_id"], UUID)
        assert tenant == str(row["tenant_id"])
        assert isinstance(row["observed_at"], datetime)
        json.loads(row["configuration_parameters"])
        key = tuple(row[c] for c in _KEY)
        if key in self.rows and self.rows[key]["observed_at"] >= row["observed_at"]:
            return []
        self.rows[key] = row
        return [{"map_run_id": row["map_run_id"]}]


def _writer(store: _Store) -> HandlerDelegationCapabilityMapWriter:
    writer = HandlerDelegationCapabilityMapWriter()
    writer.__dict__["_db"] = store
    return writer


def _run_payload(items: list[dict[str, Any]]) -> dict[str, Any]:
    run, _ = build_map_run(_TENANT, items)
    return run.model_dump(mode="json")


def _passing_validation(
    *, deployment_id: str, run: str
) -> ModelEvidenceValidationResult:
    return ModelEvidenceValidationResult(
        correlation_id=f"corr-{run}",
        validation_run_id=run,
        ticket_id="OMN-12578",
        repository="omnimarket",
        contract_hash="sha256:contract-omn-12578",
        evidence_bundle_hash="sha256:bundle-omn-12578",
        verifier_identity="omnimarket.node_contract_matcher_compute",
        validator_version="evidence-readiness-native-v1",
        validated_at="2026-06-01T20:00:00Z",
        validation_state="PASSED",
        evidence_lifecycle_state="VALIDATED",
        topology_affecting=True,
        evidence_refs=(f"deployment:{deployment_id}",),
    )


def _injected(db: object) -> dict[str, object]:
    """One value of the runtime's own type for every key it injects."""
    values: dict[str, object] = {
        "_db": db,
        "_event_type": "omnimarket.runtime-keys",
        "_topic": "onex.evt.omnimarket.runtime-keys.v1",  # onex-topic-allow: test value
        "_partition": 3,
        "_offset": 42,
        "_envelope_id": UUID("33333333-3333-3333-3333-333333333333"),
        "_envelope_timestamp": datetime(2026, 6, 1, 20, tzinfo=UTC),
        "_tenant_id": str(_TENANT),
    }
    return {key: values[key] for key in RUNTIME_INJECTED_KEYS}


def _written(db: InmemoryDatabaseAdapter) -> dict[str, list[dict[str, object]]]:
    """Every row written, without the wall-clock ``updated_at``."""
    return {
        table: [{k: v for k, v in row.items() if k != "updated_at"} for row in rows]
        for table, rows in db.tables.items()
    }


def test_capability_map_writer_accepts_runtime_keys() -> None:
    record = _run_payload(_items(4, 2))
    bare_store, injected_store = _Store(), _Store()

    _writer(bare_store).handle(dict(record))
    _writer(injected_store).handle(record | _injected(injected_store))

    assert bare_store.rows
    assert injected_store.rows == bare_store.rows


def test_deployment_evidence_reducer_accepts_runtime_keys() -> None:
    record = _passing_validation(
        deployment_id="deploy-runtime-keys", run="run-1"
    ).model_dump(mode="json")
    bare_db, injected_db = InmemoryDatabaseAdapter(), InmemoryDatabaseAdapter()

    HandlerDeploymentEvidenceReducer().handle(record | {"_db": bare_db})
    HandlerDeploymentEvidenceReducer().handle(record | _injected(injected_db))

    assert _written(bare_db)
    assert _written(injected_db) == _written(bare_db)


def test_evidence_dashboard_reducer_accepts_runtime_keys() -> None:
    record: dict[str, object] = {
        "event_id": "event-runtime-keys",
        "source_event_type": "evidence-validated",
        "source_event_hash": "sha256:" + "a" * 64,
        "projection_cursor": "cursor-1",
        "correlation_id": "corr-runtime-keys",
        "topic": "onex.evt.omnimarket.evidence-validated.v1",  # onex-topic-allow: test value
        "ticket_id": "OMN-28344",
        "observed_at": "2026-06-01T20:00:00Z",
        "emitted_at": "2026-06-01T20:00:01Z",
    }
    bare_db, injected_db = InmemoryDatabaseAdapter(), InmemoryDatabaseAdapter()

    HandlerEvidenceDashboardReducer().handle(record | {"_db": bare_db})
    HandlerEvidenceDashboardReducer().handle(record | _injected(injected_db))

    assert _written(bare_db)
    assert _written(injected_db) == _written(bare_db)
