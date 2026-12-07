# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23, fixer f7: refusals the first pass still misread.

Failure modes, one block each:

* item 2 (AC117): a Gemini per-minute 429 from the OpenAI-compatible endpoint
  (numeric ``code: 429``, ``status: RESOURCE_EXHAUSTED``) that states no delay
  in its message, or only ``RetryInfo.retryDelay`` / ``Retry-After``, blocked the
  model for an hour. A per-minute limit cools down for the stated delay, else
  about a minute; only a daily quota (a ``PerDay`` quotaId) blocks until reset.
* item 3: Google's 403 "Your API key was reported as leaked. Please use another
  API key." (aistudio.google.com/docs/troubleshooting, read 2026-12-06) was read
  as an account refusal and the customer was told "The key is not bad".
* item 4: OpenAI's ``organization_usage_limit_exceeded`` (429) was read as a
  throttle and retried; OpenAI's error-codes page says "Retrying billing,
  spend, or quota errors won't restore API access."
* item 5: a Google ``AQ.`` key with an inner ``.`` or a short body survived the
  shape scrubber when the stored key was not passed.

No network: every call is a pure classifier or an injected ``get``.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest

from omnimarket.enums.enum_delegation_failure_class import (
    EnumDelegationFailureClass,
)
from omnimarket.handlers.routing.byok_model_listing import list_byok_models
from omnimarket.inference.provider_quota_policy import (
    EnumQuotaDisposition,
    classify_quota_response,
)
from omnimarket.inference.provider_response_error import (
    describe_provider_refusal,
    failure_class_for_status,
    provider_refusal_kind,
    scrub_secrets,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
GEM = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
_QUOTA_FAILURE = "type.googleapis.com/google.rpc.QuotaFailure"
_RETRY_INFO = "type.googleapis.com/google.rpc.RetryInfo"


def _gemini_429(
    *,
    message: str = "Resource has been exhausted (e.g. check quota).",
    quota_id: str | None = None,
    retry_delay: str | None = None,
) -> dict[str, Any]:
    details: list[dict[str, Any]] = []
    if quota_id is not None:
        details.append(
            {
                "@type": _QUOTA_FAILURE,
                "violations": [
                    {
                        "quotaMetric": "generativelanguage.googleapis.com/"
                        "generate_content_free_tier_requests",
                        "quotaId": quota_id,
                    }
                ],
            }
        )
    if retry_delay is not None:
        details.append({"@type": _RETRY_INFO, "retryDelay": retry_delay})
    error: dict[str, Any] = {
        "code": 429,
        "status": "RESOURCE_EXHAUSTED",
        "message": message,
    }
    if details:
        error["details"] = details
    return {"error": error}


def _wait(
    body: dict[str, Any], headers: dict[str, str] | None = None
) -> tuple[EnumQuotaDisposition, float | None]:
    v = classify_quota_response(
        status_code=429, endpoint_url=GEM, body=body, now=NOW, headers=headers or {}
    )
    assert v is not None
    wait = (v.disabled_until - NOW).total_seconds() if v.disabled_until else None
    return v.disposition, wait


# ---------------------------------------------------------------- item 2


def test_per_minute_429_with_only_retry_info_waits_the_stated_delay() -> None:
    body = _gemini_429(
        quota_id="GenerateRequestsPerMinutePerProjectPerModel-FreeTier",
        retry_delay="37s",
    )
    assert _wait(body) == (EnumQuotaDisposition.COOLDOWN, 37.0)


def test_numeric_429_with_no_delay_cools_down_a_minute_not_an_hour() -> None:
    assert _wait(_gemini_429()) == (EnumQuotaDisposition.COOLDOWN, 60.0)


def test_per_minute_quota_id_with_no_delay_cools_down_a_minute() -> None:
    body = _gemini_429(quota_id="GenerateRequestsPerMinutePerProjectPerModel-FreeTier")
    assert _wait(body) == (EnumQuotaDisposition.COOLDOWN, 60.0)


def test_retry_after_header_is_read_on_a_numeric_429() -> None:
    assert _wait(_gemini_429(), {"Retry-After": "20"}) == (
        EnumQuotaDisposition.COOLDOWN,
        20.0,
    )


def test_the_live_observed_message_delay_still_wins() -> None:
    body = _gemini_429(
        message="You exceeded your current quota.\nPlease retry in 27.0s."
    )
    assert _wait(body)[1] == 27.0


def test_only_a_daily_quota_blocks_until_reset() -> None:
    body = _gemini_429(quota_id="GenerateRequestsPerDayPerProjectPerModel-FreeTier")
    disposition, wait = _wait(body)
    assert disposition is EnumQuotaDisposition.DISABLE_UNTIL_RESET
    assert wait is not None
    assert wait > 60.0


# ---------------------------------------------------------------- item 3

_LEAKED = json.dumps(
    {
        "error": {
            "code": 403,
            "status": "PERMISSION_DENIED",
            # aistudio.google.com/docs/troubleshooting, read 2026-12-06, verbatim.
            "message": "Your API key was reported as leaked. Please use another API key.",
        }
    }
)


def test_a_leaked_key_403_is_a_bad_key_not_an_account_refusal() -> None:
    assert provider_refusal_kind(403, _LEAKED) == "bad_key"
    assert failure_class_for_status(403, _LEAKED) is (
        EnumDelegationFailureClass.PROVIDER_AUTH_FAILED
    )


def test_a_leaked_key_is_never_told_the_key_is_not_bad() -> None:
    cls = failure_class_for_status(403, _LEAKED)
    assert cls is not None
    text = describe_provider_refusal(cls, status_code=403, provider_text=_LEAKED)
    assert "not bad" not in text


def test_a_blocked_key_403_is_a_bad_key() -> None:
    body = json.dumps(
        {
            "error": {
                "code": 403,
                "status": "PERMISSION_DENIED",
                "message": "Your API key has been blocked from calling the Gemini API.",
            }
        }
    )
    assert provider_refusal_kind(403, body) == "bad_key"


def test_positive_control_an_unexplained_403_is_still_an_account_refusal() -> None:
    body = json.dumps(
        {
            "error": {
                "code": 403,
                "status": "PERMISSION_DENIED",
                "message": "Method doesn't allow unregistered callers.",
            }
        }
    )
    assert provider_refusal_kind(403, body) == "refused"


# ---------------------------------------------------------------- item 4

_ORG_LIMIT = json.dumps(
    {
        "error": {
            "message": "Your organization reached its OpenAI-assigned usage limit.",
            "code": "organization_usage_limit_exceeded",
        }
    }
)


def test_openai_org_usage_limit_is_billing_not_a_throttle() -> None:
    assert provider_refusal_kind(429, _ORG_LIMIT) == "billing"
    assert failure_class_for_status(429, _ORG_LIMIT) is (
        EnumDelegationFailureClass.PROVIDER_BILLING
    )


def test_the_key_window_says_billing_not_inconclusive() -> None:
    def get(*a: Any, **k: Any) -> Any:
        req = httpx.Request("GET", "https://example.invalid/v1/models")
        resp = httpx.Response(429, request=req, text=_ORG_LIMIT)
        raise httpx.HTTPStatusError("429", request=req, response=resp)

    listing = list_byok_models("openai", "sk-" + "Z" * 40, get=get)
    assert listing.outcome == "billing"


# ---------------------------------------------------------------- item 5


@pytest.mark.parametrize(
    "key",
    ["AQ.Ab8RN6Lq9w.Zx3" + "k" * 30, "AQ." + "a" * 15, "AQ.Ab8RN6Lq9w12"],
)
def test_aq_keys_with_an_inner_dot_or_a_short_body_are_scrubbed(key: str) -> None:
    for ctx in (f"API key not valid: {key}", f"GET https://x/m?alt=json {key} end"):
        out = scrub_secrets(ctx)
        assert key not in out
        assert key[3:12] not in out


@pytest.mark.parametrize(
    "words",
    [
        "See the FAQ.section_on_billing for details.",
        "Answer AQ. Then go on.",
        "AQ.short",
    ],
)
def test_ordinary_words_are_not_cut(words: str) -> None:
    assert scrub_secrets(words) == words
