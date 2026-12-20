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
    """A machine directory: the (tenant, machine) pairs held, each with the models its session event listed."""

    def __init__(self, held: dict[tuple[str, str], frozenset[str]]) -> None:
        self._held = held

    async def runtimes_for(self, tenant_id: str) -> frozenset[str]:
        return frozenset(r for (t, r) in self._held if t == tenant_id)

    async def models_for(self, tenant_id: str, runtime_id: str) -> frozenset[str]:
        return self._held.get((tenant_id, runtime_id), frozenset())


@pytest.mark.unit
async def test_user_runtime_models_scope_machine_of_another_tenant_returns_none() -> (
    None
):
    models = TenantRuntimeModels(
        _FakeDirectory(
            {
                ("tenant-b", "runtime-b"): frozenset(),
                ("tenant-a", "runtime-a"): frozenset({"model-x"}),
            }
        )
    )

    result = await models.runtime_for("tenant-b", "model-x")

    assert result is None


@pytest.mark.unit
async def test_user_runtime_models_scope_session_ended_holds_false_returns_none() -> (
    None
):
    models = TenantRuntimeModels(_FakeDirectory({}))

    result = await models.runtime_for("tenant-a", "model-x")

    assert result is None


@pytest.mark.unit
async def test_user_runtime_models_scope_model_not_served_by_machine_returns_none() -> (
    None
):
    models = TenantRuntimeModels(
        _FakeDirectory({("tenant-a", "runtime-a"): frozenset({"model-y"})})
    )

    result = await models.runtime_for("tenant-a", "model-x")

    assert result is None


@pytest.mark.unit
async def test_user_runtime_models_scope_absent_tenant_returns_none() -> None:
    models = TenantRuntimeModels(
        _FakeDirectory({("tenant-a", "runtime-a"): frozenset({"model-x"})})
    )

    result = await models.runtime_for("tenant-unknown", "model-x")

    assert result is None


@pytest.mark.unit
async def test_user_runtime_models_scope_none_tenant_id_returns_none() -> None:
    models = TenantRuntimeModels(
        _FakeDirectory({("tenant-a", "runtime-a"): frozenset({"model-x"})})
    )

    result = await models.runtime_for(None, "model-x")

    assert result is None


@pytest.mark.unit
async def test_user_runtime_models_scope_served_and_held_returns_runtime_id() -> None:
    models = TenantRuntimeModels(
        _FakeDirectory({("tenant-a", "runtime-a"): frozenset({"model-x"})})
    )

    result = await models.runtime_for("tenant-a", "model-x")

    assert result == "runtime-a"
