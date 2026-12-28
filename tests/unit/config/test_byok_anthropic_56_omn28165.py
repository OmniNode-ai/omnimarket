# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28165: the Anthropic rows offer Claude 5.6, and every offered Sonnet or Opus
is priced.

The catalogue pins the offered ids by hand. Before this change no Anthropic row
declared a price and the shipped price list has no ``anthropic`` provider, so an
offered model was priced only where a models.dev copy happened to be kept.
"""

from decimal import Decimal

import pytest

from omnimarket.handlers.routing.byok_provider_backends import (
    ModelByokProviderBackend,
    byok_model_price_per_1m,
    load_byok_plan_catalog,
)

pytestmark = pytest.mark.unit

Catalog = dict[tuple[str, str], ModelByokProviderBackend]
#: USD per 1M ``(input, output)`` tokens by preference tag.
PRICES = {
    "sonnet": (Decimal("2"), Decimal("10")),
    "opus": (Decimal("4"), Decimal("20")),
}

ANTHROPIC_KEYS = [("anthropic", "api"), ("anthropic", "api_native")]


@pytest.fixture
def catalog() -> Catalog:
    return load_byok_plan_catalog()


@pytest.fixture
def anthropic_rows(catalog: Catalog) -> list[ModelByokProviderBackend]:
    rows = []
    for key in ANTHROPIC_KEYS:
        assert key in catalog, f"Missing expected Anthropic row: {key}"
        rows.append(catalog[key])
    return rows


def _offered(row: ModelByokProviderBackend, tag: str) -> list[tuple[str, str]]:
    """``(model id, generation)`` of each default the row's ``tag`` entries match."""
    found = []
    for model_id in row.default_models:
        for preference in row.model_preference:
            generation = preference.generation_of(model_id)
            if tag in preference.tags and generation is not None:
                found.append((model_id, "-".join(str(part) for part in generation)))
    return found


def test_byok_anthropic_offers_56(
    anthropic_rows: list[ModelByokProviderBackend],
) -> None:
    """Both Anthropic rows offer one Sonnet and one Opus, each of generation 5.6."""
    for row in anthropic_rows:
        for tag in PRICES:
            assert [generation for _, generation in _offered(row, tag)] == ["5-6"], (
                f"{row.plan} row offers {row.default_models} for {tag}"
            )


def test_claude_56_price_rows(
    anthropic_rows: list[ModelByokProviderBackend],
) -> None:
    """The offered 5.6 Sonnet is priced (2, 10) and the 5.6 Opus (4, 20) per 1M."""
    for row in anthropic_rows:
        for tag, expected in PRICES.items():
            offered = [m for m, g in _offered(row, tag) if g == "5-6"]
            assert offered, f"{row.plan} row offers no 5.6 {tag}"
            assert (
                byok_model_price_per_1m(row.backend_id, row.endpoint_url, offered[0])
                == expected
            ), f"{offered[0]} on the {row.plan} row"


def test_every_offered_sonnet_and_opus_has_a_price(catalog: Catalog) -> None:
    """A Sonnet or Opus offered on any Anthropic row has a price, so the next id
    bump cannot ship without its price row."""
    rows = [row for (provider, _), row in catalog.items() if provider == "anthropic"]
    assert rows
    for row in rows:
        for tag in PRICES:
            offered = _offered(row, tag)
            assert offered, f"{row.plan} row offers no {tag}"
            for model_id, _ in offered:
                assert (
                    byok_model_price_per_1m(row.backend_id, row.endpoint_url, model_id)
                    is not None
                ), f"{model_id} is offered on the {row.plan} row and has no price"
