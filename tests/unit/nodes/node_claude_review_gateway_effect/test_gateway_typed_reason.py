# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The review gateway's 503 names why it refused, in a field a reader can check.

When every key behind the gateway is billed out the reply carries
``reason: credit_exhausted``; a non-key upstream failure carries
``reason: gateway_upstream_failed``. When the provider's API refuses the request
itself (an HTTP 4xx that is not about the key, a throttle or a timeout) the reply
carries ``reason: api_request_refused`` and the gateway logs one line. No test
reaches a provider: the key is a provider-free double or a recorded refusal.

The rendered voter error is the shape the voter's transport gives a 503 reply:
``[ONEX_CORE_205_SERVICE_UNAVAILABLE] Server error (503) from <target>`` followed by
`` :: response_body=<reply body>``. The anchored pattern below is spelled here, in this
repository, because the classifier lives in another repository's package and a test
that needs that package installed would be skipped where it is absent; the pattern is
the first entry of ``_UNAVAILABLE_ERRORS`` in that package's substitute handler.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from omnimarket.enums.enum_delegation_failure_class import EnumDelegationFailureClass
from omnimarket.enums.enum_secret_source import EnumSecretSource
from omnimarket.nodes.node_claude_review_gateway_effect.models.model_claude_review_gateway import (
    EnumReviewGatewayReason,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers import (
    handler_llm_delegation_call as effect,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers import transport

from .test_claude_review_gateway import (
    _PAYLOAD,
    FakeOutcome,
    _fail,
    _gateway,
    _ok,
    _row,
)

pytestmark = pytest.mark.unit

_TARGET = "claude-review-gateway"
_SUBSTITUTE_UNAVAILABLE = re.compile(
    r"\[ONEX_CORE_205_SERVICE_UNAVAILABLE\] Server error \((?:502|503|504)\) from "
)


def _rendered_voter_error(status: int, body: dict[str, Any]) -> str:
    """The error text the voter's transport builds from a gateway reply."""
    snippet = json.dumps(body, separators=(",", ":"))
    return (
        f"[ONEX_CORE_205_SERVICE_UNAVAILABLE] Server error ({status}) from {_TARGET}"
        f" :: response_body={snippet}"
    )


def _substitutable_failure(error: str) -> str | None:
    """The classification the substitute handler gives a failed voter's error."""
    return "was unavailable" if _SUBSTITUTE_UNAVAILABLE.match(error) else None


def _exhausted() -> tuple[int, dict[str, Any]]:
    gateway, _values, _call = _gateway(
        [_row("key-a")],
        [_fail(EnumDelegationFailureClass.PROVIDER_BILLING, "PROVIDER_BILLING")],
    )
    return asyncio.run(gateway.complete(_PAYLOAD))


def test_reason_values_are_exactly_the_declared_strings() -> None:
    assert {reason.value for reason in EnumReviewGatewayReason} == {
        "api_request_refused",
        "credit_exhausted",
        "gateway_upstream_failed",
    }


def test_every_key_billed_out_answers_503_with_reason_credit_exhausted() -> None:
    status, reply = _exhausted()
    assert status == 503
    assert reply["error"]["type"] == "gateway_keys_set_aside"
    assert reply["error"]["reason"] == "credit_exhausted"


def test_a_key_the_gateway_set_aside_earlier_still_reads_credit_exhausted() -> None:
    gateway, _values, _call = _gateway(
        [_row("key-a")],
        [_fail(EnumDelegationFailureClass.PROVIDER_BILLING, "PROVIDER_BILLING")],
    )
    asyncio.run(gateway.complete(_PAYLOAD))
    status, reply = asyncio.run(gateway.complete(_PAYLOAD))
    assert status == 503
    assert reply["error"]["reason"] == "credit_exhausted"


def test_a_non_key_upstream_failure_keeps_reason_gateway_upstream_failed() -> None:
    gateway, _values, _call = _gateway(
        [_row("key-a")], [_fail(EnumDelegationFailureClass.TIMEOUT)]
    )
    status, reply = asyncio.run(gateway.complete(_PAYLOAD))
    assert status == 503
    assert reply["error"]["type"] == "gateway_upstream_failed"
    assert reply["error"]["reason"] == "gateway_upstream_failed"


def test_no_other_refusal_claims_exhausted_credit() -> None:
    gateway, _values, _call = _gateway([], [_ok()])
    status, reply = asyncio.run(gateway.complete(_PAYLOAD))
    assert status == 503
    assert reply["error"]["type"] == "gateway_no_key"
    assert reply["error"].get("reason") != "credit_exhausted"


def test_the_rendered_error_of_the_new_body_is_classified_unavailable() -> None:
    status, reply = _exhausted()
    error = _rendered_voter_error(status, reply)
    assert _substitutable_failure(error) == "was unavailable"
    assert '"reason":"credit_exhausted"' in error


def test_reason_leads_the_error_object_so_a_truncated_snippet_keeps_it() -> None:
    _status, reply = _exhausted()
    assert list(reply["error"])[:2] == ["type", "reason"]


_PROVIDER_WORDS = "thinking.type disabled is not supported for this model"
_HANDLER_LOGGER = (
    "omnimarket.nodes.node_claude_review_gateway_effect.handlers."
    "handler_claude_review_gateway"
)


def _upstream(kind: EnumDelegationFailureClass, http_status: int | None) -> FakeOutcome:
    return FakeOutcome(
        success=False,
        failure_class=kind,
        error_message=_PROVIDER_WORDS,
        http_status=http_status,
    )


def _gateway_lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        record.getMessage()
        for record in caplog.records
        if record.name == _HANDLER_LOGGER
    ]


@pytest.mark.parametrize(
    ("kind", "http_status"),
    [
        (EnumDelegationFailureClass.MODEL_UNAVAILABLE, 400),
        (EnumDelegationFailureClass.PROVIDER_MODEL_NOT_FOUND, 404),
        (EnumDelegationFailureClass.CONTEXT_TOO_LARGE, 413),
    ],
)
def test_an_api_refusal_of_the_request_has_its_own_reason_and_log_line(
    caplog: pytest.LogCaptureFixture,
    kind: EnumDelegationFailureClass,
    http_status: int,
) -> None:
    gateway, _values, call = _gateway(
        [_row("key-a"), _row("key-b")], [_upstream(kind, http_status)]
    )
    with caplog.at_level(logging.WARNING, logger=_HANDLER_LOGGER):
        status, reply = asyncio.run(gateway.complete(_PAYLOAD))

    assert status == 503
    assert reply["error"]["type"] == "gateway_upstream_failed"
    assert reply["error"]["reason"] == "api_request_refused"
    # The request is at fault, so no second key is spent on it.
    assert len(call.calls) == 1
    [line] = _gateway_lines(caplog)
    assert f"status={http_status}" in line
    assert f"failure_class={kind.value}" in line
    assert f"model={call.calls[0].model_id}" in line
    assert "thinking=" in line
    # The provider's words can quote the request, so neither place repeats them.
    assert _PROVIDER_WORDS not in line
    assert _PROVIDER_WORDS not in json.dumps(reply)


@pytest.mark.parametrize(
    ("kind", "http_status"),
    [
        (EnumDelegationFailureClass.MODEL_UNAVAILABLE, 500),
        (EnumDelegationFailureClass.MODEL_UNAVAILABLE, 529),
        (EnumDelegationFailureClass.MODEL_UNAVAILABLE, 408),
        (EnumDelegationFailureClass.RATE_LIMITED, 429),
        (EnumDelegationFailureClass.TIMEOUT, None),
    ],
)
def test_a_failure_that_is_not_a_refusal_keeps_its_reason_and_logs_no_refusal(
    caplog: pytest.LogCaptureFixture,
    kind: EnumDelegationFailureClass,
    http_status: int | None,
) -> None:
    gateway, _values, _call = _gateway([_row("key-a")], [_upstream(kind, http_status)])
    with caplog.at_level(logging.WARNING, logger=_HANDLER_LOGGER):
        status, reply = asyncio.run(gateway.complete(_PAYLOAD))

    assert status == 503
    assert reply["error"]["reason"] == "gateway_upstream_failed"
    assert _gateway_lines(caplog) == []


def test_a_recorded_400_through_the_real_call_effect_reads_api_request_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The reason rests on the status the real effect reports, not on a double."""

    def refuse(*_args: Any, **_kwargs: Any) -> Any:
        request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
        body = {
            "type": "error",
            "error": {"type": "invalid_request_error", "message": _PROVIDER_WORDS},
        }
        response = httpx.Response(400, json=body, request=request)
        raise httpx.HTTPStatusError("400", request=request, response=response)

    monkeypatch.setattr(transport, "post_chat_completion", refuse)
    monkeypatch.setattr(effect, "_is_endpoint_healthy", lambda _: True)
    monkeypatch.setattr(
        effect,
        "resolve_api_key_with_source_loop_safe",
        lambda *_a, **_k: (SecretStr("synthetic-key"), EnumSecretSource.LOCAL_STORE),
    )
    gateway, _values, _call = _gateway([_row("key-a")], [])
    monkeypatch.setattr(gateway, "_call", effect.HandlerLlmDelegationCall())

    status, reply = asyncio.run(gateway.complete(_PAYLOAD))

    assert status == 503
    assert reply["error"]["reason"] == "api_request_refused"
