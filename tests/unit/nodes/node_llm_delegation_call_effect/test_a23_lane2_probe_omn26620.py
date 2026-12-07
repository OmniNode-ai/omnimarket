# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23, item 17 (AC129): a key is never sent to a guessed path.

Failure mode: before each call the effect read ``scheme://host/v1/models`` with
the customer's key to check which model is served. That path is a guess made from
the host alone; a provider whose list lives elsewhere (OpenRouter's is under
``/api/v1``, Google's is ``/v1beta``) gets the customer's key at a URL its docs
never named. A call that carries a key now sends no probe at all: the customer's model was
chosen from the list the key's own catalogue row names when it was added, so the
check adds nothing, and an unmocked test no longer reaches a provider with a key.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

import pytest

from omnimarket.handlers.routing.byok_provider_backends import (
    resolve_byok_provider_backend,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers import transport
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_llm_delegation_call import (
    HandlerLlmDelegationCall,
    _served_models_cache,
)
from tests.unit.nodes.node_llm_delegation_call_effect.test_handler_llm_delegation_call import (
    _HANDLER_MODULE,
    _clear_secret_store_cache,
    _make_api_response,
    _make_request,
    _patch_post,
    _register_local_secret,
)

pytestmark = pytest.mark.unit

KEY = "plainwordkey-9f8e7d6c5b4a-probe"
REF = "llm.testprovider.api_key"


@pytest.fixture
def seen_gets(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, str]]]:
    """Every GET the probe makes: (url, headers). Nothing leaves the process."""
    seen: list[tuple[str, dict[str, str]]] = []

    def fake_authenticated(
        *, url: str, timeout_seconds: float, extra_headers: dict[str, str]
    ) -> dict[str, Any]:
        seen.append((url, dict(extra_headers)))
        return {"data": [{"id": "the-model"}]}

    def fake_plain(url: str, *, timeout_seconds: float) -> dict[str, Any]:
        seen.append((url, {}))
        return {"data": [{"id": "the-model"}]}

    monkeypatch.setattr(transport, "get_provider_json", fake_authenticated)
    monkeypatch.setattr(transport, "_httpx_get_json", fake_plain)
    monkeypatch.setattr(transport, "_curl_get_json", fake_plain)
    _served_models_cache.clear()
    return seen


def _call(monkeypatch: pytest.MonkeyPatch, endpoint: str, *, key: bool) -> Any:
    _clear_secret_store_cache(monkeypatch)
    if key:
        _register_local_secret(REF, KEY)
    _patch_post(monkeypatch, json_body=_make_api_response("ok"))
    request = _make_request(
        endpoint_ref=endpoint,
        model_id="the-model",
        **({"secret_ref": REF} if key else {}),
    )
    with patch(f"{_HANDLER_MODULE}._is_endpoint_healthy", return_value=True):
        return HandlerLlmDelegationCall()(request)


def test_a_call_carrying_a_customers_key_sends_it_to_no_probe_at_all(
    monkeypatch: pytest.MonkeyPatch, seen_gets: list[tuple[str, dict[str, str]]]
) -> None:
    row = resolve_byok_provider_backend("openrouter")
    assert row is not None
    guessed = "https://openrouter.ai/v1/models"
    assert guessed != row.models_url  # the two differ, so the test can tell them apart
    result = _call(monkeypatch, row.endpoint_url, key=True)
    assert result.success is True  # the call itself goes ahead
    assert seen_gets == []  # neither the guessed path nor the row's own list URL


def test_a_key_is_never_sent_to_a_url_no_catalogue_row_names(
    monkeypatch: pytest.MonkeyPatch, seen_gets: list[tuple[str, dict[str, str]]]
) -> None:
    result = _call(monkeypatch, "https://gateway.example.test/custom/chat", key=True)
    assert result.success is True  # the call itself goes ahead
    assert [url for url, _ in seen_gets] == []
    # Nothing left carrying the key either.
    assert not [h for _, h in seen_gets if KEY in str(h)]


def test_a_keyless_local_server_is_still_probed_as_before(
    monkeypatch: pytest.MonkeyPatch, seen_gets: list[tuple[str, dict[str, str]]]
) -> None:
    """Control: no key means nothing to protect, and the local check is unchanged."""
    _call(monkeypatch, "http://127.0.0.1:8000/v1/chat/completions", key=False)
    assert [url for url, _ in seen_gets] == ["http://127.0.0.1:8000/v1/models"]
