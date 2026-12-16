# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23, item 14 (AC126): a Hopscotch key's default comes from its own list.

Failure modes this file catches:
* a Hopscotch key (no ``default_models``: the docs publish no model list) is given
  the lexicographically greatest id of its list, not the cheapest chat model the
  list prices, and not the first listed one when it prices nothing;
* a model the list marks retired or deprecated is chosen as the default;
* the rule is applied to a provider that has defaults of its own;
* the yaml note does not say which rule picks the default.

Every list is a fake body handed to ``get``; nothing reaches a provider.
"""

from __future__ import annotations

from pathlib import Path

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
    if row is None:  # a catalogue-listed row the default catalogue omits
        row = backends._read_plan_catalog(backends.CATALOG_PATH).get((provider, "api"))
    assert row is not None, provider
    return row


def _entry(model_id: str, input_rate=None, output_rate=None, **more) -> dict:
    block: dict = {"currency_code": "USD"}
    if input_rate is not None:
        block["input_rate_thousandths"] = input_rate
        block["output_rate_thousandths"] = output_rate
    return {"id": model_id, "uniblock": block, **more}


def _discover(entries: list[dict], provider: str = "hopscotch"):
    row = _row(provider)

    def get(*, url, timeout_seconds, extra_headers):
        return {"data": entries}

    return discover_byok_model_sync(row, _KEY, get=get)


def test_hopscotch_has_no_hard_coded_default() -> None:
    assert _row("hopscotch").default_models == ()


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


def test_the_yaml_note_names_the_rule() -> None:
    text = Path(backends.CATALOG_PATH).read_text(encoding="utf-8")
    start = text.index("- provider: hopscotch")
    note = text[text.rindex("# OMN-26688", 0, start) : start]
    assert "cheapest listed chat model" in note
    assert "first listed chat model" in note
    assert "Not measured" in note
