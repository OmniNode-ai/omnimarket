# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC18 of OMN-26688: a text model on Z.AI's price page costs what the page says.

The prices were read from the public page on 2026-12-30 and sit in the receipt. Each
test catches one way to go wrong: a price that is missing, typed wrong or swapped, a
price without its address and date, a price for a model the page does not name, and a
free price the page does not state.
"""

from __future__ import annotations

import json
import re
from decimal import Decimal
from pathlib import Path

import pytest

from omnimarket.handlers.routing.byok_provider_backends import (
    byok_model_price_with_source,
    load_byok_plan_catalog,
)

_PAGE = json.loads(
    (
        Path(__file__).parents[2] / "fixtures/receipts/zai_text_prices_2026_12_30.json"
    ).read_text(encoding="utf-8")
)
PRICES = {
    model: (Decimal(price_in), Decimal(price_out))
    for model, (price_in, price_out) in _PAGE["text_models"].items()
}
_ROW = load_byok_plan_catalog()[("glm", "general_api")]
_DECLARED = (*((_ROW.pricing,) if _ROW.pricing else ()), *_ROW.model_prices)


def _price(
    model: str,
) -> tuple[tuple[Decimal, Decimal], str, str | None] | None:
    """The price of a call on a customer's Z.AI key, with a models.dev that knows
    every model at a price the page never states."""
    return byok_model_price_with_source(
        _ROW.backend_id,
        _ROW.endpoint_url,
        model,
        models_dev_price=lambda _provider, _model: (
            (Decimal(77), Decimal(99)),
            "2026-12-30T00:00:00Z",
        ),
    )


@pytest.mark.parametrize("model", sorted(PRICES))
def test_each_text_model_of_the_page_costs_what_the_page_says(model: str) -> None:
    assert _price(model) == (PRICES[model], "byok_provider_backends", None)


def test_no_other_model_has_a_declared_price() -> None:
    assert {price.model_name for price in _DECLARED} - set(PRICES) == set()


def test_a_model_that_the_page_does_not_name_stays_unknown() -> None:
    assert (
        byok_model_price_with_source(
            _ROW.backend_id, _ROW.endpoint_url, "glm-model-nobody-declared"
        )
        is None
    )


def test_only_a_model_that_the_page_calls_free_costs_nothing() -> None:
    free = {
        price.model_name
        for price in _DECLARED
        if 0 in (price.input_per_1m_usd, price.output_per_1m_usd)
    }
    assert free == set(_PAGE["free"])


def test_each_price_names_the_page_and_the_day_it_was_read() -> None:
    where = re.compile(r"docs\.z\.ai/guides/overview/pricing, read 20\d\d-\d\d-\d\d")
    assert [p.model_name for p in _DECLARED if not where.search(p.source)] == []


def test_the_coding_plan_row_has_no_price() -> None:
    # Its quota is a flat rate, and no customer is routed there.
    plan = load_byok_plan_catalog()[("glm", "coding_plan")]
    assert (plan.pricing, plan.model_prices) == (None, ())
