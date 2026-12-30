# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23, item 14 (AC126): a compatible server's default comes from its own list.

Failure modes this file catches:
* a compatible server with no ``default_models`` is given
  the lexicographically greatest id of its list, not the cheapest chat model the
  list prices, and not the first listed one when it prices nothing;
* a model the list marks retired or deprecated is chosen as the default;
* the rule is applied to a provider that has defaults of its own.

Every list is a fake body handed to ``get``; nothing reaches a provider.
"""

from __future__ import annotations

import pytest

from omnimarket.handlers.routing import byok_provider_backends as backends
from omnimarket.handlers.routing.byok_model_discovery import discover_byok_model_sync
from omnimarket.handlers.routing.byok_provider_backends import (
    resolve_byok_provider_backend,
)

pytestmark = pytest.mark.unit

_KEY = "ub_live_FAKEKEYFRAGMENT"


def _row(provider: str):
    row = resolve_byok_provider_backend(provider)
    assert row is not None, provider
    return row


def _entry(model_id: str, input_rate=None, output_rate=None, **more) -> dict:
    block: dict = {"currency_code": "USD"}
    if input_rate is not None:
        block["input_rate_thousandths"] = input_rate
        block["output_rate_thousandths"] = output_rate
    return {"id": model_id, "uniblock": block, **more}


def _discover(entries: list[dict], provider: str = "openai_compatible"):
    row = _row(provider)

    def get(*, url, timeout_seconds, extra_headers):
        return {"data": entries}

    return discover_byok_model_sync(row, _KEY, get=get)


def test_by_url_has_no_hard_coded_default() -> None:
    assert _row("openai_compatible").default_models == ()


def test_the_cheapest_priced_chat_model_is_the_default() -> None:
    found = _discover(
        [
            _entry("openai-main/zeta-big", 5000, 15000),
            _entry("anthropic-main/mid", 800, 4000),
            _entry("openai-main/alpha-mini", 150, 600),
            _entry("unpriced/zzz"),  # unknown price is never free
        ]
    )
    assert found.outcome == "resolved"
    assert found.model == "openai-main/alpha-mini"


def test_a_retired_model_is_never_the_default() -> None:
    found = _discover(
        [
            _entry("z/cheap-but-retired", 1, 1, lifecycle="retired"),
            _entry("b/ok", 900, 900),
        ]
    )
    assert found.model == "b/ok"


def test_with_no_prices_listed_the_first_listed_chat_model_is_the_default() -> None:
    found = _discover([_entry("m/first"), _entry("z/last"), _entry("a/second")])
    assert found.model == "m/first"


def test_a_provider_with_its_own_defaults_is_not_changed() -> None:
    row = _row("openai")
    assert row.default_models
    found = _discover([{"id": "gpt-6-luna"}, {"id": "gpt-6.2-sol"}], "openai")
    assert found.model == backends.select_byok_model(row, ["gpt-6-luna", "gpt-6.2-sol"])


def test_no_default_can_be_selected_for_a_retired_provider() -> None:
    assert ("hopscotch", "api") not in backends._read_plan_catalog(
        backends.CATALOG_PATH
    )
