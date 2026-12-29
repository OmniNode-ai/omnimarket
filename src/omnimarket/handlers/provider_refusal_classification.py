# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What a provider refusal means, read from the codes its own docs name.

Moved out of ``omnimarket.inference.provider_response_error`` unchanged (OMN-26620).
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Mapping
from typing import Any

from omnimarket.enums.enum_delegation_failure_class import EnumDelegationFailureClass

_log = logging.getLogger("omnimarket.inference.provider_response_error")

#: Words a provider uses when it refuses on the account's money, read only on a
#: 400/403 (see :func:`failure_class_for_status`).
_BILLING_TEXT: re.Pattern[str] = re.compile(
    r"prepa(?:id|yment)|credits?\b.{0,40}\b(?:exhausted|depleted|empty|balance|"
    r"insufficient|remaining|run out)|insufficient\s+(?:balance|credits?|funds)|"
    r"out of credits|no credits|payment required|billing account|"
    r"billing (?:is not|to be|has been|not) (?:enabled|disabled|active)|"
    r"requires billing",
    re.IGNORECASE,
)

#: How a provider says the key itself is bad on a 400 (Google: "API key not
#: valid. Please pass a valid API key.", reason ``API_KEY_INVALID``).
_INVALID_KEY_TEXT: re.Pattern[str] = re.compile(
    r"api[ _-]?key[^.\n]{0,40}(?:not valid|invalid|expired)|"
    r"invalid[^.\n]{0,20}api[ _-]?key|api_key_invalid|pass a valid api key|"
    # OpenAI's documented bad-key sentence ("Incorrect API key provided").
    r"incorrect[^.\n]{0,20}api[ _-]?key|"
    # OMN-26620 Amendment 23, item 3 (fixer f7): Google's 403 PERMISSION_DENIED
    # for a leaked or blocked key (aistudio.google.com/docs/troubleshooting, read
    # 2026-12-06: "Your API key was reported as leaked. Please use another API
    # key."; "If your key is known to be leaked, you can no longer use that key
    # with the Gemini API."). The key itself is dead: a new key is the fix.
    r"reported as leaked|api[ _-]?key[^.\n]{0,40}\bblocked\b|api_key_service_blocked",
    re.IGNORECASE,
)

# OMN-26620 Amendment 23, item 5 (AC117): what a provider's refusal MEANS is read
# from the codes its own docs name, not from the status alone. A 429 is a
# throttle only when no billing code says otherwise, and a 403 is a bad key only
# when it carries an invalid-key text; otherwise it is about the account.
#
# Docs read 2026-12-06:
#   OpenAI     developers.openai.com/api/docs/guides/error-codes (429 billing codes
#              credit_balance_exhausted, organization/project/api_key
#              spend_limit_exceeded; error.type may still be insufficient_quota;
#              slow_down is a rate limit). The page does not list
#              billing_hard_limit_reached or call organization_usage_limit_exceeded
#              billing, so neither is read as billing here.
#   Anthropic  platform.claude.com/docs/en/api/rate-limits (429
#              error.details.error_code enforced_spend_limit_reached = spend cap;
#              ramp_limit_exceeded is a RATE limit with retry-after; a limit the
#              customer set answers 400 "You have reached your specified ... API
#              usage limits").
#   Z.AI       docs.z.ai/api-reference/api-code (1113 "Insufficient balance or no
#              resource package", sent as HTTP 429; 1302 is a rate limit).
#   Reflection developers.reflection.ai/errors.md (402 insufficient_credits,
#              prepaid_balance_exhausted; 403 payment_method_required,
#              billing_access_suspended, account_restricted, onboarding_pending,
#              organization_membership_required, plan_access_denied; 429
#              daily_allowance_exhausted).
#   OpenRouter openrouter.ai/docs/api-reference/errors (403 = moderation flag or
#              guardrail block, metadata reasons/flagged_input/patterns).
#   OpenCode Go opencode.ai/docs/console/go (403 EntitlementError "OpenCode Go
#              subscription required.").
#   Hopscotch  docs.hopscotchlabs.ai/api-reference/models/list-models.md (403
#              permission_error account_suspended).
#   Gemini     aistudio.google.com/docs/api-errors (error.code rate_limit_exceeded
#              is per minute or second; quota_exceeded is the daily quota).
_BILLING_CODES: frozenset[str] = frozenset(
    {
        "insufficient_quota",
        "credit_balance_exhausted",
        "organization_spend_limit_exceeded",
        "project_spend_limit_exceeded",
        "api_key_spend_limit_exceeded",
        "enforced_spend_limit_reached",
        "insufficient_credits",
        "prepaid_balance_exhausted",
        "payment_method_required",
        # OMN-26620 Amendment 23, item 4 (fixer f7): OpenAI's error-codes page
        # (developers.openai.com/api/docs/guides/error-codes, read 2026-12-06):
        # "Your organization reached its OpenAI-assigned usage limit." and
        # "Retrying billing, spend, or quota errors won't restore API access."
        "organization_usage_limit_exceeded",
        "1113",
    }
)
_SUSPENDED_CODES: frozenset[str] = frozenset(
    {"account_suspended", "billing_access_suspended", "account_restricted"}
)
_SUBSCRIPTION_CODES: frozenset[str] = frozenset(
    {
        "onboarding_pending",
        "organization_membership_required",
        "plan_access_denied",
        "entitlementerror",
    }
)
_DAILY_QUOTA_CODES: frozenset[str] = frozenset(
    {"quota_exceeded", "daily_allowance_exhausted"}
)
_MODERATION_METADATA_KEYS: frozenset[str] = frozenset(
    {"reasons", "flagged_input", "patterns"}
)
_OWN_LIMIT_TEXT: re.Pattern[str] = re.compile(
    r"you have reached your specified (?:workspace )?api usage limits",
    re.IGNORECASE,
)
_NO_BALANCE_TEXT: re.Pattern[str] = re.compile(
    r"insufficient balance or no resource package", re.IGNORECASE
)
_SUBSCRIPTION_TEXT: re.Pattern[str] = re.compile(
    r"subscription required|no active subscription", re.IGNORECASE
)
_MODERATION_TEXT: re.Pattern[str] = re.compile(
    r"moderation|guardrail|request blocked|content (?:policy|filter)", re.IGNORECASE
)
#: How a provider says that this key may not use this one model (OMN-28736). Read
#: 2026-12-29: OpenAI and Reflection ``model_not_found`` (OpenAI sends it with a 403 for
#: a project that has no access to the model), Z.AI 1211 "Unknown Model" (HTTP 400) and
#: 1311 "Your current subscription plan does not yet include access to" (HTTP 429), and
#: OpenRouter's 403 for a region. OpenCode documents a 403 for a model but no text for it.
_MODEL_NOT_OFFERED_CODES: frozenset[str] = frozenset(
    {"model_not_found", "1211", "1311"}
)
_MODEL_NOT_OFFERED_TEXT: re.Pattern[str] = re.compile(
    r"this model is not available in your region", re.IGNORECASE
)
#: How a LiteLLM server says it, with a 403 and in older releases with a 401 (its
#: v1.115.1, litellm/proxy/_types.py and auth/model_access_denied.py, read 2026-12-30).
#: Its sentence also has "API key" and "invalid" in it, but the key is good.
_LITELLM_MODEL_DENIED_TYPES: frozenset[str] = frozenset(
    {
        "key_model_access_denied",
        "team_model_access_denied",
        "user_model_access_denied",
        "customer_model_access_denied",
        "org_model_access_denied",
        "project_model_access_denied",
        "agent_model_access_denied",
    }
)
_LITELLM_MODEL_DENIED_TEXT: re.Pattern[str] = re.compile(
    r"is not available for this api key, or the model name is invalid", re.IGNORECASE
)
#: How an error inside a 200 says that the key itself is refused, read in its type and
#: its message: the type of OpenRouter, of Anthropic and Reflection, or of OpenAI, or one
#: of the sentences above. A word such as "key" is not enough (OMN-28736).
REFUSED_KEY_IN_A_200: re.Pattern[str] = re.compile(
    rf"^(?:authentication|authentication_error|invalid_api_key) |{_INVALID_KEY_TEXT.pattern}",
    re.IGNORECASE,
)
#: Kinds told by the status with one of these codes or sentences. The first one counts.
_KIND_RULES: tuple[
    tuple[str, frozenset[int], frozenset[str], re.Pattern[str] | None], ...
] = (
    ("billing", frozenset({400, 403}), frozenset(), _BILLING_TEXT),
    ("billing", frozenset({400, 429}), frozenset(), _OWN_LIMIT_TEXT),
    ("billing", frozenset({429}), frozenset(), _NO_BALANCE_TEXT),
    (
        "not_offered",
        frozenset({400, 403, 429}),
        _MODEL_NOT_OFFERED_CODES,
        _MODEL_NOT_OFFERED_TEXT,
    ),
    (
        "not_offered",
        frozenset({401, 403}),
        _LITELLM_MODEL_DENIED_TYPES,
        _LITELLM_MODEL_DENIED_TEXT,
    ),
    ("suspended", frozenset({403}), _SUSPENDED_CODES, None),
    ("subscription", frozenset({403}), _SUBSCRIPTION_CODES, _SUBSCRIPTION_TEXT),
)
#: How a server says that a task is longer than its model takes (OMN-26620 AC208).
#: Read 2026-12-24 in the providers' docs (Anthropic, OpenAI, Z.AI), and in reports of
#: the answers of vLLM, llama.cpp, LM Studio, Ollama, OpenRouter and Google.
_TOO_LONG_CODES: frozenset[str] = frozenset(
    {
        "context_length_exceeded",
        "exceed_context_size_error",
        "request_too_large",
        "1261",
    }
)
_TOO_LONG_TEXT: re.Pattern[str] = re.compile(
    r"maximum context length|prompt (?:is )?too long|the available context size"
    r"|greater than the context length"
    r"|input token count[^.\n]{0,60}(?:exceeds|only supports)",
    re.IGNORECASE,
)
#: The window such a refusal names, and what it says was asked for the answer.
_WINDOW_TEXT: re.Pattern[str] = re.compile(
    r"maximum context length (?:is|of) (\d+)", re.IGNORECASE
)
_FOR_THE_ANSWER_TEXT: re.Pattern[str] = re.compile(
    r"(\d+) output tokens|(\d+) in the (?:completion|output)|is too large: (\d+)",
    re.IGNORECASE,
)
#: The failure class of each kind of refusal. The last four are about the ACCOUNT, not
#: the key: the provider accepted the key and still said no.
CLASS_OF_REFUSAL: dict[str, EnumDelegationFailureClass] = {
    "billing": EnumDelegationFailureClass.PROVIDER_BILLING,
    "rate_limit": EnumDelegationFailureClass.RATE_LIMITED,
    "daily_quota": EnumDelegationFailureClass.RATE_LIMITED,
    "bad_key": EnumDelegationFailureClass.PROVIDER_AUTH_FAILED,
    "too_long": EnumDelegationFailureClass.CONTEXT_TOO_LARGE,
    "not_offered": EnumDelegationFailureClass.PROVIDER_MODEL_NOT_FOUND,
    "moderation": EnumDelegationFailureClass.PROVIDER_ACCOUNT_REFUSED,
    "subscription": EnumDelegationFailureClass.PROVIDER_ACCOUNT_REFUSED,
    "suspended": EnumDelegationFailureClass.PROVIDER_ACCOUNT_REFUSED,
    "refused": EnumDelegationFailureClass.PROVIDER_ACCOUNT_REFUSED,
}


def _body_markers(text: str) -> tuple[set[str], set[str]]:
    """Lower-case codes and metadata keys a provider error body names.

    Reads ``error.code``, ``error.type``, ``error.status`` and
    ``error.details.error_code`` (Anthropic), and the keys of ``error.metadata``.
    A body that is not JSON names none.
    """
    markers: set[str] = set()
    metadata_keys: set[str] = set()
    try:
        body: Any = json.loads(text)
    except ValueError:
        return markers, metadata_keys
    if isinstance(body, list) and body:
        body = body[0]
    if not isinstance(body, Mapping):
        return markers, metadata_keys
    error = body.get("error")
    if not isinstance(error, Mapping):
        error = body
    for key in ("code", "type", "status"):
        value = error.get(key)
        if isinstance(value, str | int) and not isinstance(value, bool):
            markers.add(str(value).strip().lower())
    details = error.get("details")
    if isinstance(details, Mapping) and isinstance(details.get("error_code"), str):
        markers.add(details["error_code"].strip().lower())
    metadata = error.get("metadata")
    if isinstance(metadata, Mapping):
        metadata_keys = {str(k).lower() for k in metadata}
    return markers, metadata_keys


def says_too_long(text: str) -> bool:
    """Whether a server says that the task is longer than its model takes. Not when the
    answer alone would fill the window: such a model refuses the shortest task too."""
    if not (_body_markers(text)[0] & _TOO_LONG_CODES or _TOO_LONG_TEXT.search(text)):
        return False
    window, answer = _WINDOW_TEXT.search(text), _FOR_THE_ANSWER_TEXT.search(text)
    if window is None or answer is None:
        return True
    return int(answer[answer.lastindex or 0]) < int(window[1])


def provider_refusal_kind(
    status_code: int | None, detail: str | None = None
) -> str | None:
    """What a provider's refusal means, by the codes its own docs name.

    ``billing`` (no credit or a spend cap), ``moderation``, ``subscription``,
    ``suspended``, ``refused`` (a 403 that names none of those: about the
    account, not a bad key), ``bad_key`` (a 401 that gives no other reason, or a
    documented invalid-key text), ``rate_limit`` (a throttle worth a short wait),
    ``daily_quota`` (a 429 that lasts until the provider's reset), ``not_offered``
    (this key may not use this model), ``too_long`` (the task does not fit the model),
    or ``None`` when the status is not one of these. See the docs list above.
    """
    text = detail or ""
    markers, metadata_keys = _body_markers(text)
    if status_code == 402 or markers & _BILLING_CODES:
        return "billing"
    for kind, statuses, codes, sentence in _KIND_RULES:
        if status_code in statuses and (
            markers & codes or (sentence and sentence.search(text))
        ):
            return kind
    if status_code == 403:
        if metadata_keys & _MODERATION_METADATA_KEYS or _MODERATION_TEXT.search(text):
            return "moderation"
        if _INVALID_KEY_TEXT.search(text):
            return "bad_key"
        return "refused"
    if status_code == 401:
        return "bad_key"
    if status_code == 400 and _INVALID_KEY_TEXT.search(text):
        return "bad_key"
    if status_code == 429:
        return "daily_quota" if markers & _DAILY_QUOTA_CODES else "rate_limit"
    if status_code == 413 or (status_code is not None and says_too_long(text)):
        return "too_long"
    return None


#: OMN-26620 Amendment 23, item 5: what to do, by what the refusal meant.
_KIND_REMEDIATION: dict[str, str] = {
    "suspended": (
        "The provider says this account is suspended or restricted. The key is "
        "not bad: contact the provider to restore the account, then retry."
    ),
    "subscription": (
        "The provider says the account has no active plan or has not finished "
        "sign-up. The key is not bad: subscribe or finish setup with the "
        "provider, then retry."
    ),
    "moderation": (
        "The provider blocked this request under its content rules. The key is "
        "not bad: change the request, then retry."
    ),
}


_REFUSAL_REMEDIATION: dict[EnumDelegationFailureClass, str] = {
    EnumDelegationFailureClass.PROVIDER_BILLING: (
        "The provider refused on your account's billing. The key is yours and so "
        "is the bill: add credits or enable billing on that provider account, "
        "then retry. Retrying before that cannot succeed."
    ),
    EnumDelegationFailureClass.PROVIDER_MODEL_NOT_FOUND: (
        "The provider does not offer this model to this key. Name one it does "
        "with --model <model id>; the provider's model page lists the ids."
    ),
    EnumDelegationFailureClass.PROVIDER_AUTH_FAILED: (
        "The provider rejected the key. Replace it with one the provider "
        "accepts, then retry."
    ),
    EnumDelegationFailureClass.PROVIDER_ACCOUNT_REFUSED: (
        "The provider refused this request for the account. The key is not bad: "
        "check the account with the provider, then retry."
    ),
}


def describe_provider_refusal(
    failure_class: EnumDelegationFailureClass,
    *,
    status_code: int | None,
    provider_text: str | None,
    model_id: str | None = None,
    kind: str | None = None,
    secrets: tuple[str, ...] = (),
) -> str:
    """The plain message a typed provider refusal carries to the receipt and CLI.

    Starts with the class name in capitals so the refusal is recognisable in any
    text channel and ends with what the customer can do about it. Amended
    2026-12-06 (OMN-26620 Amendment 23, provider-text ruling): the message is
    onex's own plain line only. Amended 2026-12-07 (OMN-26620, CodeQL alert
    5098 on #7450): the provider's sentence reaches no log either; the debug
    log names only the refusal class and status.
    """
    status = f"HTTP {status_code}" if status_code is not None else "provider error"
    model = f" for model {model_id!r}" if model_id else ""
    _log.debug("provider refusal (%s, %s)", failure_class.value, status)
    if kind is None:
        kind = provider_refusal_kind(status_code, provider_text)
    remedy = _KIND_REMEDIATION.get(kind or "") or _REFUSAL_REMEDIATION.get(
        failure_class, ""
    )
    # OMN-18925: this text crosses infra's error sanitizer, which withholds a
    # WHOLE message holding a word such as ``auth``, ``secret`` or ``credential``.
    # The typed class and status are what a reader needs, so they lead in words
    # the sanitizer keeps, and the remedy is dropped when it alone would blank
    # the line.
    label = _SANITIZER_SAFE_LABEL.get(failure_class, failure_class.value.upper())
    head = f"{label} ({status}{model})"
    full = f"{head}: {remedy}".strip() if remedy else head
    return full if _survives_error_sanitizer(full) else head


#: A class whose own name holds a word the sanitizer withholds is named by a
#: spelling it keeps (``provider_auth_failed`` holds ``auth``).
_SANITIZER_SAFE_LABEL: dict[EnumDelegationFailureClass, str] = {
    EnumDelegationFailureClass.PROVIDER_AUTH_FAILED: "KEY_REJECTED",
}


def _survives_error_sanitizer(text: str) -> bool:
    """Whether infra's ``sanitize_error_message`` leaves ``text`` unchanged."""
    from omnibase_infra.utils.util_error_sanitization import sanitize_error_message

    return sanitize_error_message(Exception(text)) == f"Exception: {text}"
