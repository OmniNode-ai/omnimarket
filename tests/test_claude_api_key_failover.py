# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Ordered-key failover for the Claude API delegation backends (OMN-27099).

One request carries an ordered list of store key names. A credit, billing or
auth refusal moves to the next key; a 429 retries the same key once, then moves
on; every slot tried is named on the result (the slot number, never the value);
all refused ends ``credentials_exhausted`` with no retry loop.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from omnimarket.enums.enum_delegation_failure_class import EnumDelegationFailureClass
from omnimarket.enums.enum_secret_source import EnumSecretSource
from omnimarket.events.llm_delegation_call import ModelLlmDelegationCallRequest
from omnimarket.models.secret_store.model_secret_resolution_error import (
    SecretResolutionError,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers import (
    handler_llm_delegation_call as effect,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers import transport
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.claude_credit_guard import (
    ClaudeCreditGuard,
)

pytestmark = pytest.mark.unit

_MODEL = "claude-fable-5-2"
_URL = "https://api.anthropic.com/v1/messages"
_REFS = (
    "llm.anthropic.api_key_1",
    "llm.anthropic.api_key_2",
    "llm.anthropic.api_key_3",
)
_VALUES = {ref: f"synthetic-omn27099-value-{n}" for n, ref in enumerate(_REFS, 1)}

_CREDIT = (
    400,
    {
        "type": "error",
        "error": {
            "type": "invalid_request_error",
            "message": "Your credit balance is too low to access the Anthropic API.",
        },
    },
)
_BAD_KEY = (401, {"type": "error", "error": {"type": "authentication_error"}})
_FORBIDDEN = (403, {"type": "error", "error": {"type": "permission_error"}})
_THROTTLE = (429, {"type": "error", "error": {"type": "rate_limit_error"}})
_SERVER = (500, {"type": "error", "error": {"type": "api_error"}})
_OK = (200, None)


@pytest.fixture(autouse=True)
def _limit_admits(monkeypatch: pytest.MonkeyPatch) -> None:
    """The spend limit has its own tests; here every call is within it, on the request's keys."""
    monkeypatch.setattr(ClaudeCreditGuard, "run", lambda *args: args[2]())
    monkeypatch.setattr(
        ClaudeCreditGuard, "on_declared_accounts", lambda *args: args[1]
    )


class Api:
    """Answers each POST from a script keyed by the slot whose key was sent."""

    def __init__(self, script: dict[int, list[tuple[int, Any]]]) -> None:
        self.script = {slot: list(replies) for slot, replies in script.items()}
        self.sent: list[int] = []

    def post(
        self, *, endpoint_url: str, extra_headers: dict[str, str], **_: Any
    ) -> transport.ModelTransportResponse:
        key = extra_headers["x-api-key"]
        slot = next(n for n, ref in enumerate(_REFS, 1) if _VALUES[ref] == key)
        self.sent.append(slot)
        status, body = self.script[slot].pop(0)
        if status != 200:
            raise httpx.HTTPStatusError(
                f"{status}",
                request=httpx.Request("POST", endpoint_url),
                response=httpx.Response(status, text=json.dumps(body)),
            )
        return transport.ModelTransportResponse(
            status_code=200,
            json_body={
                "model": _MODEL,
                "content": [{"type": "text", "text": "answered"}],
                "stop_reason": "end_turn",
                "usage": {"input_tokens": 1000, "output_tokens": 500},
            },
            latency_ms=9,
        )


def _install(
    monkeypatch: pytest.MonkeyPatch, script: dict[int, list[tuple[int, Any]]]
) -> Api:
    api = Api(script)
    monkeypatch.setattr(transport, "post_chat_completion", api.post)
    monkeypatch.setattr(effect, "_is_endpoint_healthy", lambda _: True)

    def resolve(ref: str | None, **_: Any) -> tuple[SecretStr, Any]:
        value = _VALUES.get(ref or "")
        if value is None:
            raise SecretResolutionError(f"no value for {ref}")
        return SecretStr(value), EnumSecretSource.LOCAL_STORE

    monkeypatch.setattr(effect, "resolve_api_key_with_source_loop_safe", resolve)
    return api


def _request(**over: Any) -> ModelLlmDelegationCallRequest:
    fields: dict[str, Any] = {
        "request_id": "r1",
        "correlation_id": "c1",
        "causation_id": "c1",
        "model_id": _MODEL,
        "endpoint_ref": _URL,
        "prompt": "say answered",
        "prompt_hash": "h",
        "task_type": "reasoning",
        "timeout_seconds": 30.0,
        "model_tier": "claude",
        "provider": "claude-api-fable",
        "credential_refs": _REFS,
        "temperature": 1.0,
        "inference_protocol": "anthropic_messages",
    }
    fields.update(over)
    return ModelLlmDelegationCallRequest(**fields)


def _call(request: ModelLlmDelegationCallRequest) -> Any:
    return effect.HandlerLlmDelegationCall()(request)


def _tried(result: Any) -> list[tuple[int, str]]:
    return [(a.slot, a.outcome) for a in result.credential_slots_tried]


@pytest.mark.parametrize("refusal", [_CREDIT, _BAD_KEY, _FORBIDDEN])
def test_claude_api_key_failover_refusal_moves_to_slot_2(
    monkeypatch: pytest.MonkeyPatch, refusal: tuple[int, Any]
) -> None:
    api = _install(monkeypatch, {1: [refusal], 2: [_OK]})
    result = _call(_request())
    assert result.success, result.error_message
    assert api.sent == [1, 2]
    assert result.credential_slot == 2
    assert result.served_model_id == _MODEL
    assert result.actual_cost_usd > 0
    assert _tried(result) == [(1, "refused"), (2, "answered")]


def test_claude_api_key_failover_receipt_never_carries_a_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install(monkeypatch, {1: [_CREDIT], 2: [_OK]})
    result = _call(_request())
    dumped = result.model_dump_json()
    for value in _VALUES.values():
        assert value not in dumped


def test_claude_api_key_failover_first_key_answers_without_failover(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api = _install(monkeypatch, {1: [_OK]})
    result = _call(_request())
    assert result.success
    assert api.sent == [1]
    assert result.credential_slot == 1


def test_claude_api_key_failover_a_throttle_retries_the_same_key_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api = _install(monkeypatch, {1: [_THROTTLE, _OK]})
    result = _call(_request())
    assert result.success
    assert api.sent == [1, 1]
    assert result.credential_slot == 1
    assert _tried(result) == [(1, "rate_limited"), (1, "answered")]


def test_claude_api_key_failover_a_second_throttle_moves_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api = _install(monkeypatch, {1: [_THROTTLE, _THROTTLE], 2: [_OK]})
    result = _call(_request())
    assert result.success
    assert api.sent == [1, 1, 2]
    assert result.credential_slot == 2


def test_claude_api_key_failover_a_server_error_does_not_change_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api = _install(monkeypatch, {1: [_SERVER]})
    result = _call(_request())
    assert not result.success
    assert api.sent == [1]
    assert result.failure_class is not EnumDelegationFailureClass.CREDENTIALS_EXHAUSTED


def test_claude_api_key_failover_an_absent_key_is_skipped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api = _install(monkeypatch, {2: [_OK]})
    result = _call(
        _request(credential_refs=("llm.anthropic.api_key_unset", *_REFS[1:]))
    )
    assert result.success
    assert api.sent == [2]
    assert result.credential_slot == 1 + 1
    assert _tried(result)[0] == (1, "absent")


def test_claude_api_credentials_exhausted_when_every_key_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api = _install(monkeypatch, {1: [_CREDIT], 2: [_BAD_KEY], 3: [_FORBIDDEN]})
    result = _call(_request())
    assert not result.success
    assert result.failure_class is EnumDelegationFailureClass.CREDENTIALS_EXHAUSTED
    assert api.sent == [1, 2, 3]  # no retry loop: one pass, each slot once
    assert _tried(result) == [(1, "refused"), (2, "refused"), (3, "refused")]
    for value in _VALUES.values():
        assert value not in result.model_dump_json()


def test_claude_api_credentials_exhausted_throttle_costs_one_retry_per_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api = _install(
        monkeypatch, {1: [_THROTTLE, _THROTTLE], 2: [_CREDIT], 3: [_BAD_KEY]}
    )
    result = _call(_request())
    assert result.failure_class is EnumDelegationFailureClass.CREDENTIALS_EXHAUSTED
    assert api.sent == [1, 1, 2, 3]


def test_claude_api_key_failover_declared_backends_resolve_from_the_overlay(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The three declared backends resolve by pin with ordered store key names."""
    import yaml

    from omnimarket.handlers.routing.delegation_backend_resolution import (
        resolve_delegation_backend,
    )

    keys = [
        {"key_ref": f"llm.anthropic.api_key_{n}", "workspace_id": f"wrkspc_{n}"}
        for n in (1, 2, 3, 4)
    ]
    models = {
        "claude-api-fable": "claude-fable-5-2",
        "claude-api-opus": "claude-opus-5-5",
        "claude-api-sonnet": "claude-sonnet-5-5",
    }
    document = {
        "schema_version": "delegation_routing_overlay.v1",
        "claude_api": {
            "backends": [
                {
                    "backend_id": backend_id,
                    "model_name": model,
                    "endpoint_url": _URL,
                    "tier": "frontier_api",
                    "timeout_ms": 600000,
                    "max_tokens": 64000,
                    "capabilities": ["reasoning"],
                    "keys": keys,
                }
                for backend_id, model in models.items()
            ]
        },
    }
    path = tmp_path / "routing_overlay.yaml"
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    monkeypatch.setenv("DELEGATION_ROUTING_OVERLAY_PATH", str(path))
    for backend_id, model in models.items():
        resolved = resolve_delegation_backend(
            "reasoning",
            backend_id=backend_id,
            overlay_path=tmp_path / "no_bifrost_overlay.yaml",
        )
        assert resolved.model_id == model
        assert resolved.inference_protocol == "anthropic_messages"
        assert resolved.credential_refs == tuple(k["key_ref"] for k in keys)
        assert resolved.credential_workspace_ids["llm.anthropic.api_key_2"] == (
            "wrkspc_2"
        )


def _recorded(name: str) -> tuple[int, Any]:
    path = (
        Path(__file__).parent
        / "fixtures"
        / "claude_api_refusals"
        / "anthropic_messages_refusals_omn27099.json"
    )
    case = json.loads(path.read_text())[name]
    return case["status"], case["body"]


def test_claude_api_key_failover_recorded_credit_refusal_moves_to_slot_2(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api = _install(monkeypatch, {1: [_recorded("credit_400")], 2: [_OK]})
    result = _call(_request())
    assert result.success, result.error_message
    assert api.sent == [1, 2]
    assert result.credential_slot == 2
    assert _tried(result) == [(1, "refused"), (2, "answered")]


def test_claude_api_key_failover_recorded_throttle_retries_once_then_moves_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    throttle = _recorded("rate_limit_429")
    api = _install(monkeypatch, {1: [throttle, throttle], 2: [_OK]})
    result = _call(_request())
    assert result.success, result.error_message
    assert api.sent == [1, 1, 2]
    assert result.credential_slot == 2


def test_claude_api_credentials_exhausted_on_recorded_refusals(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api = _install(
        monkeypatch,
        {
            1: [_recorded("credit_400")],
            2: [_recorded("auth_401")],
            3: [_recorded("credit_400")],
        },
    )
    result = _call(_request())
    assert result.failure_class is EnumDelegationFailureClass.CREDENTIALS_EXHAUSTED
    assert api.sent == [1, 2, 3]
