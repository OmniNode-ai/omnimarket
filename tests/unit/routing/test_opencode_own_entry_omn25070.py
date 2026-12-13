# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OpenCode and OpenCode Go have their own entries in the provider table.

Values from opencode.ai/docs/console (models, go, api/inference), read 2026-12-01.

Failure modes:
  E1 the address a key is sent to still comes from the models.dev list, so a
     changed list row moves it
  E2 the two share one backend, so one's key is used for the other
  E3 the key link is a docs page, not the Console where a key is made
  E4 Go, a subscription with one shared allowance, reads as pay as you go
"""

from __future__ import annotations

from collections.abc import Iterator
from unittest.mock import patch

import pytest

from omnimarket.handlers.routing import byok_provider_backends as backends

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _no_models_dev_list() -> Iterator[None]:
    """Every test here reads the table with the shipped list emptied."""
    caches = (backends.load_byok_plan_catalog, backends.load_byok_provider_catalog)
    with patch.object(backends, "load_byok_catalog_providers", dict):
        for cache in caches:
            cache.cache_clear()
        assert backends.resolve_byok_provider_backend("deepseek") is None  # control
        yield
    for cache in caches:
        cache.cache_clear()


@pytest.mark.parametrize(
    ("provider", "base", "models_url"),
    [
        (
            "opencode",
            "https://opencode.ai/inference/openai/v1",
            # Amended 2026-12-06 (OMN-26620 Amendment 23, item 15): the DOCUMENTED
            # list URLs (opencode.ai/docs/console/models, opencode.ai/docs/go).
            "https://opencode.ai/inference/v1/models",
        ),
        (
            "opencode-go",
            "https://opencode.ai/inference/go/openai/v1",
            "https://opencode.ai/inference/go/v1/models",
        ),
    ],
)
def test_e1_e3_its_own_addresses_and_key_page(
    provider: str, base: str, models_url: str
) -> None:
    row = backends.resolve_byok_provider_backend(provider)
    assert row is not None
    assert row.endpoint_url == f"{base}/chat/completions"
    assert row.models_url == models_url
    assert row.key_page == "https://opencode.ai/console"
    assert row.customer_chooses_model


def test_e2_e4_go_is_a_separate_subscription() -> None:
    plain = backends.resolve_byok_provider_backend("opencode")
    go = backends.resolve_byok_provider_backend("opencode-go")
    assert plain is not None
    assert go is not None
    assert plain.backend_id != go.backend_id
    assert plain.limit_model.billing == "pay_as_you_go"
    assert go.limit_model.billing == "flat_rate_quota"
    assert go.limit_model.counter_scope == "plan"
