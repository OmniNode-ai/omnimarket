# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A customer-key terminal read off cloud dev folds as a measured run with spend (OMN-27585).

Measured on cloud dev 2026-12-14: every tenant's all-time metering row read runs_measured 0 and
spend NULL. The completed terminals on ``onex.evt.omnibase-infra.delegation-completed.v1`` carry
their tokens (prompt_tokens and completion_tokens, from the provider's usage) and a cost of 0.0:
the orchestrator does not price a call made on the customer's own key. The shapes below are those
terminals with the answer text left out: route ``byok-openrouter``, tier ``tenant_overlay``,
an ``endpoint_url`` and no ``backend_id`` (OMN-24874).

The delegation projection prices such a run from the catalogue (OMN-26953), but the metering fold
read the stored row's spend through ``priced_spend``, which named the price source only from the
row's ``backend_id`` or ``delegated_to``. A canonical overlay terminal stores neither as a backend
(``delegated_to`` is the model), so a priced run still folded as unknown spend. These tests walk
one terminal through the projection's cost step and the fold, and read the spend at the end.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import pytest
from omnibase_core.enums.enum_credential_source import EnumCredentialSource
from omnibase_core.models.delegation.wire.model_delegation_result import (
    ModelDelegationResult,
)

from omnimarket.nodes.node_metering_summary_compute.handlers.handler_metering_summary import (
    HandlerMeteringSummary,
)
from omnimarket.nodes.node_metering_summary_compute.models.model_metering_record_row import (
    METERING_USAGE_COLUMN,
    metering_record_from_row,
)
from omnimarket.nodes.node_metering_summary_compute.models.model_metering_summary import (
    ModelMeteringSummary,
    ModelMeteringSummaryRequest,
    ModelMeteringWindow,
)
from omnimarket.nodes.node_projection_delegation.handlers import byok_actual_cost
from omnimarket.nodes.node_projection_delegation.handlers.handler_projection_delegation import (
    ModelTaskDelegatedEvent,
    _canonical_result_to_task_delegated_payload,
    _measure_actual_cost,
)

pytestmark = pytest.mark.unit

OPENROUTER = "https://openrouter.ai/api/v1/chat/completions"
CREATED = datetime(2026, 12, 14, 18, 0, tzinfo=UTC)


#: models.dev's USD per 1M (input, output) for the two models, as the shipped price list read on
#: 2026-12-05 carries them; the test suite never reads the live list.
_MODELS_DEV_PRICES = {
    "openai/gpt-4o-mini": (Decimal("0.15"), Decimal("0.6")),
    "google/gemini-2.5-flash-lite": (Decimal("0.1"), Decimal("0.4")),
}


@pytest.fixture(autouse=True)
def _models_dev_prices(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        byok_actual_cost,
        "models_dev_price_with_read_time",
        lambda _provider, model: (
            (_MODELS_DEV_PRICES[model], "2026-12-05T23:45:02+00:00")
            if model in _MODELS_DEV_PRICES
            else None
        ),
    )


def _terminal(*, model: str, prompt: int, completion: int) -> dict[str, object]:
    """One completed customer-key terminal, as the orchestrator's own result model dumps it."""
    result = ModelDelegationResult(
        correlation_id=UUID("0a9d5760-ef30-4f7c-b823-edd6d37b3b23"),
        task_type="summarization",
        model_used=model,
        endpoint_url=OPENROUTER,
        route="byok-openrouter",
        provider="openrouter",
        credential_source=EnumCredentialSource.CUSTOMER_KEY,
        content="answer",
        quality_passed=True,
        quality_score=1.0,
        latency_ms=3234,
        prompt_tokens=prompt,
        completion_tokens=completion,
        total_tokens=prompt + completion,
        fallback_to_claude=False,
        cumulative_attempt_cost=0.0,
        final_attempt_cost=0.0,
        cost_tier_name="tenant_overlay",
        tenant_id="4d3f1b14-e68a-4f29-9d6a-1480a59e5515",
        escalation_history=(
            {
                "tier_name": "tenant_overlay",
                "model_used": model,
                "prompt_tokens": prompt,
                "completion_tokens": completion,
                "cost_usd": 0.0,
                "backend_ref": "byok-openrouter",
                "acceptance_decision": "accept",
            },
        ),
    )
    return result.model_dump(mode="json")


def _stored_row(terminal: dict[str, object]) -> dict[str, object]:
    """The delegation_events columns the metering read takes, as the projection stores them."""
    event = ModelTaskDelegatedEvent(
        **_canonical_result_to_task_delegated_payload(terminal)
    )
    measurement = _measure_actual_cost(event)
    return {
        "correlation_id": event.correlation_id,
        "created_at": CREATED,
        "delegated_to": event.delegated_to,
        "model_name": event.model_name,
        "task_type": event.task_type,
        "tokens_input": event.tokens_input,
        "tokens_output": event.tokens_output,
        "cost_usd": measurement.cost_usd,
        "cost_savings_usd": measurement.cost_savings_usd,
        "backend_id": event.backend_id,
        "answering_backend": event.answering_backend,
        "cost_tier_name": measurement.cost_tier_name,
        "cost_measurement_source": measurement.cost_measurement_source,
        METERING_USAGE_COLUMN: "measured",
    }


def _fold(rows: list[dict[str, object]]) -> ModelMeteringSummary:
    records = tuple(
        r for r in (metering_record_from_row(row) for row in rows) if r is not None
    )
    return HandlerMeteringSummary().handle(
        ModelMeteringSummaryRequest(
            window=ModelMeteringWindow(
                label="all", start=None, end=datetime(2026, 12, 15, tzinfo=UTC)
            ),
            records=records,
            baseline=None,
        )
    )


@pytest.mark.parametrize(
    ("model", "prompt", "completion"),
    [
        ("openai/gpt-4o-mini", 219, 5),
        ("google/gemini-2.5-flash-lite", 358, 607),
    ],
)
def test_a_priced_customer_key_run_folds_as_measured_with_its_spend(
    model: str, prompt: int, completion: int
) -> None:
    row = _stored_row(_terminal(model=model, prompt=prompt, completion=completion))

    # The tokens survive to the stored row, and the projection priced the run.
    assert (row["tokens_input"], row["tokens_output"]) == (prompt, completion)
    assert Decimal(str(row["cost_usd"])) > 0

    summary = _fold([row])

    assert summary.runs_total == 1
    assert summary.runs_unknown_tokens == 0
    assert summary.runs_unknown_spend == 0
    assert summary.runs_measured == 1
    assert summary.spend_usd is not None
    assert summary.spend_usd == Decimal(str(row["cost_usd"]))
    assert (summary.tokens_in, summary.tokens_out) == (prompt, completion)


def test_unpriced_customer_key_model_folds_as_unknown_spend() -> None:
    row = _stored_row(
        _terminal(model="acme/model-nobody-prices-omn27585", prompt=219, completion=5)
    )

    summary = _fold([row])

    assert summary.runs_unknown_spend == 1
    assert summary.runs_measured == 0
    assert summary.spend_usd is None


def test_unpriced_zero_cost_with_no_price_source_folds_as_unknown_spend() -> None:
    row = _stored_row(_terminal(model="openai/gpt-4o-mini", prompt=219, completion=5))
    row["cost_usd"] = 0.0
    row["cost_measurement_source"] = "no_cost_model"

    summary = _fold([row])

    assert summary.runs_unknown_spend == 1
    assert summary.runs_measured == 0
