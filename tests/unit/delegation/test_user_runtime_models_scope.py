# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""TenantRuntimeModels resolves which runtime serves a model for a tenant,
gated by the directory's holds check."""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_gateway_batch_pull_effect.runtime_models import (
    TenantRuntimeModels,
)


class _FakeDirectory:
    """Minimal directory that holds a set of (tenant, runtime) pairs."""

    def __init__(self, pairs: set[tuple[str, str]]) -> None:
        self._pairs = pairs

    async def holds(self, tenant_id: str, runtime_id: str) -> bool:
        return (tenant_id, runtime_id) in self._pairs


@pytest.mark.unit
async def test_user_runtime_models_scope_machine_of_another_tenant_returns_none() -> (
    None
):
    directory = _FakeDirectory({("tenant-b", "runtime-b")})
    served: dict[str, dict[str, frozenset[str]]] = {
        "tenant-a": {"runtime-a": frozenset({"model-x"})},
    }
    models = TenantRuntimeModels(directory, served)

    result = await models.runtime_for("tenant-b", "model-x")

    assert result is None


@pytest.mark.unit
async def test_user_runtime_models_scope_session_ended_holds_false_returns_none() -> (
    None
):
    directory = _FakeDirectory(set())  # runtime-a is NOT held
    served: dict[str, dict[str, frozenset[str]]] = {
        "tenant-a": {"runtime-a": frozenset({"model-x"})},
    }
    models = TenantRuntimeModels(directory, served)

    result = await models.runtime_for("tenant-a", "model-x")

    assert result is None


@pytest.mark.unit
async def test_user_runtime_models_scope_model_not_served_by_machine_returns_none() -> (
    None
):
    directory = _FakeDirectory({("tenant-a", "runtime-a")})
    served: dict[str, dict[str, frozenset[str]]] = {
        "tenant-a": {"runtime-a": frozenset({"model-y"})},
    }
    models = TenantRuntimeModels(directory, served)

    result = await models.runtime_for("tenant-a", "model-x")

    assert result is None


@pytest.mark.unit
async def test_user_runtime_models_scope_absent_tenant_returns_none() -> None:
    directory = _FakeDirectory({("tenant-a", "runtime-a")})
    served: dict[str, dict[str, frozenset[str]]] = {
        "tenant-a": {"runtime-a": frozenset({"model-x"})},
    }
    models = TenantRuntimeModels(directory, served)

    result = await models.runtime_for("tenant-unknown", "model-x")

    assert result is None


@pytest.mark.unit
async def test_user_runtime_models_scope_none_tenant_id_returns_none() -> None:
    directory = _FakeDirectory({("tenant-a", "runtime-a")})
    served: dict[str, dict[str, frozenset[str]]] = {
        "tenant-a": {"runtime-a": frozenset({"model-x"})},
    }
    models = TenantRuntimeModels(directory, served)

    result = await models.runtime_for(None, "model-x")

    assert result is None


@pytest.mark.unit
async def test_user_runtime_models_scope_served_and_held_returns_runtime_id() -> None:
    directory = _FakeDirectory({("tenant-a", "runtime-a")})
    served: dict[str, dict[str, frozenset[str]]] = {
        "tenant-a": {"runtime-a": frozenset({"model-x"})},
    }
    models = TenantRuntimeModels(directory, served)

    result = await models.runtime_for("tenant-a", "model-x")

    assert result == "runtime-a"
