# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23, item 17 (AC129), fixer f7: the orchestrator's path.

Failure mode: ``HandlerInferenceIntent`` -- the handler the orchestrator actually
dispatches to -- still read ``scheme://host/v1/models`` with ``Authorization:
Bearer <key>`` before each call (seen: https://openrouter.ai/v1/models and
https://generativelanguage.googleapis.com/v1/models, twice each). That URL is a
guess from the host alone, so the customer's key went to a path the provider's
docs never named, and when the guessed list did not name the model the call was
refused with ``model_attribution_mismatch``. A call that carries a key now sends
no probe and "no evidence" never refuses. A keyless local server is still checked.

All network is replaced by recorders; nothing leaves the process.
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import httpx
import pytest
from omnibase_core.models.delegation.wire import (
    EnumCredentialSource,
    ModelInferenceIntent,
)

import omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_inference_intent as hii
from omnimarket.nodes.node_llm_delegation_call_effect.handlers import transport

pytestmark = pytest.mark.unit

KEY = "notarealkey-0000-1111-2222-probecheck"
TENANT = "d562bf4a-a3f1-4016-8e33-7d4214f62fce"
REF = f"cred_{TENANT}_openrouter_82dc9093c04a491295b86aa3d6001353"


@pytest.fixture
def wire(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[Any]]:
    """Record every probe GET and chat POST; the probe lists only ``other-model``."""
    seen: dict[str, list[Any]] = {"gets": [], "posts": []}

    def fake_auth(
        *, url: str, timeout_seconds: float, extra_headers: dict[str, str]
    ) -> Any:
        seen["gets"].append((url, dict(extra_headers)))
        return {"data": [{"id": "other-model"}]}

    def fake_plain(url: str, *, timeout_seconds: float) -> Any:
        seen["gets"].append((url, {}))
        return {"data": [{"id": "other-model"}]}

    class _Client:
        def __init__(self, *a: Any, **k: Any) -> None:
            return None

        def __enter__(self) -> _Client:
            return self

        def __exit__(self, *e: Any) -> None:
            return None

        def close(self) -> None:
            return None

        def post(self, url: str, **kw: Any) -> httpx.Response:
            seen["posts"].append((url, dict(kw.get("headers") or {})))
            return httpx.Response(
                200,
                request=httpx.Request("POST", url),
                json={
                    "id": "r",
                    "choices": [
                        {"message": {"content": "ok"}, "finish_reason": "stop"}
                    ],
                    "usage": {"prompt_tokens": 1, "completion_tokens": 1},
                },
            )

    monkeypatch.setattr(transport, "get_provider_json", fake_auth)
    monkeypatch.setattr(transport, "_httpx_get_json", fake_plain)
    monkeypatch.setattr(transport, "_curl_get_json", fake_plain)
    monkeypatch.setattr(hii.httpx, "Client", _Client)
    monkeypatch.setattr(hii, "_resolve_api_key", lambda ref: KEY if ref else None)
    transport.served_models_cache.clear()
    yield seen
    transport.served_models_cache.clear()


def _keyed(url: str, model: str) -> ModelInferenceIntent:
    return ModelInferenceIntent.model_validate(
        {
            "base_url": url,
            "model": model,
            "system_prompt": "s",
            "prompt": "p",
            "max_tokens": 16,
            "correlation_id": uuid4(),
            "tenant_id": TENANT,
            "expected_credential_source": EnumCredentialSource.CUSTOMER_KEY,
            "api_key_ref": REF,
        }
    )


@pytest.mark.parametrize(
    ("url", "model"),
    [
        (
            "https://openrouter.ai/api/v1/chat/completions",
            "openrouter/cypher-alpha:free",
        ),
        (
            "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
            "gemini-2.5-flash",
        ),
        ("https://gateway.example.test/custom/chat", "m"),
    ],
)
def test_a_keyed_call_sends_no_probe_and_is_not_refused(
    wire: dict[str, list[Any]], url: str, model: str
) -> None:
    resp = hii.HandlerInferenceIntent().handle(_keyed(url, model))

    assert wire["gets"] == [], "the key went to a guessed /v1/models"
    assert not any(KEY in str(h) for _, h in wire["gets"])
    assert "model_attribution_mismatch" not in (resp.error_message or "")
    # Positive control: the key did reach the real chat endpoint.
    assert [u for u, _ in wire["posts"]] == [url]
    assert KEY in str(wire["posts"][0][1])


def test_a_key_in_extra_headers_alone_also_stops_the_probe(
    wire: dict[str, list[Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    intent = ModelInferenceIntent.model_validate(
        {
            "base_url": "https://gateway.example.test/custom/chat",
            "model": "m",
            "system_prompt": "s",
            "prompt": "p",
            "max_tokens": 16,
            "correlation_id": uuid4(),
            "extra_headers": {"x-api-key": KEY},
        }
    )
    resp = hii.HandlerInferenceIntent().handle(intent)

    assert wire["gets"] == []
    assert "model_attribution_mismatch" not in (resp.error_message or "")


def test_positive_control_a_keyless_local_server_is_still_checked(
    wire: dict[str, list[Any]],
) -> None:
    """The recorders work: a keyless call probes and refuses a model not served."""
    intent = ModelInferenceIntent.model_validate(
        {
            "base_url": "http://127.0.0.1:9/v1/chat/completions",
            "model": "the-model",
            "system_prompt": "s",
            "prompt": "p",
            "max_tokens": 16,
            "correlation_id": uuid4(),
        }
    )
    resp = hii.HandlerInferenceIntent().handle(intent)

    assert [u for u, _ in wire["gets"]][:1] == ["http://127.0.0.1:9/v1/models"]
    assert "model_attribution_mismatch" in (resp.error_message or "")
    assert wire["posts"] == []
