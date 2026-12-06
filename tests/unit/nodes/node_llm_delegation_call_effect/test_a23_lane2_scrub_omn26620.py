# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23, item 10 (AC122): the call path appends no key.

Failure mode: the HTTP-status branch appends the provider's body, up to 2000
characters, to the failure message raw. A provider that echoes the key it was
sent (many do, in "Incorrect API key provided: ...") puts the customer's key in
the receipt, the bus event and the onex CLI output.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

import httpx
import pytest

from omnimarket.nodes.node_llm_delegation_call_effect.handlers import transport
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_llm_delegation_call import (
    HandlerLlmDelegationCall,
)
from tests.unit.nodes.node_llm_delegation_call_effect.test_handler_llm_delegation_call import (
    _HANDLER_MODULE,
    _clear_secret_store_cache,
    _make_request,
    _patch_post,
    _register_local_secret,
)

pytestmark = pytest.mark.unit

KEY = "plainwordkey-9f8e7d6c5b4a-echoed"  # no shape a pattern knows
REF = "llm.testprovider.api_key"


def _fail_with(monkeypatch: pytest.MonkeyPatch, status: int, body: str) -> Any:
    _clear_secret_store_cache(monkeypatch)
    _register_local_secret(REF, KEY)
    response = httpx.Response(
        status,
        request=httpx.Request("POST", "https://example.test/v1/chat/completions"),
        text=body,
    )
    error = httpx.HTTPStatusError(
        f"Client error '{status}' for url 'https://example.test'",
        request=response.request,
        response=response,
    )
    _patch_post(monkeypatch, side_effect=error)
    with patch(f"{_HANDLER_MODULE}._is_endpoint_healthy", return_value=True):
        return HandlerLlmDelegationCall()(_make_request(secret_ref=REF))


@pytest.mark.parametrize(
    ("status", "case"),
    [(500, "plain failure"), (403, "typed account refusal"), (429, "billing refusal")],
)
def test_the_failure_message_never_carries_the_key(
    monkeypatch: pytest.MonkeyPatch, status: int, case: str
) -> None:
    code = "credit_balance_exhausted" if status == 429 else "x"
    body = f'{{"error": {{"code": "{code}", "message": "Incorrect key {KEY} given"}}}}'
    result = _fail_with(monkeypatch, status, body)
    assert result.success is False, case
    assert KEY not in result.error_message, case
    assert KEY not in result.model_dump_json(), case
    # Amended 2026-12-06 (OMN-26620 Amendment 23, operator ruling 2026-12-06): onex shows only its own plain line.
    if (
        status != 500
    ):  # typed refusals: onex's plain line only; the 5xx text is the machine channel
        assert "Incorrect key" not in result.error_message, case
    assert result.error_message.strip(), (
        case
    )  # onex's own plain line still tells what happened


def test_the_provider_said_do_not_retry_header_reaches_the_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Item 5 through the real call path: ``x-should-retry: false`` is marked."""
    from omnimarket.inference.provider_response_error import NO_RETRY_MARKER

    _clear_secret_store_cache(monkeypatch)
    for status, body in (
        (500, "oops"),
        (429, '{"error": {"code": "daily_allowance_exhausted", "message": "m"}}'),
        (403, '{"error": {"code": "payment_method_required", "message": "m"}}'),
    ):
        response = httpx.Response(
            status,
            request=httpx.Request("POST", "https://example.test/v1/chat/completions"),
            headers={"x-should-retry": "false"},
            text=body,
        )
        error = httpx.HTTPStatusError("x", request=response.request, response=response)
        _patch_post(monkeypatch, side_effect=error)
        with patch(f"{_HANDLER_MODULE}._is_endpoint_healthy", return_value=True):
            result = HandlerLlmDelegationCall()(_make_request())
        assert NO_RETRY_MARKER in result.error_message, status

    # Control: the same answer without the header carries no marker.
    response = httpx.Response(
        500,
        request=httpx.Request("POST", "https://example.test/v1/chat/completions"),
        text="oops",
    )
    _patch_post(
        monkeypatch,
        side_effect=httpx.HTTPStatusError(
            "x", request=response.request, response=response
        ),
    )
    with patch(f"{_HANDLER_MODULE}._is_endpoint_healthy", return_value=True):
        result = HandlerLlmDelegationCall()(_make_request())
    assert NO_RETRY_MARKER not in result.error_message


def test_billing_429_and_account_403_get_their_own_classes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Item 5 through the real call path (the old code said RATE_LIMITED / AUTH)."""
    from omnimarket.enums.enum_delegation_failure_class import (
        EnumDelegationFailureClass as C,
    )

    _clear_secret_store_cache(monkeypatch)
    cases = [
        (429, '{"error": {"code": "credit_balance_exhausted"}}', C.PROVIDER_BILLING),
        (429, '{"error": {"code": "slow_down"}}', C.RATE_LIMITED),
        (403, '{"error": {"code": "account_suspended"}}', C.PROVIDER_ACCOUNT_REFUSED),
        (
            403,
            '{"error": {"message": "Invalid API key provided"}}',
            C.PROVIDER_AUTH_FAILED,
        ),
    ]
    seen = []
    for status, body, _want in cases:
        response = httpx.Response(
            status,
            request=httpx.Request("POST", "https://example.test/v1/chat/completions"),
            text=body,
        )
        _patch_post(
            monkeypatch,
            side_effect=httpx.HTTPStatusError(
                "x", request=response.request, response=response
            ),
        )
        with patch(f"{_HANDLER_MODULE}._is_endpoint_healthy", return_value=True):
            seen.append(HandlerLlmDelegationCall()(_make_request()).failure_class)
    assert seen == [want for _s, _b, want in cases]


_ = transport  # the patched seam, imported so a rename breaks this file loudly
