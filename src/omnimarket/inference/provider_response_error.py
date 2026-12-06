# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""An OpenAI-compatible provider's error, delivered inside an HTTP 200 (OMN-18265).

WHY THIS EXISTS

    An aggregating provider does not always spend an HTTP status on an upstream
    failure. OpenRouter answers ``200 OK`` with no ``choices`` and a top-level
    ``error`` object when the model's upstream provider is the thing that broke:

        {"id": "gen-...", "error": {"message": "Upstream error from Nvidia:
         Service temporarily overloaded", "code": 502,
         "metadata": {"error_type": "provider_unavailable"}}}

    Both effect-boundary handlers used to read ``choices`` alone, find it empty,
    and report ``"API returned empty choices array"``. That sentence is a claim
    about the MODEL's answer; this body is a statement about the PROVIDER's
    availability. Collapsing the second into the first is what made a transient
    outage read as a permanent refusal: the delegation orchestrator's
    non-retryable marker set carries that exact literal (the minimal-safe
    OMN-13140 classification for a genuinely blank completion), so the workflow
    could only terminalise. Live occurrence: correlation
    ``c1838c39-bb8e-460d-8686-58b1cfbbc41c`` on onex-dev, 2026-09-12T19:11:59Z,
    where an immediate re-probe of the same slug on the same key returned
    content.

WHAT IT DOES NOT DO

    It invents nothing. A body carrying no ``error`` mapping, or one with no
    usable ``message``, parses to ``None`` and the callers' existing behaviour
    is reached unchanged — an empty ``choices`` with no error object still
    reports an empty choices array.

TWO CONSUMERS, ONE PARSE

    The two delegation paths classify failures differently and must not drift:
    the bus orchestrator classifies the error TEXT
    (``_inference_error_failure_class``), while the bus-less local dispatch port
    classifies the effect result's typed ``failure_class``. So this module
    offers both from one parse — :meth:`ModelProviderResponseError.as_error_message`
    carries the shared verdict through the text-only wire, and
    :attr:`ModelProviderResponseError.failure_class` derives the typed verdict
    from the vendor's own ``code`` / ``error_type``.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.enums.enum_delegation_failure_class import EnumDelegationFailureClass

_log = logging.getLogger(__name__)

#: Tokens in the vendor's ``code`` / ``error_type`` that name a throttle.
_RATE_LIMIT_TOKENS: frozenset[str] = frozenset({"rate", "throttl", "quota"})
#: Tokens that name a credential problem rather than an availability one.
_AUTH_TOKENS: frozenset[str] = frozenset({"auth", "unauthorized", "forbidden", "key"})


#: How every 200-delivered provider error message opens (see ``as_error_message``).
IN_BODY_ERROR_MESSAGE_PREFIX = "Provider returned an error in a 200 response"


class ModelProviderResponseError(BaseModel):
    """The three facts a 200-delivered provider error carries.

    ``code`` and ``error_type`` are optional because a provider may send only a
    message. They are never defaulted to a stand-in value: an absent code is
    absent, and the composed message says so by omission rather than by
    asserting a number nobody sent.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    message: str = Field(min_length=1)
    code: int | None = None
    error_type: str | None = None

    def as_error_message(self) -> str:
        """Compose the error text the delegation paths raise and classify.

        The prefix names the shape explicitly, because "the provider failed"
        and "the model answered with nothing" are different facts and a reader
        of a terminal record must be able to tell which one happened. The
        vendor's own words follow verbatim so the record is not a paraphrase.
        """
        detail: list[str] = []
        if self.code is not None:
            detail.append(f"provider code {self.code}")
        if self.error_type:
            detail.append(f"error_type={self.error_type}")
        detail.append(f"failure_class={self.failure_class.value}")
        suffix = f" ({', '.join(detail)})"
        return f"{IN_BODY_ERROR_MESSAGE_PREFIX}: {scrub_secrets(self.message)}{suffix}"

    @property
    def failure_class(self) -> EnumDelegationFailureClass:
        """Classify from what the vendor said, for the typed-class consumer.

        Availability is the default rather than ``UNKNOWN``: a provider that
        answered at all, with an error naming its upstream, has told us the
        route is momentarily unusable. ``UNKNOWN`` would land this in the same
        bucket as a parse failure and lose that.
        """
        haystack = f"{self.error_type or ''} {self.message}".lower()
        by_status = failure_class_for_status(self.code)
        if by_status is not None:
            return by_status
        # An upstream server failure remains retryable even when the vendor's
        # sentence mentions its key, authorization or quota service (OMN-18265).
        if self.code is not None and 500 <= self.code < 600:
            return EnumDelegationFailureClass.MODEL_UNAVAILABLE
        # The provider can declare an upstream outage without a numeric code.
        # Its error type outranks incidental key/quota words in the message.
        if self.error_type == "provider_unavailable":
            return EnumDelegationFailureClass.MODEL_UNAVAILABLE
        if any(token in haystack for token in _RATE_LIMIT_TOKENS):
            return EnumDelegationFailureClass.RATE_LIMITED
        if any(token in haystack for token in _AUTH_TOKENS):
            return EnumDelegationFailureClass.PROVIDER_AUTH_FAILED
        return EnumDelegationFailureClass.MODEL_UNAVAILABLE


def provider_failure_class_from_error_message(
    error_message: str,
) -> EnumDelegationFailureClass | None:
    """Read the shared verdict from a composed in-body provider error.

    The bus wire carries only text. Match the boundary's prefix and trailing
    class field so vendor prose cannot override the parser's verdict. Older
    messages without the field keep their existing classification.
    """
    if not error_message.startswith(f"{IN_BODY_ERROR_MESSAGE_PREFIX}: "):
        return None
    match = re.search(r"(?:\(|, )failure_class=([a-z_]+)\)$", error_message)
    if match is None:
        return None
    try:
        return EnumDelegationFailureClass(match.group(1))
    except ValueError:
        return None


def failure_class_for_status(
    status_code: int | None,
    detail: str | None = None,
) -> EnumDelegationFailureClass | None:
    """Classify a provider status code, or ``None`` when it names no class.

    OMN-18696. This decision existed only inside the 200-body classifier above,
    so the HTTP-STATUS path in ``HandlerLlmDelegationCall`` made it separately
    and made it differently: it special-cased 429 and swept every other status,
    401 and 403 included, into ``MODEL_UNAVAILABLE``. A provider that rejected
    the credential was therefore reported in the same class as one that was
    unreachable, and since that class is retryable the local ladder escalated
    past the rejection instead of refusing on it.

    One function, both callers. A 401 delivered in a status line and a 401
    declared in a 200 body are the same fact about the same credential, and
    they can no longer be classified apart.

    OMN-20157 adds the two provider answers that are about the ACCOUNT or the
    MODEL rather than the route, and that a retry on the same backend therefore
    cannot change:

    * 402, or a 400/403 whose text names prepaid credits, a balance, payment or
      a billing account: ``PROVIDER_BILLING``. A 429 is deliberately NOT read
      for billing words: Google's free-tier daily cap says "check your plan and
      billing details" on a 429, and that is a throttle with a reset, owned by
      the quota policy (OMN-16891).
    * 404: ``PROVIDER_MODEL_NOT_FOUND``. Google answers a model a key may not
      use ("no longer available to new users") with 404 NOT_FOUND.
    * 400 whose text says the API key is not valid: ``PROVIDER_AUTH_FAILED``.
      Google answers a bad key with 400 INVALID_ARGUMENT, not 401.

    ``detail`` is the provider's response text, when there is one.

    ``None`` -- not a default class -- for a status this does not recognise, so
    a caller keeps whatever fallback it already had rather than inheriting one
    from here.
    """
    kind = provider_refusal_kind(status_code, detail)
    if kind == "billing":
        return EnumDelegationFailureClass.PROVIDER_BILLING
    if kind in ("rate_limit", "daily_quota"):
        return EnumDelegationFailureClass.RATE_LIMITED
    if kind == "bad_key":
        return EnumDelegationFailureClass.PROVIDER_AUTH_FAILED
    if kind in _ACCOUNT_REFUSAL_KINDS:
        return EnumDelegationFailureClass.PROVIDER_ACCOUNT_REFUSED
    if status_code == 404:
        return EnumDelegationFailureClass.PROVIDER_MODEL_NOT_FOUND
    return None


#: OMN-20157. Failure classes that are a typed provider REFUSAL about the account,
#: the key or the model: the provider answered, and asking the same backend again
#: cannot change its answer. None of them retries on the same backend. On a
#: customer's own route (no house fallback, INV-068) each one terminalises with
#: the provider's message; elsewhere it may still escalate to the next responder
#: (INV-063).
TYPED_PROVIDER_REFUSAL_CLASSES: frozenset[EnumDelegationFailureClass] = frozenset(
    {
        EnumDelegationFailureClass.PROVIDER_AUTH_FAILED,
        EnumDelegationFailureClass.PROVIDER_BILLING,
        EnumDelegationFailureClass.PROVIDER_ACCOUNT_REFUSED,
        EnumDelegationFailureClass.PROVIDER_MODEL_NOT_FOUND,
    }
)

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
#: The refusal kinds that are about the ACCOUNT, not the key: the provider
#: accepted the key and still said no.
_ACCOUNT_REFUSAL_KINDS: frozenset[str] = frozenset(
    {"moderation", "subscription", "suspended", "refused"}
)

#: Marker the call path appends when the provider sent ``x-should-retry: false``,
#: so the text-only bus wire carries the provider's instruction to the
#: orchestrator, which then never re-asks the same backend.
NO_RETRY_MARKER = "provider_asked_no_retry"


def provider_said_do_not_retry(headers: Mapping[str, Any] | None) -> bool:
    """Whether the response carried ``x-should-retry: false``.

    Anthropic (platform.claude.com/docs/en/api/errors#retries) and Reflection
    (developers.reflection.ai/errors.md) both say not to retry such a response.
    """
    if not headers:
        return False
    for name, value in headers.items():
        if str(name).lower() == "x-should-retry":
            return str(value).strip().lower() == "false"
    return False


def mark_do_not_retry(message: str) -> str:
    """``message`` with the do-not-retry marker appended once."""
    return message if NO_RETRY_MARKER in message else f"{message} | {NO_RETRY_MARKER}"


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


def provider_refusal_kind(
    status_code: int | None, detail: str | None = None
) -> str | None:
    """What a provider's refusal means, by the codes its own docs name.

    ``billing`` (no credit or a spend cap), ``moderation``, ``subscription``,
    ``suspended``, ``refused`` (a 403 that names none of those: about the
    account, not a bad key), ``bad_key`` (a 401, or a documented invalid-key
    text), ``rate_limit`` (a throttle worth a short wait), ``daily_quota`` (a
    429 that lasts until the provider's reset), or ``None`` when the status is
    not one of these. See the docs list above.
    """
    text = detail or ""
    markers, metadata_keys = _body_markers(text)
    if status_code == 402 or markers & _BILLING_CODES:
        return "billing"
    if status_code in (400, 403) and _BILLING_TEXT.search(text):
        return "billing"
    if status_code in (400, 429) and _OWN_LIMIT_TEXT.search(text):
        return "billing"
    if status_code == 429 and _NO_BALANCE_TEXT.search(text):
        return "billing"
    if status_code == 403:
        if markers & _SUSPENDED_CODES:
            return "suspended"
        if markers & _SUBSCRIPTION_CODES or _SUBSCRIPTION_TEXT.search(text):
            return "subscription"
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
    return None


#: Shapes of a credential that must never survive into a message, even though a
#: provider's own error text is not expected to echo one.
_SECRET_SHAPES: re.Pattern[str] = re.compile(
    r"AIza[0-9A-Za-z_\-]{20,}|sk-[A-Za-z0-9_\-]{16,}|"
    # OMN-26620 Amendment 23, item 10: the other providers' key shapes. Google's
    # newer "AQ." keys, Hopscotch ub_live_, Z.AI's "<32 hex id>.<secret>",
    # Fireworks fw_, Hugging Face hf_ and NVIDIA nvapi-.
    # Item 5 (fixer f7): an AQ. body may carry an inner "." and be short; the
    # 12-character floor and the word-start guard keep "FAQ.html" or "AQ.short".
    r"(?<![A-Za-z0-9])AQ\.(?=[A-Za-z0-9_.\-]{12,})[A-Za-z0-9_\-]+"
    r"(?:\.[A-Za-z0-9_\-]+)*|ub_live_[A-Za-z0-9_\-]{8,}|"
    r"\b[0-9a-f]{32}\.[A-Za-z0-9]{8,}|fw_[A-Za-z0-9]{12,}|hf_[A-Za-z0-9]{16,}|"
    r"nvapi-[A-Za-z0-9_\-]{16,}|"
    r"(?i:bearer)\s+[A-Za-z0-9._\-]{8,}|(?i:(?:api_?key|key)=)[^&\s\"']+"
)

#: OMN-26620 Amendment 23 item 3: a provider's own masked copy of a key ("sk-proj-...WxYz",
#: "fw_Q7a****9Zk2") is still part of the key. A known key prefix, then a mask.
_MASK_JOIN = r"(?:\.{2,}|\u2026|\*+)"
_MASKED_SHAPES: re.Pattern[str] = re.compile(
    r"(?<![A-Za-z0-9])(?:sk-|fw_|hf_|AQ\.|AIza|nvapi-|ub_live_)[A-Za-z0-9_\-]{0,48}"
    + _MASK_JOIN
    + r"[A-Za-z0-9_\-]{0,12}"
)
_MASK_TAIL = r"[A-Za-z0-9_\-]{0,48}"


def _masked_forms_of(secret: str) -> re.Pattern[str]:
    """The stored key's own first four or last four characters, joined by a mask."""
    head, tail = re.escape(secret[:4]), re.escape(secret[-4:])
    return re.compile(
        rf"(?<![A-Za-z0-9]){head}{_MASK_TAIL}{_MASK_JOIN}[A-Za-z0-9_\-]{{0,12}}"
        rf"|[A-Za-z0-9_\-]{{0,12}}{_MASK_JOIN}{_MASK_TAIL}{tail}(?![A-Za-z0-9])"
    )


#: A stored key shorter than this is not cut out of text: a 3-letter "key" would
#: eat ordinary words. No real provider key is this short.
_MIN_EXACT_SECRET_CHARS = 8

#: The request headers a provider takes its key in (Authorization: Bearer for
#: OpenAI-compatible rows, x-api-key for Anthropic, x-goog-api-key for Google).
_KEY_HEADERS: frozenset[str] = frozenset(
    {"authorization", "x-api-key", "x-goog-api-key", "api-key"}
)

#: Bound on the provider text a message carries, so a large HTML error page
#: cannot swamp a receipt.
_MAX_PROVIDER_TEXT_CHARS = 1000


def secrets_from_headers(headers: Mapping[str, Any] | None) -> tuple[str, ...]:
    """The key values a request's headers carry, for :func:`scrub_secrets`.

    Reads ``Authorization`` (without its ``Bearer`` word), ``x-api-key``,
    ``x-goog-api-key`` and ``api-key``. Never logs or returns anything else.
    """
    found: list[str] = []
    for name, value in (headers or {}).items():
        if str(name).lower() not in _KEY_HEADERS or not isinstance(value, str):
            continue
        key = re.sub(r"^\s*bearer\s+", "", value, flags=re.IGNORECASE).strip()
        if len(key) >= _MIN_EXACT_SECRET_CHARS:
            found.append(key)
    return tuple(found)


def scrub_secrets(text: str, secrets: tuple[str, ...] = ()) -> str:
    """Replace the stored keys' own values, then anything shaped like one.

    ``secrets`` are the key values this call was made with: a provider that
    echoes the key back is scrubbed whatever shape the key has (OMN-26620
    Amendment 23, item 10).
    """
    for secret in sorted({s.strip() for s in secrets if s}, key=len, reverse=True):
        if len(secret) >= _MIN_EXACT_SECRET_CHARS:
            text = text.replace(secret, "[redacted]")
            text = _masked_forms_of(secret).sub("[redacted]", text)
    text = _MASKED_SHAPES.sub("[redacted]", text)
    return _SECRET_SHAPES.sub("[redacted]", text)


def provider_message_from_text(
    text: str | None, secrets: tuple[str, ...] = ()
) -> str | None:
    """The provider's own error sentence out of a raw error body, or ``None``.

    Reads the OpenAI shape (``{"error": {"message": ...}}``), Google's
    OpenAI-compatible shape (the same object wrapped in a one-element list) and a
    bare ``{"message": ...}``. A body that is not JSON is returned stripped and
    bounded, since that text is still what the provider said. Credential shapes
    are scrubbed either way.
    """
    if not text or not text.strip():
        return None
    raw = text.strip()
    try:
        body: Any = json.loads(raw)
    except ValueError:
        return scrub_secrets(raw[:_MAX_PROVIDER_TEXT_CHARS], secrets)
    if isinstance(body, list) and body:
        body = body[0]
    if isinstance(body, Mapping):
        error = body.get("error")
        if isinstance(error, Mapping) and isinstance(error.get("message"), str):
            message = error["message"].strip()
        elif isinstance(body.get("message"), str):
            message = body["message"].strip()
        else:
            message = ""
        if message:
            return scrub_secrets(message[:_MAX_PROVIDER_TEXT_CHARS], secrets)
    return scrub_secrets(raw[:_MAX_PROVIDER_TEXT_CHARS], secrets)


_REFUSAL_REMEDIATION: dict[EnumDelegationFailureClass, str] = {
    EnumDelegationFailureClass.PROVIDER_BILLING: (
        "The provider refused on your account's billing. The key is yours and so "
        "is the bill: add credits or enable billing on that provider account, "
        "then retry. Retrying before that cannot succeed."
    ),
    EnumDelegationFailureClass.PROVIDER_MODEL_NOT_FOUND: (
        "The provider does not offer this model to this key. The route "
        "re-resolves its model from the provider's own model list once; if this "
        "is still the answer, re-register the key with 'onex secret set' to pick "
        "a model the key can use."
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
    onex's own plain line only; the provider's sentence (credential shapes
    scrubbed) goes to the debug log, never to the customer.
    """
    status = f"HTTP {status_code}" if status_code is not None else "provider error"
    model = f" for model {model_id!r}" if model_id else ""
    said = provider_message_from_text(provider_text, secrets)
    if said:
        _log.debug(
            "provider refusal text (%s, %s): %s", failure_class.value, status, said
        )
    if kind is None:
        kind = provider_refusal_kind(status_code, provider_text)
    remedy = _KIND_REMEDIATION.get(kind or "") or _REFUSAL_REMEDIATION.get(
        failure_class, ""
    )
    return (f"{failure_class.value.upper()} ({status}{model}): {remedy}").strip()


def provider_error_from_body(
    body: Mapping[str, Any] | None,
) -> ModelProviderResponseError | None:
    """Return the provider's declared error, or ``None`` when it declared none.

    Fail-closed in the direction that matters: anything this cannot read as a
    genuine error object is ``None``, so the caller's existing empty-choices
    path is reached rather than a fabricated availability claim.
    """
    if not isinstance(body, Mapping):
        return None
    raw = body.get("error")
    if not isinstance(raw, Mapping):
        return None

    message = raw.get("message")
    if not isinstance(message, str) or not message.strip():
        return None

    code_raw = raw.get("code")
    # A provider may send the code as a string; a non-numeric one is dropped
    # rather than coerced, because a wrong number is worse than no number.
    code: int | None = None
    if isinstance(code_raw, bool):
        code = None
    elif isinstance(code_raw, int):
        code = code_raw
    elif isinstance(code_raw, str) and code_raw.strip().isdigit():
        code = int(code_raw.strip())

    metadata = raw.get("metadata")
    error_type_raw = (
        metadata.get("error_type") if isinstance(metadata, Mapping) else None
    )
    if error_type_raw is None:
        error_type_raw = raw.get("type")
    error_type = (
        error_type_raw.strip()
        if isinstance(error_type_raw, str) and error_type_raw.strip()
        else None
    )

    return ModelProviderResponseError(
        message=message.strip(), code=code, error_type=error_type
    )


__all__: list[str] = [
    "NO_RETRY_MARKER",
    "TYPED_PROVIDER_REFUSAL_CLASSES",
    "ModelProviderResponseError",
    "describe_provider_refusal",
    "failure_class_for_status",
    "mark_do_not_retry",
    "provider_error_from_body",
    "provider_failure_class_from_error_message",
    "provider_message_from_text",
    "provider_refusal_kind",
    "provider_said_do_not_retry",
    "scrub_secrets",
    "secrets_from_headers",
]
