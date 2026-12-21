# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27474 AC36: a run on the customer's own key is measured by what the provider charged.

The writers derive each run's saving from exactly RUN_SAVINGS_INPUT_COLUMNS of the
stored row. On cloud dev 2026-12-21 run 5e953a84 (example-vendor/example-model through
the customer's OpenRouter key) stored cost_usd 0.00005373 with source ``metered`` on
the tenant overlay tier, yet read savings_measurement ``unknown_spend``: the source
was not among the columns the derivation read.

Failure modes, each with a test:
  R1  an own-key run with a provider charge reads unknown spend
  R2  the fix measures an own-key run whose source is not ``metered`` (a zero
      re-measurement must stay unknown spend)
  R3  the fix measures a platform-tier run with no price (unchanged rule)
  R4  an own-key run with a zero cost and no cost source reads as a measured $0
      because the provider catalogue prices its model (review of #8398)
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from omnimarket.nodes.node_projection_delegation.handlers.handler_run_savings import (
    RUN_SAVINGS_INPUT_COLUMNS,
    modelled_run_savings_columns,
)

_RUN = {
    "correlation_id": "5e953a84-fc9c-4672-b289-753646ee952e",
    "tenant_id": "b5143306-28e4-4e8d-a8c2-f4a25b9cd23b",
    "created_at": "2026-12-21T11:31:44.911870+00:00",
    "task_type": "summarization",
    "delegated_to": "example-vendor/example-model",
    "model_name": "example-vendor/example-model",
    "routed_model": "example-vendor/example-model",
    "tokens_input": 214,
    "tokens_output": 92,
    "cost_usd": "0.00005373",
    "terminal_failure_cause": None,
    "cost_tier_name": "tenant_overlay",
    "cost_tier_type": "metered",
    "cost_measurement_source": "metered",
    "backend_id": "byok-openrouter",
    "host": "openrouter.ai",
}


def _as_written(row: dict[str, object]) -> dict[str, object]:
    """What the writers hand the derivation: the stored row cut to its input columns."""
    return {"correlation_id": row["correlation_id"]} | {
        c: row[c] for c in RUN_SAVINGS_INPUT_COLUMNS if c in row
    }


def test_r1_an_own_key_run_with_a_provider_charge_is_measured() -> None:
    derived = modelled_run_savings_columns(_as_written(_RUN))
    assert derived["savings_measurement"] == "measured"
    assert derived["modelled_savings_usd"] is not None


def test_r2_an_own_key_run_without_a_metered_source_stays_unknown_spend() -> None:
    row = _RUN | {"cost_measurement_source": "no_cost_model", "backend_id": None}
    assert modelled_run_savings_columns(_as_written(row))["savings_measurement"] == (
        "unknown_spend"
    )


def test_r3_a_platform_tier_run_with_no_price_stays_unknown_spend() -> None:
    row = _RUN | {
        "cost_tier_name": "cheap_cloud",
        "cost_tier_type": "metered",
        "cost_measurement_source": "metered",
        "backend_id": None,
        "model_name": "example-vendor/unpriced-model",
        "delegated_to": "example-vendor/unpriced-model",
        "routed_model": "example-vendor/unpriced-model",
    }
    assert modelled_run_savings_columns(_as_written(row))["savings_measurement"] == (
        "unknown_spend"
    )


def test_r4_an_unpriced_zero_on_an_own_key_stays_unknown_spend(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnimarket.handlers.routing import byok_provider_backends

    def _catalogue_prices_it(*_args: object, **_kwargs: object) -> object:
        return ((Decimal("0.0001"), Decimal("0.0002")), "catalogue", None)

    monkeypatch.setattr(
        byok_provider_backends, "byok_model_price_with_source", _catalogue_prices_it
    )
    row = _RUN | {"cost_usd": "0", "cost_measurement_source": "no_cost_model"}
    assert modelled_run_savings_columns(_as_written(row))["savings_measurement"] == (
        "unknown_spend"
    )
