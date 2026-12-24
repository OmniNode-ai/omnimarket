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

import re
from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.enums.enum_delegation_failure_class import EnumDelegationFailureClass
from omnimarket.handlers.provider_no_retry_marker import (
    NO_RETRY_MARKER,
    mark_do_not_retry,
    provider_said_do_not_retry,
)
from omnimarket.handlers.provider_refusal_classification import (
    _ACCOUNT_REFUSAL_KINDS,
    describe_provider_refusal,
    provider_refusal_kind,
    says_too_long,
)
from omnimarket.handlers.provider_secret_scrubbing import (
    provider_message_from_text,
    scrub_secrets,
    secrets_from_headers,
)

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
        if says_too_long(self.message):
            return EnumDelegationFailureClass.CONTEXT_TOO_LARGE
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
    * 413, or a refusal that says the task is longer than the model takes:
      ``CONTEXT_TOO_LARGE`` (OMN-26620 AC208).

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
    if kind == "too_long":
        return EnumDelegationFailureClass.CONTEXT_TOO_LARGE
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
