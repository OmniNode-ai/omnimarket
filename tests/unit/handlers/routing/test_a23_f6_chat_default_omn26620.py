# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23, fixer f6, item 3 (AC126): a listed default is a chat model.

Failure modes this file catches:
* a list with a cheap embedding model (``endpoint_families`` ["embeddings"]) next to
  a chat model resolves to the embedding model, which cannot chat;
* a list of only non-chat models resolves to one of them;
* a model that names no families (older lists) stops being eligible.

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


def _entry(model_id: str, rate=None, families=None) -> dict:
    block: dict = {"currency_code": "USD"}
    if rate is not None:
        block["input_rate_thousandths"] = rate
        block["output_rate_thousandths"] = rate
    if families is not None:
        block["endpoint_families"] = families
    return {"id": model_id, "uniblock": block}


def _discover(entries: list[dict]):
    row = resolve_byok_provider_backend("hopscotch")
    if row is None:  # a catalogue-listed row the default catalogue omits
        row = backends._read_plan_catalog(backends.CATALOG_PATH).get(
            ("hopscotch", "api")
        )
    assert row is not None

    def get(*, url, timeout_seconds, extra_headers):
        return {"data": entries}

    return discover_byok_model_sync(row, _KEY, get=get)


def test_a_cheap_embedding_model_is_not_the_default() -> None:
    found = _discover(
        [
            _entry("a/text-embedding-3-small", 20, ["embeddings"]),
            _entry("b/chat", 500, ["chat_completions"]),
        ]
    )
    assert found.model == "b/chat"


def test_a_list_of_only_embedding_models_names_no_listed_default() -> None:
    from omnimarket.handlers.routing.byok_model_discovery import _listed_default

    row = resolve_byok_provider_backend("hopscotch")
    if row is None:
        row = backends._read_plan_catalog(backends.CATALOG_PATH).get(
            ("hopscotch", "api")
        )
    body = {"data": [_entry("a/text-embedding-3-small", 20, ["embeddings"])]}
    assert _listed_default(row, body, ()) is None


def test_a_model_that_names_no_families_stays_eligible() -> None:
    found = _discover([_entry("a/embed", 20, ["embeddings"]), _entry("m/plain", 900)])
    assert found.model == "m/plain"


def test_a_model_with_chat_among_several_families_is_eligible() -> None:
    found = _discover(
        [_entry("a/multi", 10, ["embeddings", "chat_completions"]), _entry("b/x", 99)]
    )
    assert found.model == "a/multi"
