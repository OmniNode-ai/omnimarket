# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A short summarization request routes to the fast local rung (OMN-21344).

Default routing for a one-sentence summary chose ``local-heavy-reasoning`` (289 s
wall, 236.7 s of model time) while the same task pinned to ``local-coder``
answered in 43 s. The packaged ladder served ``summarization`` and its prose
siblings on the heavy reasoning rung only, so the fast rung was never offered.
These tests route over the packaged ladder and task class contracts with a
fixture overlay that binds the two local rungs, and pin:

* a short summarization-family request is routed to ``local-coder``;
* a reasoning class is still routed to the heavy rung (the control).
"""

from __future__ import annotations

from collections.abc import Generator
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest

from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.nodes.node_delegation_routing_reducer.handlers import (
    handler_delegation_routing as routing,
)

pytestmark = pytest.mark.unit

_FIXTURE = (
    Path(__file__).resolve().parents[2]
    / "fixtures"
    / "delegation"
    / "omn21344"
    / "bifrost_overrides.local_rungs.yaml"
)
_FAST = "local-coder"
_HEAVY = "local-heavy-reasoning"
_SHORT_CLASSES = ("summarization", "tail_summary")
_HEAVY_CLASSES = ("research", "reasoning", "planning")


def _reset() -> None:
    routing._config = None
    routing._config_binding = None
    routing._config_spread_peers = None
    routing._config_spread_weights = None
    routing._get_task_class_contract.cache_clear()
    routing._load_bifrost_endpoints.cache_clear()


@pytest.fixture
def _overlay(monkeypatch: pytest.MonkeyPatch) -> Generator[None, None, None]:
    monkeypatch.delenv("BIFROST_CONTRACT_PATH", raising=False)
    monkeypatch.delenv("DELEGATION_ROUTING_TIERS_PATH", raising=False)
    monkeypatch.delenv("TASK_CLASS_CONTRACT_PATH", raising=False)
    monkeypatch.setenv("BIFROST_OVERLAY_PATH", str(_FIXTURE))
    monkeypatch.setattr(routing, "_backend_secret_available", lambda _backend: True)
    _reset()
    yield
    _reset()


def _request(task_type: str) -> ModelDelegationRequest:
    return ModelDelegationRequest(
        prompt="Summarize in one sentence: the build passed all 412 tests.",
        task_type=task_type,
        correlation_id=uuid4(),
        emitted_at=datetime.now(UTC),
    )


@pytest.mark.usefixtures("_overlay")
@pytest.mark.parametrize("task_type", _SHORT_CLASSES)
def test_short_summarization_routes_to_the_fast_rung(task_type: str) -> None:
    decision = routing.delta(_request(task_type))
    assert decision.tier_name == "local"
    assert decision.selected_backend_ref == _FAST


@pytest.mark.usefixtures("_overlay")
@pytest.mark.parametrize("task_type", _HEAVY_CLASSES)
def test_reasoning_classes_stay_on_the_heavy_rung(task_type: str) -> None:
    decision = routing.delta(_request(task_type))
    assert decision.selected_backend_ref == _HEAVY
