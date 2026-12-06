# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23, item 5 (AC117): provider refusals by documented code.

Failure modes this file catches:
* a 429 that is billing (no credit, a spend cap) is retried or read as a
  throttle; a 429 that is a plain rate limit is read as billing;
* a 403 that is a billing, moderation, subscription or suspension answer is told
  to the customer as "your key is bad";
* ``x-should-retry: false`` is ignored and the same backend is asked again;
* Gemini's per-minute 429 disables the model for an hour, or its daily 429 only
  cools it for a minute.

Docs read 2026-12-06 (each row below cites the page it comes from):
* OpenAI  https://developers.openai.com/api/docs/guides/error-codes
* Anthropic  https://platform.claude.com/docs/en/api/rate-limits and /errors
* Z.AI  https://docs.z.ai/api-reference/api-code
* Reflection  https://developers.reflection.ai/authentication.md and /errors.md
* OpenRouter  https://openrouter.ai/docs/api-reference/errors
* OpenCode Go  https://opencode.ai/docs/console/go
* Hopscotch  https://docs.hopscotchlabs.ai/api-reference/models/list-models.md
* Gemini  https://aistudio.google.com/docs/api-errors
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import pytest

from omnimarket.enums.enum_delegation_failure_class import EnumDelegationFailureClass

pytestmark = pytest.mark.unit

BILLING = EnumDelegationFailureClass.PROVIDER_BILLING
REFUSED = EnumDelegationFailureClass.PROVIDER_ACCOUNT_REFUSED
AUTH = EnumDelegationFailureClass.PROVIDER_AUTH_FAILED
RATE = EnumDelegationFailureClass.RATE_LIMITED


def _body(code: Any = None, message: str = "x", **error: Any) -> str:
    err: dict[str, Any] = {"message": message, **error}
    if code is not None:
        err["code"] = code
    return json.dumps({"error": err})


# (case id, status, body text, class, kind, docs url)
CASES: list[tuple[str, int, str, EnumDelegationFailureClass, str]] = [
    # OpenAI error-codes page: billing and spend-limit codes, never retried.
    ("openai credit", 429, _body("credit_balance_exhausted"), BILLING, "billing"),
    (
        "openai org spend",
        429,
        _body("organization_spend_limit_exceeded"),
        BILLING,
        "billing",
    ),
    (
        "openai project spend",
        429,
        _body("project_spend_limit_exceeded"),
        BILLING,
        "billing",
    ),
    (
        "openai key spend",
        429,
        _body("api_key_spend_limit_exceeded"),
        BILLING,
        "billing",
    ),
    # The page says billing errors "can still" carry error.type insufficient_quota.
    (
        "openai insufficient_quota type",
        429,
        _body("x", type="insufficient_quota"),
        BILLING,
        "billing",
    ),
    # Controls: the same page's two rate-limit rows stay a throttle.
    (
        "openai rate",
        429,
        _body(None, "Rate limit reached for requests"),
        RATE,
        "rate_limit",
    ),
    (
        "openai slow down",
        429,
        _body("slow_down", type="rate_limit_error"),
        RATE,
        "rate_limit",
    ),
    # Anthropic rate-limits page: spend cap 429 carries details.error_code.
    (
        "anthropic spend cap",
        429,
        _body(
            None,
            "You have reached your API usage limits",
            type="rate_limit_error",
            details={"error_code": "enforced_spend_limit_reached"},
        ),
        BILLING,
        "billing",
    ),
    # Same page: a ramp limit is a rate limit with retry-after, NOT billing.
    (
        "anthropic ramp",
        429,
        _body(
            None,
            "ramp",
            type="rate_limit_error",
            details={"error_code": "ramp_limit_exceeded"},
        ),
        RATE,
        "rate_limit",
    ),
    # Same page: a limit the customer set answers 400 invalid_request_error.
    (
        "anthropic own limit",
        400,
        _body(
            None,
            "You have reached your specified API usage limits. You will regain "
            "access on 2026-12-01 at 00:00 UTC.",
            type="invalid_request_error",
        ),
        BILLING,
        "billing",
    ),
    (
        "anthropic own workspace limit",
        400,
        _body(None, "You have reached your specified workspace API usage limits."),
        BILLING,
        "billing",
    ),
    # Z.AI api-code page: 1113 arrives as HTTP 429 and means no balance.
    (
        "zai 1113",
        429,
        _body("1113", "Insufficient balance or no resource package. Please recharge."),
        BILLING,
        "billing",
    ),
    (
        "zai 1302 rate",
        429,
        _body("1302", "Rate limit reached for requests"),
        RATE,
        "rate_limit",
    ),
    # Reflection errors page.
    ("reflection payment", 403, _body("payment_method_required"), BILLING, "billing"),
    ("reflection prepaid", 402, _body("prepaid_balance_exhausted"), BILLING, "billing"),
    (
        "reflection suspended",
        403,
        _body("billing_access_suspended"),
        REFUSED,
        "suspended",
    ),
    ("reflection restricted", 403, _body("account_restricted"), REFUSED, "suspended"),
    (
        "reflection onboarding",
        403,
        _body("onboarding_pending"),
        REFUSED,
        "subscription",
    ),
    ("reflection plan", 403, _body("plan_access_denied"), REFUSED, "subscription"),
    ("reflection daily", 429, _body("daily_allowance_exhausted"), RATE, "daily_quota"),
    ("reflection bad key", 401, _body("invalid_api_key"), AUTH, "bad_key"),
    # OpenRouter errors page: 403 is moderation or a guardrail, not a bad key.
    (
        "openrouter moderation",
        403,
        _body(
            403,
            "Input flagged",
            metadata={
                "reasons": ["violence"],
                "flagged_input": "...",
                "provider_name": "p",
                "model_slug": "m",
            },
        ),
        REFUSED,
        "moderation",
    ),
    (
        "openrouter guardrail",
        403,
        _body(
            403,
            "Request blocked: prompt injection patterns detected",
            metadata={"patterns": ["x"]},
        ),
        REFUSED,
        "moderation",
    ),
    # OpenCode Go docs: HTTP 403 EntitlementError "OpenCode Go subscription required."
    (
        "opencode go subscription",
        403,
        _body(None, "OpenCode Go subscription required.", type="EntitlementError"),
        REFUSED,
        "subscription",
    ),
    # Hopscotch list-models page: 403 permission_error account_suspended.
    (
        "hopscotch suspended",
        403,
        _body(
            "account_suspended",
            "This account is suspended, so it cannot send requests.",
            type="permission_error",
        ),
        REFUSED,
        "suspended",
    ),
    # A 403 that names nothing documented is still not "a bad key".
    ("unnamed 403", 403, _body(None, "Forbidden"), REFUSED, "refused"),
    # A documented invalid-key text on a 403 or 400 is a bad key.
    (
        "403 invalid key text",
        403,
        _body(None, "Invalid API key provided"),
        AUTH,
        "bad_key",
    ),
    (
        "google 400 key",
        400,
        _body(None, "API key not valid. Please pass a valid API key."),
        AUTH,
        "bad_key",
    ),
    # Gemini api-errors page: error.code is a snake_case string.
    ("gemini per minute", 429, _body("rate_limit_exceeded"), RATE, "rate_limit"),
    ("gemini daily", 429, _body("quota_exceeded"), RATE, "daily_quota"),
]


@pytest.mark.parametrize(
    ("case", "status", "text", "klass", "kind"), CASES, ids=[c[0] for c in CASES]
)
def test_refusals_are_classified_by_the_documented_code(
    case: str, status: int, text: str, klass: EnumDelegationFailureClass, kind: str
) -> None:
    from omnimarket.inference.provider_response_error import (
        failure_class_for_status,
        provider_refusal_kind,
    )

    assert provider_refusal_kind(status, text) == kind, case
    assert failure_class_for_status(status, text) is klass, case


def test_a_billing_word_on_a_429_that_names_no_code_stays_a_throttle() -> None:
    """Google's free-tier 429 says "check your plan and billing details" (OMN-20157)."""
    from omnimarket.inference.provider_response_error import failure_class_for_status

    text = _body(
        None,
        "You exceeded your current quota, please check your plan and billing details.",
    )
    assert failure_class_for_status(429, text) is RATE


def test_the_customer_text_for_a_refusal_names_what_to_do_and_is_not_a_bad_key() -> (
    None
):
    from omnimarket.inference.provider_response_error import describe_provider_refusal

    wants = {
        "suspended": ("suspended", "Contact"),
        "subscription": ("plan", "subscri"),
        "moderation": ("content",),
    }
    for kind, words in wants.items():
        klass = REFUSED
        text = describe_provider_refusal(
            klass, status_code=403, provider_text=None, model_id="m", kind=kind
        )
        assert "Replace it with one the provider accepts" not in text, kind
        assert any(w.lower() in text.lower() for w in words), (kind, text)
    billing = describe_provider_refusal(
        BILLING, status_code=429, provider_text=None, model_id="m", kind="billing"
    )
    assert "credit" in billing.lower()


@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        ({"x-should-retry": "false"}, True),
        ({"X-Should-Retry": "False"}, True),
        ({"x-should-retry": "true"}, False),
        ({}, False),
        (None, False),
    ],
)
def test_x_should_retry_false_is_read(
    headers: dict[str, str] | None, expected: bool
) -> None:
    """Anthropic /errors#retries and Reflection /errors.md: do not retry on false."""
    from omnimarket.inference.provider_response_error import provider_said_do_not_retry

    assert provider_said_do_not_retry(headers) is expected


def test_same_backend_retry_is_not_made_when_the_provider_said_do_not_retry() -> None:
    from types import SimpleNamespace

    from omnimarket.handlers.hosted_model_retry import next_customer_retry

    decision = SimpleNamespace(
        cost_tier="customer",
        selected_backend_ref="byok-x",
        model_candidates=("a", "b"),
        selected_model="a",
        model_copy=lambda update: update,
    )
    workflow = SimpleNamespace(
        customer_route_retry_count=0,
        customer_route_retry_backend_ref=None,
        current_tier_name=None,
        request=object(),
        routing_decision=decision,
    )
    from omnimarket.handlers import hosted_model_retry as mod

    workflow.current_tier_name = mod.TENANT_OVERLAY_TIER_NAME
    kwargs: dict[str, Any] = {
        "max_retries_for": lambda _b: 2,
        "is_blocked": lambda _m: False,
    }
    # Control: without the provider's instruction the next model is tried.
    assert next_customer_retry(workflow, **kwargs) == {"selected_model": "b"}
    assert (
        next_customer_retry(workflow, provider_said_do_not_retry=True, **kwargs) is None
    )


def _gemini_verdict(body: dict[str, Any]) -> Any:
    from omnimarket.inference.provider_quota_policy import classify_quota_response

    return classify_quota_response(
        status_code=429,
        endpoint_url="https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
        body=body,
        now=datetime(2026, 12, 6, 12, 0, tzinfo=UTC),
        headers={},
    )


def test_gemini_per_minute_429_is_a_short_wait_not_an_hour() -> None:
    verdict = _gemini_verdict(
        {
            "error": {
                "code": "rate_limit_exceeded",
                "status": "RESOURCE_EXHAUSTED",
                "message": "slow down",
            }
        }
    )
    wait = (
        verdict.disabled_until - datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
    ).total_seconds()
    assert 0 < wait <= 120, wait


def test_gemini_daily_quota_429_blocks_until_the_reset() -> None:
    verdict = _gemini_verdict(
        {
            "error": {
                "code": "quota_exceeded",
                "status": "RESOURCE_EXHAUSTED",
                "message": "daily quota",
            }
        }
    )
    wait = (
        verdict.disabled_until - datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
    ).total_seconds()
    # The daily rule's own fallback (a day, until the provider's reset), not the
    # older RESOURCE_EXHAUSTED rule's hour.
    assert wait == 86400, wait
