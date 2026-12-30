# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28344: projection handlers accept the runtime's injected keys.

The runtime's projection arm hands ``handle`` the payload plus every key in
``RUNTIME_INJECTED_KEYS``. Each handler must write what it writes for the bare
record.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from omnibase_core.models.container.model_onex_container import ModelONEXContainer
from omnibase_infra.runtime.auto_wiring import handler_wiring
from omnibase_infra.runtime.auto_wiring.discovery import discover_contracts_from_paths
from pydantic import BaseModel, ConfigDict, ValidationError

from omnimarket.adapters.asyncpg_adapter import AsyncpgAdapter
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
from omnimarket.projection.runner import BaseProjectionRunner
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


_NODES = Path(__file__).resolve().parents[2] / "src" / "omnimarket" / "nodes"

# Projection-arm handlers this test cannot construct with no argument, so it
# cannot hand them a record. Entries only leave.
_CANNOT_CONSTRUCT = frozenset(
    {
        "consumer_flow_stall_alert_effect:HandlerConsumerFlowStallAlert",
        "node_delegation_routing_reducer:HandlerRoutingIntent",
        "node_llm_delegation_call_effect:HandlerDelegationTarget",
        "node_llm_delegation_call_effect:HandlerLabJobDelegation",
        "node_llm_delegation_call_effect:HandlerTenantInferenceIntent",
    }
)


def _projection_handlers() -> tuple[list[tuple[str, Any, tuple[str, ...]]], set[str]]:
    """Every handler the runtime wires to its projection arm, and the unbuildable.

    The runtime's own rule: a contract with ``db_io.db_tables`` and no
    ``state_io``, for each routed handler that is not a typed def-B handler.
    """
    manifest = discover_contracts_from_paths(sorted(_NODES.glob("*/contract.yaml")))
    assert not manifest.errors
    built: list[tuple[str, Any, tuple[str, ...]]] = []
    unbuildable: set[str] = set()
    for contract in manifest.contracts:
        if contract.db_io is None or not contract.db_io.db_tables:
            continue
        if handler_wiring._read_state_io(contract.contract_path):
            continue
        routing = contract.handler_routing
        refs = (
            {(e.handler.module, e.handler.name) for e in routing.handlers}
            if routing
            else set()
        )
        topics = (
            tuple(contract.event_bus.subscribe_topics) if contract.event_bus else ()
        )
        for module, name in sorted(refs):
            label = f"{contract.name}:{name}"
            try:
                cls = handler_wiring._import_handler_class(module, name)
                # The runtime hands the delegation writer its container (OMN-28681).
                needs = name == "DelegationProjectionWriter"
                handler = cls(ModelONEXContainer()) if needs else cls()
            except Exception:
                unbuildable.add(label)
                continue
            if handler_wiring._typed_def_b_input_model(handler) is None:
                built.append((label, handler, topics))
    return built, unbuildable


class _AnyStore(InmemoryDatabaseAdapter):
    """Answers every call a runner makes on its own database, holding nothing."""

    async def connect(self) -> None:
        return None

    async def close(self) -> None:
        return None

    async def execute(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        return []

    async def fetch(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        return []


def _bind_fake_databases(monkeypatch: pytest.MonkeyPatch) -> None:
    """Let a runner that opens its own database reach its parsing."""

    async def _no_op(self: object) -> None:
        return None

    monkeypatch.setenv("OMNIDASH_ANALYTICS_DB_URL", "postgresql://unused@localhost/db")
    for method in ("connect", "close", "execute", "execute_in_transaction"):
        monkeypatch.setattr(
            AsyncpgAdapter,
            method,
            getattr(_AnyStore, method, _AnyStore.execute),
            raising=False,
        )
    monkeypatch.setattr(BaseProjectionRunner, "_connect_standalone_databases", _no_op)
    monkeypatch.setattr(BaseProjectionRunner, "_close_standalone_databases", _no_op)

    def _own_database(runner: BaseProjectionRunner, *_: object, **__: object) -> Any:
        return runner.db

    monkeypatch.setattr(BaseProjectionRunner, "db_for", _own_database)


def _refused_keys(error: BaseException | None) -> set[str]:
    """Injected keys a validation error anywhere in the chain calls extra."""
    refused: set[str] = set()
    while error is not None:
        if isinstance(error, ValidationError):
            refused |= {
                str(part)
                for detail in error.errors()
                if detail["type"] in {"extra_forbidden", "unexpected_keyword_argument"}
                for part in detail["loc"]
                if part in RUNTIME_INJECTED_KEYS
            }
        if isinstance(error, TypeError) and "unexpected keyword argument" in str(error):
            refused |= {k for k in RUNTIME_INJECTED_KEYS if f"'{k}'" in str(error)}
        error = error.__cause__ or error.__context__
    return refused


def _logged_refusals(messages: list[str]) -> set[str]:
    """Injected keys a handler that swallows its validation error named in a log."""
    return {
        key
        for message in messages
        for key in RUNTIME_INJECTED_KEYS
        if f"{key}\n  Extra inputs are not permitted" in message
    }


def _refusals(
    handler: Any, topics: tuple[str, ...], caplog: pytest.LogCaptureFixture
) -> set[str]:
    """Hand ``handler`` the injected record once per subscribed topic."""
    refused: set[str] = set()
    for topic in topics or ("",):
        delivery = _injected(InmemoryDatabaseAdapter())
        delivery["_topic"] = topic
        delivery["_event_type"] = handler_wiring._derive_projection_event_type(
            topic, None, topics
        )
        caplog.clear()
        try:
            result = handler.handle(delivery)
            if inspect.isawaitable(result):
                asyncio.run(asyncio.wait_for(result, timeout=20))
        except Exception as error:
            # Any other failure is the thin record's, not a refused key.
            refused |= _refused_keys(error)
        refused |= _logged_refusals(
            [
                f"{r.getMessage()} {r.exc_info[1] if r.exc_info else ''}"
                for r in caplog.records
            ]
        )
    return refused


def test_every_projection_handler_accepts_runtime_keys(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    _bind_fake_databases(monkeypatch)
    # The stall alert builds only where this names a database; hold one reading.
    monkeypatch.delenv("OMNINODE_INTERNAL_DB_URL", raising=False)
    caplog.set_level(logging.DEBUG)
    handlers, unbuildable = _projection_handlers()

    refused = {
        label: sorted(keys)
        for label, handler, topics in handlers
        if (keys := _refusals(handler, topics, caplog))
    }

    assert refused == {}
    assert handlers
    assert unbuildable == _CANNOT_CONSTRUCT


def test_every_projection_handler_check_sees_a_refusing_handler(
    caplog: pytest.LogCaptureFixture,
) -> None:
    class _Strict(BaseModel):
        model_config = ConfigDict(extra="forbid")

    class _Refusing:
        def handle(self, input_data: dict[str, object]) -> None:
            _Strict.model_validate({k: v for k, v in input_data.items() if k != "_db"})

    assert _refusals(
        _Refusing(), ("onex.evt.a.b.v1",), caplog
    ) == (  # onex-topic-allow: test value
        set(RUNTIME_INJECTED_KEYS) - {"_db"}
    )
