# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Exercise the real delegation effect. Only the inventory, route and transport are fixtures."""

from dataclasses import replace
from hashlib import sha256
from unittest.mock import Mock
from uuid import UUID

import pytest

from omnimarket.handlers.routing.delegation_backend_resolution import (
    ModelResolvedDelegationBackend,
)
from omnimarket.nodes.node_code_eval_trial_orchestrator.orchestration import (
    trial_provider as trial,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers import (
    handler_llm_delegation_call as effect,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers import (
    transport,
)

pytestmark = pytest.mark.unit

_ENDPOINT = "http://127.0.0.1:1234/v1/chat/completions"
_PROVIDER = trial.PinnedProvider(
    model="local-model",
    backend_id="local-backend",
    model_revision="fixture",
    max_tokens=128,
    temperature=0.3,
    endpoint_sha256=sha256(_ENDPOINT.encode()).hexdigest(),
)
_BACKEND = ModelResolvedDelegationBackend(
    backend_id=_PROVIDER.backend_id,
    model_id=_PROVIDER.model,
    tier="local",
    endpoint_ref=_ENDPOINT,
    max_tokens=128,
    timeout_ms=5000,
    supports_response_format_json_schema=True,
)
_PAYLOAD = _PROVIDER.payload("a private task", {"type": "object"})
_IDS = {"call_id": UUID(int=2), "run_id": UUID(int=1)}
_REPLY = trial.TrialReply(
    "{}", None, None, None, str(_IDS["call_id"]), sha256(b"{}").hexdigest()
)


@pytest.fixture
def post(monkeypatch: pytest.MonkeyPatch) -> Mock:
    monkeypatch.setattr(
        trial, "resolve_delegation_backend", Mock(return_value=_BACKEND)
    )
    monkeypatch.setattr(effect, "_is_endpoint_healthy", lambda _url: True)
    monkeypatch.setattr(
        transport, "probe_served_models", Mock(return_value={_PROVIDER.model})
    )
    result = transport.ModelTransportResponse(
        status_code=200,
        latency_ms=30,
        json_body={
            "choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}]
        },
    )
    send = Mock(return_value=result)
    monkeypatch.setattr(transport, "post_chat_completion", send)
    return send


def test_measured_usage_and_complete_provider_input(post: Mock) -> None:
    post.return_value.json_body["usage"] = {"prompt_tokens": 57, "completion_tokens": 2}
    assert _PROVIDER.invoke(_PAYLOAD, **_IDS) == replace(
        _REPLY, input_tokens=57, output_tokens=2
    )
    post.assert_called_once_with(
        endpoint_url=_ENDPOINT, payload=_PAYLOAD, timeout_seconds=5, extra_headers={}
    )


def test_missing_usage_and_cost_stay_unknown(post: Mock) -> None:
    assert _PROVIDER.invoke(_PAYLOAD, **_IDS) == _REPLY
    post.return_value.json_body["usage"] = {"cost": 0}
    assert _PROVIDER.invoke(_PAYLOAD, **_IDS).cost_usd == 0


def test_requires_live_preflight_and_no_new_tools(post: Mock) -> None:
    offline = replace(_PROVIDER, endpoint_sha256=None)
    assert offline.payload("a private task", {"type": "object"}) == _PAYLOAD
    with pytest.raises(RuntimeError, match="preflight"):
        offline.invoke(_PAYLOAD, **_IDS)
    with pytest.raises(RuntimeError, match="invalid single-edit"):
        _PROVIDER.invoke(_PAYLOAD | {"tools": []}, **_IDS)
    post.assert_not_called()


@pytest.mark.parametrize(
    "change",
    [
        {"endpoint_ref": "https://api.example.com/v1/chat/completions"},
        {"secret_ref": "secret"},
        {"model_id": "alias"},
        {"endpoint_ref": _ENDPOINT + "/"},
        {"max_tokens": 127},
        {"supports_response_format_json_schema": False},
    ],
)
def test_backend_drift_never_dispatches(
    change: dict[str, object], monkeypatch: pytest.MonkeyPatch, post: Mock
) -> None:
    monkeypatch.setattr(
        trial,
        "resolve_delegation_backend",
        Mock(return_value=_BACKEND.model_copy(update=change)),
    )
    with pytest.raises(RuntimeError, match="preflight"):
        _PROVIDER.invoke(_PAYLOAD, **_IDS)
    post.assert_not_called()


def test_missing_served_inventory_aborts_before_post(
    monkeypatch: pytest.MonkeyPatch, post: Mock
) -> None:
    monkeypatch.setattr(transport, "probe_served_models", Mock(return_value=None))
    with pytest.raises(trial.TrialProviderError, match="provider_error"):
        _PROVIDER.invoke(_PAYLOAD, **_IDS)
    post.assert_not_called()


def test_unplanned_change_in_effect_aborts_before_post(
    monkeypatch: pytest.MonkeyPatch, post: Mock
) -> None:
    # Route changes the token limit key *after* the trial prepares the payload.
    monkeypatch.setattr(
        effect, "token_limit_field_for_endpoint", lambda _url: "different_limit"
    )
    with pytest.raises(trial.TrialProviderError, match="provider_error"):
        _PROVIDER.invoke(_PAYLOAD, **_IDS)
    post.assert_not_called()


@pytest.mark.parametrize(
    ("finish", "text", "reason"),
    [
        ("length", "{", "output_limit"),
        ("stop", "", "empty_reply"),
        ("content_filter", "private response", "unconfirmed_reply"),
    ],
)
def test_incomplete_reply_retains_measured_usage(
    finish: str, text: str, reason: str, post: Mock
) -> None:
    post.return_value.json_body.update(
        choices=[{"finish_reason": finish, "message": {"content": text}}],
        usage={"prompt_tokens": 57, "completion_tokens": 12},
    )
    with pytest.raises(trial.TrialProviderError, match=reason) as failure:
        _PROVIDER.invoke(_PAYLOAD, **_IDS)
    assert failure.value.reason == reason
    assert failure.value.reply == trial.TrialReply(
        text, 57, 12, None, str(_IDS["call_id"]), sha256(text.encode()).hexdigest()
    )
    assert str(failure.value) == reason
    post.assert_called_once()


def test_reply_from_another_model_is_never_attributed(post: Mock) -> None:
    post.return_value.json_body["model"] = "another-model"
    with pytest.raises(trial.TrialProviderError, match="unconfirmed_reply") as failure:
        _PROVIDER.invoke(_PAYLOAD, **_IDS)
    assert failure.value.reply is None
    post.assert_called_once()
