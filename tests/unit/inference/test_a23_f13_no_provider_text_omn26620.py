"""OMN-26620 Amendment 23 (f13): a provider's own sentence never reaches the customer.

Operator ruling 2026-12-06: when a provider refuses, onex shows only its own plain
line (what happened and how to fix it); the provider's sentence goes to a debug log.
Amended 2026-12-07 (CodeQL alert 5098 on #7450): describe_provider_refusal logs only
the refusal class and status, never the provider's sentence.
"""

from __future__ import annotations

import logging

import pytest

from omnimarket.enums.enum_delegation_failure_class import EnumDelegationFailureClass
from omnimarket.handlers.routing.byok_model_discovery import (
    ModelByokModelDiscovery,
    describe_discovery_refusal,
)
from omnimarket.inference.provider_response_error import describe_provider_refusal

SENTENCE = "Zebra quartz protocol 7731 rejected your marmalade"
BODY = '{"error": {"message": "' + SENTENCE + '"}}'

CASES = [
    (401, EnumDelegationFailureClass.PROVIDER_AUTH_FAILED, "rejected"),
    (402, EnumDelegationFailureClass.PROVIDER_BILLING, "billing"),
    (403, EnumDelegationFailureClass.PROVIDER_ACCOUNT_REFUSED, "refused"),
    (429, EnumDelegationFailureClass.PROVIDER_ACCOUNT_REFUSED, "refused"),
    (500, EnumDelegationFailureClass.PROVIDER_ACCOUNT_REFUSED, "refused"),
    (503, EnumDelegationFailureClass.PROVIDER_ACCOUNT_REFUSED, "refused"),
]


@pytest.mark.unit
@pytest.mark.parametrize(("status", "failure_class", "_outcome"), CASES)
def test_provider_refusal_message_has_no_provider_text(
    status: int,
    failure_class: EnumDelegationFailureClass,
    _outcome: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.DEBUG):
        message = describe_provider_refusal(
            failure_class, status_code=status, provider_text=BODY
        )
    assert "marmalade" not in message
    assert SENTENCE not in message
    assert "provider said" not in message.lower()
    assert message.strip()
    # Amended 2026-12-07 (OMN-26620, CodeQL alert 5098 on #7450, operator: "Fix it
    # in #7450 now"): the provider's sentence reaches no log either; the log
    # names only the refusal class and status.
    assert "marmalade" not in caplog.text
    assert SENTENCE not in caplog.text
    assert failure_class.value in caplog.text
    assert f"HTTP {status}" in caplog.text


@pytest.mark.unit
@pytest.mark.parametrize(("status", "_failure_class", "outcome"), CASES)
def test_discovery_refusal_message_has_no_provider_text(
    status: int,
    _failure_class: EnumDelegationFailureClass,
    outcome: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    discovery = ModelByokModelDiscovery(
        provider="openai",
        plan="byok",
        outcome=outcome,
        http_status=status,
        provider_message=SENTENCE,
    )
    with caplog.at_level(logging.DEBUG):
        message = describe_discovery_refusal(discovery)
    assert message is not None
    assert "marmalade" not in message
    assert "provider said" not in message.lower()
    assert SENTENCE in caplog.text
