# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""With no overlay clone and no overlay root, a tenant key resolves and a delegation request is routed (OMN-27465).

A customer's machine declares no overlay root and holds no overlay clone. The routing path reads the settings store,
then the contract default; a root the process itself declares is still read, and no root the resolver adds is ever
searched.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from omnimarket.handlers import node_overlay_reader
from omnimarket.handlers.execution_budget_overlay import resolve_execution_budget
from omnimarket.handlers.overlay_store import declared_source
from omnimarket.handlers.routing import delegation_backend_resolution as resolution
from omnimarket.handlers.routing import routing_tiers_path
from omnimarket.inference.secret_store_resolver import (
    resolve_tenant_scoped_api_key_async,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_local_delegation_dispatch import (
    LocalDelegationDispatchPort,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.nodes.node_delegation_routing_reducer.handlers import (
    handler_delegation_routing as routing,
)
from omnimarket.nodes.node_llm_delegation_call_effect import (
    ModelLlmDelegationCallRequest,
    ModelLlmDelegationCallResult,
)
from omnimarket.nodes.node_secret_store_effect.handlers import handler_secret_store
from omnimarket.projection.protocol_database import InmemoryDatabaseAdapter
from omnimarket.routing.tenant_overlay_resolver import (
    TENANT_OVERLAY_TABLE,
    resolve_tenant_overlay,
)
from tests.helpers.tenant_registry import mirror_tenant_in_store

pytestmark = [
    pytest.mark.unit,
    pytest.mark.usefixtures("stub_provider_quota_reader"),
]

TENANT = "acme-corp"
SECRET_REF = "tenant.acme.api_key"
# Not a credential: the value the fake environment hands back for the tenant's reference.
SECRET_VALUE = "fixture-value"


class _FakeStore:
    def __init__(self, documents: Mapping[str, Any]) -> None:
        self.documents = dict(documents)
        self.reads: list[str] = []

    async def write_version(self, record: Any) -> bool:
        raise AssertionError("a reader never writes the store")

    async def read_current(self, overlay_id: str) -> dict[str, Any] | None:
        self.reads.append(overlay_id)
        document = self.documents.get(overlay_id)
        return None if document is None else {"document": document}


def _reset_routing_caches() -> None:
    routing._load_bifrost_endpoints.cache_clear()
    routing._get_task_class_contract.cache_clear()
    routing._config = None
    routing._config_spread_peers = None
    routing._config_spread_weights = None


@pytest.fixture
def searched_roots(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Iterator[list[str]]:
    """A machine with no overlay clone and no overlay root; records every overlay root search."""
    searched: list[str] = []

    def _record(*_args: object, **_kwargs: object) -> tuple[str, ...]:
        searched.append("overlay root search")
        return ()

    monkeypatch.setattr(node_overlay_reader, "resolved_overlay_roots", _record)
    for name in (
        "ONEX_SKILL_OVERLAY_ROOTS",
        "OVERLAYS_CLONE",
        "OMNI_HOME",
        "OMNIBASE_PATH",
        "ONEX_SETTINGS_STORE_KIND",
        "ONEX_SECRET_RESOLVER_CONFIG_PATH",
        "BIFROST_CONTRACT_PATH",
        "BIFROST_OVERLAY_PATH",
        "DELEGATION_ROUTING_TIERS_PATH",
        "DELEGATION_ROUTING_OVERLAY_PATH",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    _reset_routing_caches()
    try:
        yield searched
    finally:
        _reset_routing_caches()


def _declare_store(
    monkeypatch: pytest.MonkeyPatch, documents: Mapping[str, Any]
) -> _FakeStore:
    store = _FakeStore(documents)
    monkeypatch.setattr(
        declared_source,
        "resolve_declared_overlay_store",
        lambda *_args, **_kwargs: store,
    )
    return store


async def test_tenant_key_resolves_and_request_routes(
    searched_roots: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TENANT_ACME_API_KEY", SECRET_VALUE)
    db = InmemoryDatabaseAdapter()
    db.upsert(
        TENANT_OVERLAY_TABLE,
        "tenant_id,task_type",
        {
            "tenant_id": TENANT,
            "task_type": "code_generation",
            "backend_id": "tenant-own-provider",
            "provider": "fixture-provider",
            "endpoint_url": "https://tenant.example.com/v1/chat/completions",
            "model_name": "tenant-model-x",
            "secret_ref": SECRET_REF,
            "timeout_ms": None,
            "max_tokens": None,
        },
    )

    key = await resolve_tenant_scoped_api_key_async(SECRET_REF, tenant_id=TENANT)
    decision = routing.delta(
        ModelDelegationRequest(
            correlation_id=uuid4(),
            task_type="code_generation",
            prompt="x" * 100,
            emitted_at=datetime.now(tz=UTC),
            tenant_id=TENANT,
        ),
        tenant_overlay=resolve_tenant_overlay(
            db, tenant_id=TENANT, task_type="code_generation"
        ),
    )

    assert key is not None
    assert key.get_secret_value() == SECRET_VALUE
    assert decision.selected_model == "tenant-model-x"
    assert searched_roots == []


def test_routing_ladder_and_overlay_default_without_a_root_search(
    searched_roots: list[str],
) -> None:
    assert (
        routing_tiers_path.resolve_routing_tiers_path()
        == routing_tiers_path.ROUTING_TIERS_PACKAGED_DEFAULT_PATH
    )
    assert routing_tiers_path.resolve_delegation_routing_overlay_path() is None
    assert searched_roots == []


def test_root_the_process_declares_is_still_read(
    searched_roots: list[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    declared = tmp_path / "mounted"
    for node in (
        routing_tiers_path.ROUTING_TIERS_OVERLAY_NODE,
        routing_tiers_path.ROUTING_OVERLAY_STORE_ID,
    ):
        (declared / node).mkdir(parents=True)
        (declared / node / "overlay.yaml").write_text("{}\n", encoding="utf-8")
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(declared))

    assert routing_tiers_path.resolve_routing_tiers_path() == (
        declared / routing_tiers_path.ROUTING_TIERS_OVERLAY_NODE / "overlay.yaml"
    )
    assert routing_tiers_path.resolve_delegation_routing_overlay_path() == (
        declared / routing_tiers_path.ROUTING_OVERLAY_STORE_ID / "overlay.yaml"
    )
    assert searched_roots == []


def test_secret_references_come_from_the_store(
    searched_roots: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _declare_store(
        monkeypatch,
        {
            "node_secret_store_effect": {
                "secret_store": {"references": {"llm.a.b": "/shared/env/B"}}
            }
        },
    )

    assert handler_secret_store._rendered_references() == {"llm.a.b": "/shared/env/B"}
    assert store.reads == ["node_secret_store_effect"]
    assert searched_roots == []


def test_secret_references_absent_from_the_store_are_empty(
    searched_roots: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _declare_store(monkeypatch, {})

    assert handler_secret_store._rendered_references() == {}
    assert searched_roots == []


_LOOPBACK = (
    "http://127.0.0.1:18742/v1/chat/completions"  # url-authority-ok: test loopback
)
_ANSWER = (
    "### ANSWER\n"
    "The sky is blue because Rayleigh scattering by air molecules scatters "
    "short blue wavelengths of sunlight far more strongly than red ones."
)


def _answer(request: ModelLlmDelegationCallRequest) -> ModelLlmDelegationCallResult:
    """Stands in for the provider call only."""
    return ModelLlmDelegationCallResult(
        request_id=request.request_id,
        success=True,
        content=_ANSWER,
        served_model_id=request.model_id,
        tokens_in=12,
        tokens_out=30,
        latency_ms=5,
        actual_cost_usd=Decimal("0"),
        savings_usd=Decimal("0"),
    )


async def test_customer_path_runs_without_overlays_clone_delegation_is_answered(
    searched_roots: list[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The delegation dispatch answers from the shipped contracts and the customer's own model declaration."""
    declaration = tmp_path / "bifrost_overrides.yaml"
    declaration.write_text(
        "backends:\n"
        "  - backend_id: local-coder\n"
        f'    endpoint_url: "{_LOOPBACK}"\n'
        '    model_name: "customer-local-model"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("BIFROST_OVERLAY_PATH", str(declaration))
    monkeypatch.setattr(resolution, "_OVERLAY_PATH", declaration)
    # This directory's conftest binds the loaders' overlay default to an absent file; bind the customer's.
    for loader in (
        resolution.resolve_delegation_backend,
        resolution.load_bifrost_backends,
    ):
        kwdefaults = loader.__kwdefaults__
        assert kwdefaults is not None
        monkeypatch.setitem(kwdefaults, "overlay_path", declaration)
    monkeypatch.setattr(
        routing, "api_key_ref_available", lambda api_key_ref, **_k: not api_key_ref
    )
    _reset_routing_caches()
    tenant = str(uuid4())
    evidence = tmp_path / "evidence.sqlite"
    mirror_tenant_in_store(evidence, tenant)
    port = LocalDelegationDispatchPort(
        effect_handler=_answer,
        evidence_db_path=evidence,
        effect_process_boundary=False,
    )

    result = await port.dispatch(
        prompt="say ok",
        task_type="document",
        correlation_id=uuid4(),
        max_tokens=256,
        source_file_path=None,
        source_session_id=None,
        wait=True,
        execution_timeout_seconds=240,
        terminal_delivery_margin_seconds=60,
        quality_contract_mode="extend_task_class",
        acceptance_criteria=(),
        tenant_id=tenant,
    )

    assert result["status"] == "completed", result.get("error_message")
    assert result["model_name"] == "customer-local-model"
    assert searched_roots == []


def test_customer_path_reads_store_not_clone_for_the_execution_budget(
    searched_roots: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    contract = resolve_execution_budget("document")
    assert contract.source.startswith("contract:")
    ceiling = contract.budget.task_class_timeout_ceiling_seconds - 1
    store = _declare_store(
        monkeypatch,
        {
            "delegation_budgets": {
                "execution_budgets": {
                    "document": {"task_class_timeout_ceiling_seconds": ceiling}
                }
            }
        },
    )

    stored = resolve_execution_budget("document")

    assert stored.budget.task_class_timeout_ceiling_seconds == ceiling
    assert stored.source == (
        "overlay:settings_store:delegation_budgets#execution_budgets.document"
    )
    assert "delegation_budgets" in store.reads
    assert searched_roots == []
