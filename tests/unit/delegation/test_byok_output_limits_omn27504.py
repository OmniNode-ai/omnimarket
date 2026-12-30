# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-27504: output budgets and timeouts come from declared settings.

Exemplar: tests/unit/routing/test_reflection_provider.py, which builds a
registered BYOK route from a kept model limit and reads its budget.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.enums.enum_delegation_stop_reason import EnumDelegationStopReason
from omnimarket.enums.enum_provider_finish_reason import EnumProviderFinishReason
from omnimarket.handlers import model_catalog as catalog
from omnimarket.handlers.routing import local_byok_route as routing
from omnimarket.handlers.routing.byok_provider_backends import (
    resolve_byok_provider_backend,
)
from omnimarket.handlers.routing.delegation_backend_resolution import (
    resolve_effective_max_tokens,
)
from omnimarket.handlers.routing.delegation_limits import (
    delegate_skill_time_budget_ms,
    output_timeout_ms,
)
from omnimarket.models.delegation.wire.model_delegate_skill_response import (
    ModelDelegateSkillAttemptRecord,
)

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[3] / "src/omnimarket"
_PRODUCTION_PRICING_INDEX = catalog.pricing_models_dev_index
_FABLE = "claude-fable-5-1"
_FABLE_DOCUMENTED_OUTPUT = 128000


def _fable_route(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    document = {
        "anthropic": {
            "models": {_FABLE: {"limit": {"output": _FABLE_DOCUMENTED_OUTPUT}}}
        }
    }
    monkeypatch.setattr(catalog, "_onex_home", lambda: tmp_path)
    monkeypatch.setattr(catalog, "pricing_models_dev_index", _PRODUCTION_PRICING_INDEX)
    catalog.load_models_dev(tmp_path, fetch=lambda *_: json.dumps(document).encode())
    monkeypatch.setattr(
        routing, "resolve_local_byok_credential_ref", lambda *_a, **_k: "fixture-ref"
    )
    monkeypatch.setattr(
        routing, "resolve_local_byok_credential_model", lambda *_a, **_k: _FABLE
    )
    monkeypatch.setattr(routing, "local_byok_key_test_failed", lambda *_a, **_k: False)
    row = resolve_byok_provider_backend("anthropic")
    assert row is not None
    route = routing._registered_byok_route(
        row,
        replaced=None,
        tier="cheap_cloud",
        db_path=tmp_path / "s.sqlite",
        pinned=True,
    )
    assert route is not None
    return route


def test_byok_output_budget_not_capped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Fable request for 30000 tokens is not capped at 8192 and carries 30000."""
    route = _fable_route(tmp_path, monkeypatch)
    assert route.max_tokens == _FABLE_DOCUMENTED_OUTPUT
    assert (
        resolve_effective_max_tokens(
            requested=30000, backend_max_tokens=route.max_tokens
        )
        == 30000
    )
    from omnimarket.nodes.node_delegation_orchestrator.handlers.handler_delegation_workflow import (
        _provider_max_tokens,
    )

    assert _provider_max_tokens(30000, route.max_tokens) == 30000
    from omnimarket.models.delegation.wire import model_token_limits

    assert not hasattr(model_token_limits, "DELEGATION_MAX_TOKENS_HARD_LIMIT")


def test_byok_limits_declared() -> None:
    """No packaged BYOK row carries a literal output or timeout cap."""
    rows = yaml.safe_load(
        (_ROOT / "configs/byok_provider_backends.v1.yaml").read_text()
    )["providers"]
    assert rows
    assert [r["backend_id"] for r in rows if r.get("max_tokens") is not None] == []
    assert [r["backend_id"] for r in rows if r.get("timeout_ms") is not None] == []
    for module in (
        "nodes/node_delegation_routing_reducer/handlers/tenant_overlay_decision.py",
        "models/delegation/wire/model_token_limits.py",
    ):
        source = (_ROOT / module).read_text()
        assert "HARD_LIMIT" not in source
        assert "30000" not in source
    # A backend row may still override for one backend, in the settings store.
    row = resolve_byok_provider_backend("anthropic")
    assert row is not None
    capped = row.model_copy(update={"max_tokens": 4096})
    limit, _ = routing.model_output_budget(capped, _FABLE)
    assert limit == 4096


def test_byok_timeout_scales_with_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no timeout declared the timeout follows the requested output budget."""
    assert output_timeout_ms(30000) > output_timeout_ms(8192) > output_timeout_ms(1000)
    assert output_timeout_ms(30000) > 600000  # no fixed backend ceiling
    route = _fable_route(tmp_path, monkeypatch)
    assert route.timeout_ms == output_timeout_ms(route.max_tokens)


def test_delegate_skill_budget_declared() -> None:
    """The skill's time budget is a setting the contract mirrors, not skill text."""
    contract = yaml.safe_load(
        (_ROOT / "nodes/node_delegate_skill_orchestrator/contract.yaml").read_text()
    )
    declared = contract["runtime_dispatch"]["default_timeout_ms"]
    assert declared == delegate_skill_time_budget_ms()


@pytest.mark.parametrize(
    ("finish", "failure", "expected"),
    [
        (EnumProviderFinishReason.LENGTH, None, EnumDelegationStopReason.MAX_TOKENS),
        (EnumProviderFinishReason.STOP, None, EnumDelegationStopReason.END_TURN),
        (None, "timeout", EnumDelegationStopReason.TIMEOUT),
        (EnumProviderFinishReason.CONTENT_FILTER, None, EnumDelegationStopReason.OTHER),
    ],
)
def test_receipt_records_stop_reason(
    finish: EnumProviderFinishReason | None,
    failure: str | None,
    expected: EnumDelegationStopReason,
) -> None:
    attempt = ModelDelegateSkillAttemptRecord(
        tier="cheap_cloud",
        backend_id="byok-anthropic",
        model_id=_FABLE,
        quality_gate_passed=False,
        finish_reason=finish,
        failure_class=failure,
    )
    assert attempt.stop_reason is expected
    # not a wire key until a pinned consumer accepts it (consumer-first)
    assert "stop_reason" not in json.loads(attempt.model_dump_json())


def test_byok_two_models_different_limits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two models behind one backend each supply their own documented limit."""
    document = {
        "anthropic": {
            "models": {
                "model-a": {"limit": {"output": 128000}},
                "model-b": {"limit": {"output": 16000}},
            }
        }
    }
    monkeypatch.setattr(catalog, "_onex_home", lambda: tmp_path)
    monkeypatch.setattr(catalog, "pricing_models_dev_index", _PRODUCTION_PRICING_INDEX)
    catalog.load_models_dev(tmp_path, fetch=lambda *_: json.dumps(document).encode())
    row = resolve_byok_provider_backend("anthropic")
    assert row is not None
    limit_a, _ = routing.model_output_budget(row, "model-a")
    limit_b, _ = routing.model_output_budget(row, "model-b")
    assert (limit_a, limit_b) == (128000, 16000)
    assert limit_a != limit_b
