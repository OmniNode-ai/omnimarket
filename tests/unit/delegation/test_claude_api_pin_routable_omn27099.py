# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27099: a declared Claude API backend is routable by its pin, and only by its pin.

The routing reducer walks the tiers file, which names no Claude API backend, so a
``--backend-id`` pin on a declared one was refused ``backend_not_in_routing_tiers``.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import yaml
from omnibase_infra.errors import ProtocolConfigurationError

from omnimarket.handlers.routing.claude_api_pin import CLAUDE_API_PIN_TIER_NAME
from omnimarket.models.delegation.wire import ModelDelegationRequest
from omnimarket.nodes.node_delegation_routing_reducer.handlers import (
    handler_delegation_routing as routing,
)

pytestmark = pytest.mark.unit

_PIN = "claude-api-fable"
_MODEL = "claude-fable-5-2"
_URL = "https://api.anthropic.com/v1/messages"
_CUSTOMER = "tenant-acme"


def _document() -> dict[str, Any]:
    return {
        "schema_version": "delegation_routing_overlay.v1",
        "claude_api": {
            "backends": [
                {
                    "backend_id": _PIN,
                    "model_name": _MODEL,
                    "endpoint_url": _URL,
                    "tier": "frontier_api",
                    "timeout_ms": 600000,
                    "max_tokens": 64000,
                    "capabilities": ["code_generation", "reasoning"],
                    "keys": [{"key_ref": "llm.anthropic.api_key_1"}],
                }
            ]
        },
    }


@pytest.fixture(autouse=True)
def _bound_overlay(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "routing_overlay.yaml"
    path.write_text(yaml.safe_dump(_document()), encoding="utf-8")
    monkeypatch.setenv("DELEGATION_ROUTING_OVERLAY_PATH", str(path))
    monkeypatch.delenv("ONEX_DELEGATION_ALLOW_PAID", raising=False)


def _request(**over: Any) -> ModelDelegationRequest:
    values: dict[str, Any] = {
        "prompt": "Why does the retry loop never end?",
        "task_type": "reasoning",
        "correlation_id": uuid4(),
        "emitted_at": datetime.now(UTC),
    }
    values.update(over)
    return ModelDelegationRequest(**values)


@pytest.mark.parametrize("task_type", ["reasoning", "code_generation", "document"])
def test_a_pinned_declared_claude_api_backend_routes(task_type: str) -> None:
    decision = routing.delta(_request(backend_id=_PIN, task_type=task_type))
    assert decision.selected_backend_ref == _PIN
    assert decision.selected_model == _MODEL
    assert decision.endpoint_url == _URL
    assert decision.provider == "anthropic"


def test_the_pin_holds_on_a_same_tier_re_route() -> None:
    first = routing.delta(_request(backend_id=_PIN))
    again = routing.delta(_request(backend_id=_PIN), min_tier_name=first.tier_name)
    assert again.selected_backend_ref == _PIN


def test_a_failed_pin_is_refused_not_replaced() -> None:
    with pytest.raises(ProtocolConfigurationError, match="backend_pin_refused"):
        routing.delta(
            _request(backend_id=_PIN), excluded_backend_refs=frozenset({_PIN})
        )


def test_an_unpinned_request_never_selects_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Every ladder key resolves, so each class really walks and picks a rung.
    monkeypatch.setattr(routing, "_backend_secret_available", lambda _backend: True)
    for task_type in ("reasoning", "code_generation", "document"):
        decision = routing.delta(_request(task_type=task_type))
        assert decision.selected_backend_ref != _PIN
        assert decision.tier_name != CLAUDE_API_PIN_TIER_NAME
    for tier in routing._get_config().tiers:
        assert all(model.backend_ref != _PIN for model in tier.models)


def test_a_customer_tenant_pin_is_refused_on_their_own_machine() -> None:
    with pytest.raises(
        ProtocolConfigurationError, match="backend_not_in_routing_tiers"
    ):
        routing.delta(
            _request(backend_id=_PIN, tenant_id=_CUSTOMER),
            surface=routing.EnumDelegationSurface.CUSTOMER_LOCAL,
        )


def test_a_customer_tenant_pin_is_refused_in_the_cloud() -> None:
    with pytest.raises(Exception, match=_CUSTOMER):
        routing.delta(_request(backend_id=_PIN, tenant_id=_CUSTOMER))


def test_the_no_paid_opt_out_refuses_the_pin(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ONEX_DELEGATION_ALLOW_PAID", "false")
    with pytest.raises(ProtocolConfigurationError, match="tier_paid_gate_closed"):
        routing.delta(_request(backend_id=_PIN))


def test_an_undeclared_section_still_refuses_the_pin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DELEGATION_ROUTING_OVERLAY_PATH", raising=False)
    with pytest.raises(ProtocolConfigurationError, match="backend_pin_refused"):
        routing.delta(_request(backend_id=_PIN))
