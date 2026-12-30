# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A backend row that names no output limit takes the model's own limit."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.handlers import model_catalog
from omnimarket.handlers.model_catalog import catalog_config
from omnimarket.handlers.routing.delegation_backend_resolution import (
    resolve_delegation_backend,
)
from omnimarket.nodes.node_delegation_routing_reducer.handlers import (
    handler_delegation_routing as routing,
)

pytestmark = pytest.mark.unit

_DOCUMENTED = 12345
_DECLARED = 4321


def _row(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "backend_id": "local-coder",
        "provider": "local",
        "endpoint_url": "http://inference.example:8000/v1/chat/completions",
        "model_name": "example-model",
        "tier": "local",
        "timeout_ms": 60000,
        "capabilities": ["code_generation"],
    }
    row.update(overrides)
    return row


@pytest.fixture
def documented(monkeypatch: pytest.MonkeyPatch) -> dict[tuple[str, str], int]:
    """The output limits the model catalogue documents, by provider and model."""
    limits = {("local", "example-model"): _DOCUMENTED}
    real = model_catalog.catalog_entry

    def entry(provider: str, model_id: str, **kwargs: Any) -> Any:
        return real(provider, model_id, **kwargs).model_copy(
            update={"max_output_tokens": limits.get((provider, model_id))}
        )

    monkeypatch.setattr(model_catalog, "catalog_entry", entry)
    return limits


@pytest.mark.parametrize("row", [_row(), _row(max_tokens=None)])
def test_resolver_takes_the_models_documented_limit(
    documented: dict[tuple[str, str], int], row: dict[str, Any]
) -> None:
    resolved = resolve_delegation_backend("code_generation", backends=[row])
    assert resolved.max_tokens == _DOCUMENTED


def test_resolver_takes_the_declared_fallback_for_an_undocumented_model(
    documented: dict[tuple[str, str], int],
) -> None:
    documented.clear()
    resolved = resolve_delegation_backend("code_generation", backends=[_row()])
    assert resolved.max_tokens == catalog_config()["output_budget"]["fallback_tokens"]


def test_resolver_keeps_a_limit_the_row_declares(
    documented: dict[tuple[str, str], int],
) -> None:
    resolved = resolve_delegation_backend(
        "code_generation", backends=[_row(max_tokens=_DECLARED)]
    )
    assert resolved.max_tokens == _DECLARED


@pytest.mark.parametrize("declared", [0, -1, True, "4096", 1.5])
def test_resolver_still_refuses_a_limit_that_is_not_a_positive_integer(
    documented: dict[tuple[str, str], int], declared: object
) -> None:
    with pytest.raises(RuntimeError, match="max_tokens"):
        resolve_delegation_backend(
            "code_generation", backends=[_row(max_tokens=declared)]
        )


@pytest.mark.parametrize(
    ("declared", "expected", "key_env"),
    [
        ({}, _DOCUMENTED, None),
        (
            {"max_tokens": 4321, "api_key_env": " EXAMPLE_KEY "},
            _DECLARED,
            "EXAMPLE_KEY",
        ),
        ({"api_key_env": "  "}, _DOCUMENTED, None),
    ],
)
def test_routing_reducer_reads_the_same_limit(
    documented: dict[tuple[str, str], int],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    declared: dict[str, object],
    expected: int,
    key_env: str | None,
) -> None:
    contract = tmp_path / "bifrost_delegation.yaml"
    row = _row(**declared)
    rule = {
        "rule_id": "d4e5f6a7-0001-4000-8000-000000000001",
        "priority": 10,
        "task_class": "code_generation",
        "task_class_contract_version": "1.0.0",
        "backend_policy_version": "2.0.0",
        "match_operation_types": ["chat_completion"],
        "match_capabilities": ["code_generation"],
        "latency_sla_ms": 30000,
        "backend_ids": ["local-coder"],
        "fallback_policy": {
            "action": "escalate_to_next_tier",
            "max_retries": 1,
            "on_exhaust": "return_error",
        },
        "shadow_policy_id": "e5f6a7b8-0001-4000-8000-000000000001",
    }
    contract.write_text(
        yaml.safe_dump(
            {
                "schema_version": "1.0.0",
                "config_version": "1.0.0",
                "backends": [row],
                "routing_rules": [rule],
                "default_backends": ["local-coder"],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("BIFROST_CONTRACT_PATH", str(contract))
    monkeypatch.delenv("BIFROST_OVERLAY_PATH", raising=False)
    routing._load_bifrost_endpoints.cache_clear()
    try:
        loaded = routing._load_bifrost_endpoints()["local-coder"]
        assert (loaded.max_tokens, loaded.api_key_env) == (expected, key_env)
    finally:
        routing._load_bifrost_endpoints.cache_clear()
