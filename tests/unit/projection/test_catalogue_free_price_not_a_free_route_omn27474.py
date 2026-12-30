# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27474 spec r5 AC15: a catalogue "free" price does not make a run on a route that is not free a measured $0.

Jonah's limit (2026-12-18): only a route the routing settings declare free or local makes a zero or missing cost a
measured $0; a ``:free`` model id or a $0 price-list entry alone does not. ``priced_spend``'s BYOK branch read a
stored cost of 0.00 as spend $0 whenever the provider catalogue (or models.dev through it) listed the model at a zero
price -- so a customer-key run on the tenant overlay that records its backend counted as measured, while
``projection_delegation_savings`` (migration 103), which prices only from the manifest, called the same run
unpriced. The two readings of one run disagreed.

AC38 (operator ruling 2026-12-24) prices a stored zero on a model id ending ``:free`` itself (G5), so the cases
below run on ``vendor/neutral-promo-model``, an id not named ``:free`` that the catalogue lists at $0 through
``byok-openrouter`` (the price call is fixed here so no case passes on an empty price list):
  C1  stored cost 0.00 with the backend recorded: unpriced (fails before the fix: priced $0)
  C2  stored cost missing with the backend recorded: unpriced
  C3  stored cost 0.00 with no backend recorded: unpriced
  G1  guard: the same run on a free route (cheap_frontier) is measured $0
  G2  guard: a catalogue-priced paid model keeps its positive cost as spend
  G3  guard: a positive cost on a catalogue-free model is still no price
  G4  instrument: the price call was made for C1, so its answer is what decided it
  G5  AC38: a ``:free`` id with a stored 0.00, tokens and its backend recorded (the dev run of 2026-12-24) is
      measured $0, although the catalogue lists it at $0 too (fails if the rule sits behind the catalogue branch)
  G6  (review 2026-12-25, F30) a stored 0.00 on a model the catalogue prices above zero is unpriced in
      priced_spend and in the metering fold, as every view leaves it (fails before the fix: priced $0)
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest

from omnimarket.handlers.routing import byok_provider_backends as catalogue
from omnimarket.models.priced_spend import priced_spend
from omnimarket.nodes.node_metering_summary_compute.models.model_metering_record_row import (
    METERING_USAGE_COLUMN,
)
from tests.unit.nodes.node_projection_delegation.test_free_and_local_runs_measured_zero_omn27474 import (
    CREATED,
    _fold_rows,
)

pytestmark = pytest.mark.unit

_MODEL = "vendor/neutral-promo-model"
_FREE_ID = "vendor/neutral-model:free"
_BACKEND = "byok-openrouter"


def _run(**overrides: object) -> dict[str, object]:
    row: dict[str, object] = {
        "model_name": _MODEL,
        "delegated_to": _MODEL,
        "backend_id": _BACKEND,
        "cost_usd": Decimal("0.00"),
        "cost_tier_name": "tenant_overlay",
        "cost_tier_type": "",
        "tokens_input": 281,
        "tokens_output": 202,
    }
    row.update(overrides)
    return row


@pytest.fixture
def price_calls(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """The catalogue prices the free model at zero and a paid one at a positive price; every call is recorded."""
    calls: list[tuple[str, str]] = []

    def _price(backend_id: str, endpoint: str, model: str, **_: Any) -> Any:
        calls.append((backend_id, model))
        if model in (_MODEL, _FREE_ID):
            return (
                (Decimal("0"), Decimal("0")),
                "models.dev",
                "2026-12-18T00:00:00+00:00",
            )
        if model == "paid/model-omn27474":
            return ((Decimal("0.5"), Decimal("1.5")), "catalogue", None)
        return None

    monkeypatch.setattr(catalogue, "byok_model_price_with_source", _price)
    return calls


def test_c1_zero_cost_on_the_overlay_is_not_measured(
    price_calls: list[tuple[str, str]],
) -> None:
    assert priced_spend(_run()) is None


def test_c2_missing_cost_on_the_overlay_is_not_measured(
    price_calls: list[tuple[str, str]],
) -> None:
    assert priced_spend(_run(cost_usd=None)) is None


def test_c3_zero_cost_with_no_backend_is_not_measured(
    price_calls: list[tuple[str, str]],
) -> None:
    assert priced_spend(_run(backend_id=None)) is None


def test_g1_the_same_run_on_a_free_route_is_measured_zero(
    price_calls: list[tuple[str, str]],
) -> None:
    assert priced_spend(_run(cost_tier_name="cheap_frontier")) == Decimal("0")
    assert priced_spend(_run(cost_tier_type="free_local", cost_usd=None)) == Decimal(
        "0"
    )


def test_g2_a_catalogue_priced_paid_model_keeps_its_cost(
    price_calls: list[tuple[str, str]],
) -> None:
    run = _run(
        model_name="paid/model-omn27474",
        delegated_to="paid/model-omn27474",
        cost_usd=Decimal("0.0042"),
    )
    assert priced_spend(run) == Decimal("0.0042")


def test_g3_a_positive_cost_on_a_catalogue_free_model_is_no_price(
    price_calls: list[tuple[str, str]],
) -> None:
    assert priced_spend(_run(cost_usd=Decimal("0.01"))) is None


def test_g4_the_catalogue_was_asked(price_calls: list[tuple[str, str]]) -> None:
    priced_spend(_run())
    assert (_BACKEND, _MODEL) in price_calls


def test_g5_a_free_id_with_a_stored_zero_is_measured_zero(
    price_calls: list[tuple[str, str]],
) -> None:
    run = _run(model_name=_FREE_ID, delegated_to=_FREE_ID)
    assert priced_spend(run) == Decimal("0")


def test_g6_a_stored_zero_on_a_catalogue_priced_paid_model_is_no_price(
    price_calls: list[tuple[str, str]],
) -> None:
    run = _run(model_name="paid/model-omn27474", delegated_to="paid/model-omn27474")
    assert run["cost_usd"] == Decimal("0.00")
    assert priced_spend(run) is None
    # Instrument: the catalogue was asked, and it priced this model above zero.
    assert (_BACKEND, "paid/model-omn27474") in price_calls

    summary = _fold_rows(
        [
            run
            | {
                "correlation_id": "f30-catalogue-paid-zero",
                "created_at": CREATED,
                "task_type": "summarization",
                "cost_savings_usd": None,
                METERING_USAGE_COLUMN: "measured",
            }
        ]
    )

    assert summary.runs_unknown_spend == 1
    assert summary.runs_measured == 0
