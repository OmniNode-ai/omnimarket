# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Contract-declared classification of provider quota responses (OMN-16891).

A 429 is not one failure class, and treating it as one is what makes a
quota-capped tier expensive:

* a **periodic cap** (z.ai code ``1310``) lifts at a stated instant. Retrying
  before then is a guaranteed failure, so the tier should be disabled until the
  reset and then allowed back into the ladder on its own.
* a **billing/entitlement gap** (z.ai code ``1113``) has no reset at all. It
  clears only when a human funds the account, so retries are pure waste and the
  correct output is an operator alert.
* an **ordinary throttle** clears after a short model cooldown, while a
  daily cap bars every model spending that credential until the daily reset.

Which code means which is DECLARED in ``bifrost_delegation.yaml``'s
``provider_quota_policy`` block, not encoded here: adding a provider or
recoding a disposition is an overlay edit (OMN-13215), and this module only
knows how to *apply* a policy it is handed.

Failure direction is asymmetric on purpose. An UNKNOWN code stays retryable —
over-disabling on an unrecognised code would strand a live tier on a transient
throttle. But a KNOWN cap whose reset instant cannot be parsed still disables,
falling back to the contract's cooldown: a cap we cannot time is still a cap.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import yaml
from pydantic import BaseModel, ConfigDict, Field

from omnimarket.handlers.handler_provider_quota_reset import (
    HandlerProviderQuotaReset,
    error_metadata,
    parse_retry_delay,
)
from omnimarket.inference.provider_surfaces import (
    load_provider_surfaces,
    provider_surface_for_endpoint,
)
from omnimarket.models.delegation.model_provider_quota_limit import (
    ModelProviderQuotaLimit,
    ModelProviderQuotaLimits,
)
from omnimarket.models.delegation.model_provider_quota_reset import (
    ModelProviderQuotaResetRequest,
)

# OMN-16891: the config SHAPES live with the other bifrost wire DTOs — the
# bifrost loader validates the whole contract with extra="forbid", so a second
# private definition here would be a second source of truth that could drift
# out of the schema the loader enforces. This module owns the LOGIC only.
from omnimarket.models.delegation.wire.model_bifrost_delegation_config import (
    EnumQuotaDisposition,
    EnumQuotaScope,
    ModelProviderQuotaPolicy,
    ModelQuotaCodeRule,
    ModelQuotaProviderRule,
    ModelSaturationPolicy,
    ModelTierSaturationRule,
)

_CONTRACT_FILENAME = "bifrost_delegation.yaml"
_POLICY_KEY = "provider_quota_policy"
_QUOTA_LIMITS_FILENAME = "provider_quota_limits.v1.yaml"


class ModelQuotaVerdict(BaseModel):
    """The decision for one quota response."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    disposition: EnumQuotaDisposition = Field(...)
    provider_id: str | None = Field(default=None)
    provider_code: str | None = Field(default=None)
    disabled_until: datetime | None = Field(
        default=None,
        description="Instant the tier may be retried; None when no reset exists.",
    )
    alert: bool = Field(default=False)
    reason: str = Field(default="")
    scope: EnumQuotaScope = Field(
        default=EnumQuotaScope.PROVIDER,
        description=(
            "OMN-20154: whether the refusal bars the provider behind the "
            "credential or only the model that answered."
        ),
    )
    http_status: int = Field(default=429)

    @property
    def retryable(self) -> bool:
        """Whether the tier may be retried now."""
        return self.disposition is EnumQuotaDisposition.RETRYABLE


def provider_rule_for_endpoint(
    providers: Sequence[ModelQuotaProviderRule], endpoint_url: str
) -> ModelQuotaProviderRule | None:
    """Return the provider rule that describes ``endpoint_url``.

    A rule matches on the endpoint's host (subdomains match their declared
    parent, so a regional or versioned host does not silently fall through to the
    default disposition). One host can serve two products with two quota domains
    (z.ai's Coding Plan and general API, OMN-20154): an endpoint under a declared
    provider surface takes the rule that surface names, and every other endpoint
    on the host takes the host-wide rule, never a surface's.
    """
    host = (urlparse(endpoint_url).hostname or "").lower()
    if not host:
        return None
    candidates = [
        provider
        for provider in providers
        if host == provider.match_endpoint_host.lower()
        or host.endswith(f".{provider.match_endpoint_host.lower()}")
    ]
    surface = provider_surface_for_endpoint(endpoint_url)
    if surface is not None:
        for provider in candidates:
            if provider.provider_id == surface.provider_id:
                return provider
    surface_ids = {s.provider_id for s in load_provider_surfaces()}
    for provider in candidates:
        if provider.provider_id not in surface_ids:
            return provider
    return None


def _provider_for(
    policy: ModelProviderQuotaPolicy, endpoint_url: str
) -> ModelQuotaProviderRule | None:
    """Match a provider rule by the endpoint's host, then its path prefix."""
    return provider_rule_for_endpoint(policy.providers, endpoint_url)


def _rule_for(
    provider: ModelQuotaProviderRule,
    *candidates: str | None,
) -> ModelQuotaCodeRule | None:
    """First declared rule matching any candidate, in candidate order.

    OMN-20154: Google states the class in ``error.status``
    (``RESOURCE_EXHAUSTED``) and only the bare HTTP status in ``error.code``,
    so the more specific status string is offered first.
    """
    for candidate in candidates:
        if not isinstance(candidate, str):
            continue
        for rule in provider.codes:
            # A native symbolic marker can include a provider suffix (for
            # example free-models-per-day-high-balance). Numeric codes stay exact.
            if candidate == rule.code or (
                not rule.code.isdecimal()
                and (
                    candidate.casefold() == rule.code.casefold()
                    or candidate.casefold().startswith(rule.code.casefold() + "-")
                )
            ):
                return rule
    return None


def max_wait_ms_for(policy: ModelSaturationPolicy, tier_name: str) -> int:
    """Milliseconds to wait for capacity in ``tier_name`` before escalating."""
    for rule in policy.tiers:
        if rule.tier == tier_name:
            return rule.max_wait_ms
    return policy.default_max_wait_ms


def saturation_rule_for(
    policy: ModelSaturationPolicy, tier_name: str
) -> ModelTierSaturationRule | None:
    """Return the declared bounded-wait rule for ``tier_name``, if any."""
    for rule in policy.tiers:
        if rule.tier == tier_name:
            return rule
    return None


def _contract_path() -> Path:
    return Path(__file__).resolve().parents[1] / "configs" / _CONTRACT_FILENAME


@lru_cache(maxsize=1)
def load_provider_quota_policy() -> ModelProviderQuotaPolicy:
    """Load the committed ``provider_quota_policy`` block.

    Fails loud (Rule 8): a missing or malformed block is a configuration error,
    not a reason to silently fall back to "everything is retryable" — that is
    precisely the behaviour this module exists to replace.
    """
    path = _contract_path()
    raw: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8"))
    block = raw.get(_POLICY_KEY)
    if not block:
        raise ValueError(
            f"{path} declares no {_POLICY_KEY!r} block; provider quota "
            "responses cannot be classified without one."
        )
    return ModelProviderQuotaPolicy.model_validate(block)


def clear_provider_quota_policy_cache() -> None:
    """Drop the cached policy after a contract change in tests."""
    load_provider_quota_policy.cache_clear()
    load_provider_quota_limits.cache_clear()


def _quota_limits_path() -> Path:
    return Path(__file__).resolve().parents[1] / "configs" / _QUOTA_LIMITS_FILENAME


@lru_cache(maxsize=1)
def load_provider_quota_limits() -> tuple[ModelProviderQuotaLimit, ...]:
    """Load the committed provider quota limits (OMN-20154).

    Fails loud like the policy: a malformed declaration is a configuration
    error, never a reason to treat every provider as unlimited.
    """
    path = _quota_limits_path()
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    return ModelProviderQuotaLimits.model_validate(raw).limits


def declared_quota_limit_for(provider_id: str) -> ModelProviderQuotaLimit | None:
    """The limit a provider declares, or ``None`` when it declares none."""
    for entry in load_provider_quota_limits():
        if entry.provider_id == provider_id:
            return entry
    return None


def _extract_error_code(body: dict[str, Any] | None) -> str | None:
    if not isinstance(body, dict):
        return None
    error = body.get("error")
    if not isinstance(error, dict):
        return None
    code = error.get("code")
    return None if code is None else str(code)


def _extract_error_status(body: dict[str, Any] | None) -> str | None:
    """The provider's symbolic status (Google ``RESOURCE_EXHAUSTED``), if any."""
    if not isinstance(body, dict):
        return None
    error = body.get("error")
    if not isinstance(error, dict):
        return None
    status = error.get("status")
    return None if status is None else str(status)


def parse_retry_after(
    headers: Mapping[str, str] | None, *, reference: datetime
) -> datetime | None:
    """Read an HTTP ``Retry-After`` header as an absolute instant (OMN-20154).

    Accepts delta-seconds and an HTTP-date, per RFC 9110. Header names are
    matched case-insensitively. Returns ``None`` when absent or unreadable.
    """
    if not headers:
        return None
    value: str | None = None
    for name, raw in headers.items():
        if name.lower() == "retry-after":
            value = str(raw).strip()
            break
    if not value:
        return None
    try:
        seconds = float(value)
    except ValueError:
        seconds = None
    if seconds is not None:
        return reference + timedelta(seconds=seconds) if seconds >= 0 else None
    try:
        parsed = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


def _extract_error_message(body: dict[str, Any] | None) -> str:
    if not isinstance(body, dict):
        return ""
    error = body.get("error")
    if not isinstance(error, dict):
        return ""
    return str(error.get("message") or "")


def _google_details(body: dict[str, Any] | None) -> list[dict[str, Any]]:
    """The ``error.details`` entries of a Google error body (google.rpc types)."""
    error = body.get("error") if isinstance(body, dict) else None
    details = error.get("details") if isinstance(error, dict) else None
    if not isinstance(details, list):
        return []
    return [d for d in details if isinstance(d, dict)]


def _google_quota_ids(body: dict[str, Any] | None) -> list[str]:
    """Every ``QuotaFailure`` violation's ``quotaId`` (e.g. ...PerMinute...)."""
    ids: list[str] = []
    for detail in _google_details(body):
        if not str(detail.get("@type", "")).endswith("google.rpc.QuotaFailure"):
            continue
        for violation in detail.get("violations") or []:
            if isinstance(violation, dict) and isinstance(
                violation.get("quotaId"), str
            ):
                ids.append(violation["quotaId"])
    return ids


def _google_retry_info(
    body: dict[str, Any] | None, *, reference: datetime
) -> datetime | None:
    """``RetryInfo.retryDelay`` ("37s", "8.33s") as an absolute instant."""
    for detail in _google_details(body):
        if not str(detail.get("@type", "")).endswith("google.rpc.RetryInfo"):
            continue
        match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)s\s*", str(detail.get("retryDelay")))
        if match:
            return reference + timedelta(seconds=float(match.group(1)))
    return None


#: OMN-26620 Amendment 23, item 2 (AC117, fixer f7): a numeric 429 /
#: RESOURCE_EXHAUSTED that is not a daily quota cools down this long when the
#: provider states no delay (Retry-After, RetryInfo or the message).
_PER_MINUTE_FALLBACK_SECONDS = 60


def _with_hint(rule: ModelQuotaCodeRule, reason: str) -> str:
    """Append the contract-declared operator hint, when the rule carries one.

    The provider's own message is not always the cause. z.ai returns
    ``1113 Insufficient balance`` when a Coding-Plan key is presented to the
    pay-as-you-go surface — a routing defect that reads as a billing one.
    The contract declares the real cause; this puts it in front of whoever
    reads the verdict (OMN-6790).
    """
    if not rule.alert_hint:
        return reason
    return f"{reason} {rule.alert_hint.strip()}"


def classify_quota_response(
    *,
    status_code: int,
    endpoint_url: str,
    body: dict[str, Any] | None,
    policy: ModelProviderQuotaPolicy | None = None,
    now: datetime | None = None,
    headers: Mapping[str, str] | None = None,
) -> ModelQuotaVerdict | None:
    """Classify one provider response as a quota verdict.

    Returns ``None`` when the response carries no quota semantics (any status
    other than 429), so callers keep their existing handling for ordinary
    transport and server failures.
    """
    if status_code != 429:
        return None

    active = policy if policy is not None else load_provider_quota_policy()
    provider = _provider_for(active, endpoint_url)
    code = _extract_error_code(body)

    if provider is None:
        return ModelQuotaVerdict(
            disposition=active.default_disposition,
            provider_code=code,
            reason=(
                "429 from a provider the quota policy does not describe; "
                "treated as an ordinary throttle"
            ),
        )

    rule = _rule_for(
        provider,
        # OMN-26620 Amendment 23, item 5: a symbolic error.code (Gemini's
        # rate_limit_exceeded per minute, quota_exceeded per day) is more
        # specific than the shared error.status RESOURCE_EXHAUSTED.
        code if code is not None and not code.isdecimal() else None,
        _extract_error_status(body),
        error_metadata(body).get("limit_source"),
        *re.findall(
            r"[A-Za-z][A-Za-z0-9]*(?:[-_][A-Za-z0-9]+)+", _extract_error_message(body)
        ),
        code,
    )
    if rule is None:
        return ModelQuotaVerdict(
            disposition=active.default_disposition,
            provider_id=provider.provider_id,
            provider_code=code,
            reason=(
                f"429 from {provider.provider_id} with unmapped code {code!r}; "
                "treated as an ordinary throttle rather than disabling a "
                "possibly-healthy tier"
            ),
        )

    if rule.disposition is EnumQuotaDisposition.COOLDOWN:
        # OMN-20154: a capacity refusal. The provider's Retry-After is the
        # authority, then a delay stated in the message, then the contract's
        # fallback. Always timed: a cooldown with no end would be a ban.
        reference = now or datetime.now(UTC)
        disabled_until = parse_retry_after(headers, reference=reference)
        source = "Retry-After header"
        if disabled_until is None:
            disabled_until = parse_retry_delay(
                _extract_error_message(body), reference=reference
            )
            source = "provider-stated retry delay"
        if disabled_until is None:
            disabled_until = reference + timedelta(
                seconds=rule.fallback_cooldown_seconds
            )
            source = f"contract fallback of {rule.fallback_cooldown_seconds}s"
        return ModelQuotaVerdict(
            disposition=rule.disposition,
            provider_id=provider.provider_id,
            provider_code=rule.code,
            disabled_until=disabled_until,
            alert=rule.alert,
            scope=rule.scope,
            http_status=status_code,
            reason=_with_hint(
                rule,
                f"{provider.provider_id} code {rule.code}: capacity refusal; "
                f"key cooled down until {disabled_until.isoformat()} ({source}), "
                "next rung taken now",
            ),
        )

    if rule.disposition is EnumQuotaDisposition.DISABLE_UNTIL_BILLING:
        return ModelQuotaVerdict(
            disposition=rule.disposition,
            provider_id=provider.provider_id,
            provider_code=rule.code,
            disabled_until=None,
            alert=rule.alert,
            scope=rule.scope,
            http_status=status_code,
            reason=_with_hint(
                rule,
                f"{provider.provider_id} code {rule.code}: the provider reports "
                "no balance or resource package. No reset will arrive on its "
                "own, so the tier is disabled and an operator is alerted.",
            ),
        )

    if (
        rule.disposition is EnumQuotaDisposition.DISABLE_UNTIL_RESET
        and rule.reset_from == "message_retry_delay"
        and (rule.code.isdecimal() or rule.code == _extract_error_status(body))
        and not any("PerDay" in qid for qid in _google_quota_ids(body))
    ):
        # OMN-26620 Amendment 23, item 2 (AC117, fixer f7): Google's numeric
        # 429 / RESOURCE_EXHAUSTED is shared by the per-minute and the daily
        # limit. Only a QuotaFailure quotaId naming PerDay is the daily quota
        # (ai.google.dev rate limits); anything else -- a PerMinute quotaId, or
        # no quotaId at all -- cools down for the provider's stated delay
        # (Retry-After, then RetryInfo.retryDelay, then "retry in Ns"), else a
        # minute, instead of blocking the model for the hour fallback.
        reference = now or datetime.now(UTC)
        disabled_until = parse_retry_after(headers, reference=reference)
        source = "Retry-After header"
        if disabled_until is None:
            disabled_until = _google_retry_info(body, reference=reference)
            source = "RetryInfo.retryDelay"
        if disabled_until is None:
            disabled_until = parse_retry_delay(
                _extract_error_message(body), reference=reference
            )
            source = "provider-stated retry delay"
        if disabled_until is None:
            disabled_until = reference + timedelta(seconds=_PER_MINUTE_FALLBACK_SECONDS)
            source = f"per-minute fallback of {_PER_MINUTE_FALLBACK_SECONDS}s"
        return ModelQuotaVerdict(
            disposition=EnumQuotaDisposition.COOLDOWN,
            provider_id=provider.provider_id,
            provider_code=rule.code,
            disabled_until=disabled_until,
            alert=rule.alert,
            scope=rule.scope,
            http_status=status_code,
            reason=_with_hint(
                rule,
                f"{provider.provider_id} code {rule.code}: not a daily quota; "
                f"model cooled down until {disabled_until.isoformat()} ({source}), "
                "next rung taken now",
            ),
        )

    if rule.disposition is EnumQuotaDisposition.DISABLE_UNTIL_RESET:
        reference = now or datetime.now(UTC)
        disabled_until = (
            HandlerProviderQuotaReset()
            .handle(
                ModelProviderQuotaResetRequest(
                    reset_from=rule.reset_from,
                    reference=reference,
                    message=_extract_error_message(body),
                    body=body,
                    headers=dict(headers) if headers is not None else None,
                )
            )
            .reset_at
        )
        if disabled_until is None:
            # OMN-26620 Amendment 23, item 2: a daily quota's Retry-After or
            # RetryInfo.retryDelay is the provider's own reset.
            disabled_until = parse_retry_after(
                headers, reference=reference
            ) or _google_retry_info(body, reference=reference)
        if disabled_until is None:
            # Fail CLOSED: a cap we cannot time is still a cap.
            disabled_until = reference + timedelta(
                seconds=rule.fallback_cooldown_seconds
            )
            detail = (
                "reset instant not present in the provider message; applying the "
                f"contract cooldown of {rule.fallback_cooldown_seconds}s"
            )
        else:
            detail = f"provider-stated reset at {disabled_until.isoformat()}"
        return ModelQuotaVerdict(
            disposition=rule.disposition,
            provider_id=provider.provider_id,
            provider_code=rule.code,
            disabled_until=disabled_until,
            alert=rule.alert,
            scope=rule.scope,
            http_status=status_code,
            reason=_with_hint(
                rule,
                f"{provider.provider_id} code {rule.code}: periodic limit "
                f"exhausted; {detail}",
            ),
        )

    return ModelQuotaVerdict(
        disposition=rule.disposition,
        provider_id=provider.provider_id,
        provider_code=rule.code,
        alert=rule.alert,
        scope=rule.scope,
        http_status=status_code,
        reason=_with_hint(
            rule, f"{provider.provider_id} code {rule.code}: declared retryable"
        ),
    )


__all__: list[str] = [
    "EnumQuotaDisposition",
    "EnumQuotaScope",
    "ModelProviderQuotaPolicy",
    "ModelQuotaCodeRule",
    "ModelQuotaProviderRule",
    "ModelQuotaVerdict",
    "classify_quota_response",
    "clear_provider_quota_policy_cache",
    "declared_quota_limit_for",
    "load_provider_quota_limits",
    "load_provider_quota_policy",
    "parse_retry_after",
]


# --------------------------------------------------------------------------
# Saturation policy (OMN-16891)
# --------------------------------------------------------------------------
#
# Two failure modes bound the correct behaviour when owned capacity is busy:
#   * never queue on local indefinitely — a saturated local rung must be able
#     to hand work to a free cloud rung rather than stall the ladder;
#   * never skip straight to cloud while local is idle — that spends money (or
#     free-tier goodwill) on capacity we already own.
#
# Bounded-wait-then-escalate resolves both. The bound is DECLARED per tier in
# ``bifrost_delegation.yaml``; a tier with no entry escalates immediately,
# because there is no owned capacity worth waiting for.
#
# There is deliberately no queue-depth metric behind this. `.201:8000` exposes
# no queue counters (probed 2026-08-28: no `/metrics` `queue`, `running_req`,
# or `num_queue`), so saturation is observed as ELAPSED WAIT at dispatch rather
# than read from a signal that does not exist — which is also what keeps this
# from becoming a new metrics subsystem.

_SATURATION_KEY = "saturation_policy"


@lru_cache(maxsize=1)
def load_saturation_policy() -> ModelSaturationPolicy:
    """Load the committed ``saturation_policy`` block. Fails loud (Rule 8)."""
    path = _contract_path()
    raw: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8"))
    block = raw.get(_SATURATION_KEY)
    if not block:
        raise ValueError(
            f"{path} declares no {_SATURATION_KEY!r} block; the bounded-wait "
            "budget cannot be resolved without one."
        )
    return ModelSaturationPolicy.model_validate(block)


def clear_saturation_policy_cache() -> None:
    """Drop the cached saturation policy after a contract change in tests."""
    load_saturation_policy.cache_clear()


__all__ += [
    "ModelSaturationPolicy",
    "ModelTierSaturationRule",
    "clear_saturation_policy_cache",
    "load_saturation_policy",
    "max_wait_ms_for",
    "saturation_rule_for",
]
