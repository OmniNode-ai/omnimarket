# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A BYOK call whose terminal names no backend is priced from its endpoint, and a miss says why (OMN-26953).

A real overlay terminal carries an ``endpoint_url`` and no ``backend_id`` (OMN-24874). ``byok_priced_actual_cost``
returned ``None`` at its first guard for such a call, so the models.dev and registry legs never ran, no price line
was logged, and a model the catalogue does not price (``vendor/placeholder-coder`` on OpenRouter) was stored at cost 0.
These tests pin the endpoint fallback on the tenant overlay tier only, the typed reason line of every ``None`` arm,
and that a house-tier call to the same endpoint stays unpriced here.
"""

from __future__ import annotations

import logging
from decimal import Decimal

import pytest

from omnimarket.handlers.routing.byok_provider_backends import (
    resolve_byok_backend_by_id,
)
from omnimarket.nodes.node_projection_delegation.handlers import byok_actual_cost
from omnimarket.nodes.node_projection_delegation.handlers.handler_projection_delegation import (
    ModelTaskDelegatedEvent,
    _canonical_result_to_task_delegated_payload,
    _measure_actual_cost,
)

pytestmark = pytest.mark.unit

LOGGER = "omnimarket.nodes.node_projection_delegation.handlers.byok_actual_cost"
ZAI = "https://api.z.ai/api/paas/v4/chat/completions"
ZAI_CODING_PLAN = "https://api.z.ai/api/coding/paas/v4/chat/completions"
# The price key is the catalogue's own first priced model of the backend, never spelled in a test (OMN-26651).
_PRICED_MODEL = (
    resolve_byok_backend_by_id("byok-glm-general").model_prices[0].model_name
)
OPENROUTER = "https://openrouter.ai/api/v1/chat/completions"
READ_AT = "2026-12-02T11:56:57+00:00"


def _lines(caplog: pytest.LogCaptureFixture, marker: str) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.name == LOGGER and r.levelno == logging.INFO and marker in r.getMessage()
    ]


def _models_dev_prices_qwen(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        byok_actual_cost,
        "models_dev_price_with_read_time",
        lambda _provider, model: (
            ((Decimal("1"), Decimal("2")), READ_AT)
            if model == "vendor/placeholder-coder"
            else None
        ),
    )


def _event(
    *, model: str, endpoint_url: str | None, tier: str, cost: float = 0.0
) -> ModelTaskDelegatedEvent:
    canonical = {
        "correlation_id": "6c3e9a4e-7f5b-4a43-9b1f-3a1d0c5b7e11",
        "tenant_id": "beta-business-proof",
        "task_type": "code-review",
        "model_used": model,
        "content": "answer",
        "quality_passed": True,
        "quality_score": 0.95,
        "latency_ms": 1800,
        "prompt_tokens": 1_000_000,
        "completion_tokens": 1_000_000,
        "cumulative_attempt_cost": cost,
        "final_attempt_cost": cost,
        "cost_tier_name": tier,
        "context_pack_hash": "sha256:omn26953",
    }
    if endpoint_url is not None:
        canonical["endpoint_url"] = endpoint_url
    return ModelTaskDelegatedEvent(
        **_canonical_result_to_task_delegated_payload(canonical)
    )


def test_a_call_with_no_backend_is_priced_from_its_endpoint_and_logs_its_source(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _models_dev_prices_qwen(monkeypatch)
    caplog.set_level(logging.INFO, logger=LOGGER)
    cost = byok_actual_cost.byok_priced_actual_cost(
        backend_id=None,
        endpoint_url=OPENROUTER,
        model_name="vendor/placeholder-coder",
        prompt_tokens=1_000_000,
        completion_tokens=1_000_000,
    )
    assert cost == pytest.approx(3.0)
    (line,) = _lines(caplog, "BYOK call priced")
    assert "backend_id=byok-openrouter" in line
    assert "price_source=models.dev" in line
    assert f"price_read_at={READ_AT}" in line


def test_a_catalogue_priced_model_is_priced_from_its_endpoint(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger=LOGGER)
    cost = byok_actual_cost.byok_priced_actual_cost(
        backend_id=None,
        endpoint_url=ZAI,
        model_name=_PRICED_MODEL,
        prompt_tokens=231,
        completion_tokens=255,
    )
    assert cost == pytest.approx(0.00016215)
    (line,) = _lines(caplog, "BYOK call priced")
    assert "price_source=byok_provider_backends" in line


@pytest.mark.parametrize(
    ("backend_id", "endpoint_url", "model", "reason"),
    [
        (None, None, _PRICED_MODEL, "no_backend_or_endpoint"),
        ("house-rung", None, _PRICED_MODEL, "backend_not_byok"),
        (
            None,
            "http://endpoint.invalid:8000",
            _PRICED_MODEL,
            "endpoint_not_byok_catalogue",
        ),
        (None, ZAI_CODING_PLAN, _PRICED_MODEL, "endpoint_not_byok_catalogue"),
        (None, ZAI, "", "model_has_no_price"),
    ],
)
def test_every_unpriced_arm_logs_one_line_naming_its_reason(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    backend_id: str | None,
    endpoint_url: str | None,
    model: str,
    reason: str,
) -> None:
    monkeypatch.setattr(
        byok_actual_cost, "models_dev_price_with_read_time", lambda _p, _m: None
    )
    caplog.set_level(logging.INFO, logger=LOGGER)
    cost = byok_actual_cost.byok_priced_actual_cost(
        backend_id=backend_id,
        endpoint_url=endpoint_url,
        model_name=model,
        prompt_tokens=10,
        completion_tokens=10,
    )
    assert cost is None
    (line,) = _lines(caplog, "BYOK call not priced")
    assert f"reason={reason}" in line
    assert _lines(caplog, "BYOK call priced:") == []


def test_a_zero_cost_overlay_terminal_naming_an_openrouter_model_is_priced_by_the_projection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _models_dev_prices_qwen(monkeypatch)
    measured = _measure_actual_cost(
        _event(
            model="vendor/placeholder-coder",
            endpoint_url=OPENROUTER,
            tier="tenant_overlay",
        )
    )
    assert measured.cost_usd == pytest.approx(3.0)
    assert measured.cost_measurement_source == "metered"


def test_control_the_same_terminal_before_the_fallback_stayed_at_zero(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Positive control: with the endpoint withheld, as the old call did, the cost is the zero the line showed."""
    _models_dev_prices_qwen(monkeypatch)
    cost = byok_actual_cost.byok_priced_actual_cost(
        backend_id=None,
        endpoint_url=None,
        model_name="vendor/placeholder-coder",
        prompt_tokens=1_000_000,
        completion_tokens=1_000_000,
    )
    assert cost is None


def test_a_house_tier_call_to_a_byok_endpoint_is_not_priced_as_byok(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _models_dev_prices_qwen(monkeypatch)
    measured = _measure_actual_cost(
        _event(
            model="vendor/placeholder-coder",
            endpoint_url=OPENROUTER,
            tier="cheap_cloud",
        )
    )
    # Priced at the house tier's own rate, never at the BYOK models.dev price of 3.0.
    assert measured.cost_usd != pytest.approx(3.0)


def test_a_terminal_that_already_carries_a_cost_keeps_it_on_the_overlay_tier(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _models_dev_prices_qwen(monkeypatch)
    measured = _measure_actual_cost(
        _event(
            model="vendor/placeholder-coder",
            endpoint_url=OPENROUTER,
            tier="tenant_overlay",
            cost=0.42,
        )
    )
    assert measured.cost_usd == pytest.approx(0.42)
