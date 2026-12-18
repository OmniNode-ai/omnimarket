# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Unit tests for UserRuntimeModels.runtime_for scope filtering."""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_gateway_batch_pull_effect.user_runtime_models import (
    UserRuntimeModels,
)


class _FakeDirectory:
    """Tracks which (tenant_id, runtime_id) pairs are currently held."""

    def __init__(self, held_pairs: set[tuple[str, str]]) -> None:
        self._held = held_pairs

    async def holds(self, tenant_id: str, runtime_id: str) -> bool:
        return (tenant_id, runtime_id) in self._held


def _make_models() -> dict[str, dict[str, frozenset[str]]]:
    """tenant-a has runtime-1 serving model-x and runtime-2 serving model-y.
    tenant-b has runtime-3 serving model-x.
    """
    return {
        "tenant-a": {
            "runtime-1": frozenset({"model-x", "model-z"}),
            "runtime-2": frozenset({"model-y"}),
        },
        "tenant-b": {
            "runtime-3": frozenset({"model-x"}),
        },
    }


@pytest.mark.unit
async def test_user_runtime_models_scope_positive_control_returns_runtime_id() -> None:
    directory = _FakeDirectory({("tenant-a", "runtime-1")})
    models = _make_models()
    urm = UserRuntimeModels(directory=directory, models=models)

    result = await urm.runtime_for("tenant-a", "model-x")

    assert result == "runtime-1"


@pytest.mark.unit
async def test_user_runtime_models_scope_machine_of_another_tenant_returns_none() -> (
    None
):
    directory = _FakeDirectory({("tenant-b", "runtime-3")})
    models = _make_models()
    urm = UserRuntimeModels(directory=directory, models=models)

    # tenant-a does not own runtime-3; even though runtime-3 serves model-x,
    # the directory only holds it for tenant-b.
    result = await urm.runtime_for("tenant-a", "model-x")

    assert result is None


@pytest.mark.unit
async def test_user_runtime_models_scope_session_ended_or_never_attached_returns_none() -> (
    None
):
    # runtime-1 serves model-x for tenant-a but directory.holds returns False
    directory = _FakeDirectory(set())  # nothing held
    models = _make_models()
    urm = UserRuntimeModels(directory=directory, models=models)

    result = await urm.runtime_for("tenant-a", "model-x")

    assert result is None


@pytest.mark.unit
async def test_user_runtime_models_scope_model_not_served_by_machine_returns_none() -> (
    None
):
    directory = _FakeDirectory({("tenant-a", "runtime-1")})
    models = _make_models()
    urm = UserRuntimeModels(directory=directory, models=models)

    # runtime-1 serves model-x and model-z, but not model-y
    result = await urm.runtime_for("tenant-a", "model-y")

    assert result is None


@pytest.mark.unit
async def test_user_runtime_models_scope_tenant_id_none_returns_none() -> None:
    directory = _FakeDirectory({("tenant-a", "runtime-1")})
    models = _make_models()
    urm = UserRuntimeModels(directory=directory, models=models)

    result = await urm.runtime_for(None, "model-x")

    assert result is None
