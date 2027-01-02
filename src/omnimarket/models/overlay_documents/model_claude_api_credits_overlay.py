# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ``claude_api_credits`` overlay: what each Claude API account may spend, and on which work (OMN-27099).

One document names the accounts, the keys that spend each account's credit, the
amount per month, and the task classes that are sent to a Claude backend first.
Two keys of one account share its amount, so the counter counts accounts, not keys.
Every amount here is a setting: the package ships none, and an account's daily limit
is its monthly amount divided by ``month_days``, rounded down. An unused part of a
day is not carried over. A key is named by its store reference, never by its value.

The document is separate from the delegation routing document on purpose: that one is
read by every released consumer, which refuses a field it does not know.
"""

from __future__ import annotations

import hashlib
from collections import Counter
from decimal import ROUND_DOWN, Decimal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from omnimarket.models.claude_review_budget.model_review_budget_admission import (
    ModelReviewBudgetPolicy,
    ModelReviewKeyLimit,
    ModelReviewPersonaPolicy,
)
from omnimarket.models.model_house_tenant import is_house_tenant
from omnimarket.tenant_credential_ref import (
    is_tenant_credential_ref,
    tenant_hint_from_ref,
)

OVERLAY_ID = "claude_api_credits"
#: The persona every counted call is reserved under; the account limits decide, never a pace.
CREDIT_PERSONA = "claude_api_credits"

# A provider reference (``llm.<provider>.<name>``) or a catalogued credential reference
# (``cred_<tenant>_<provider>_<32 hex>``). A key value matches neither.
_KEY_REF = r"^(llm\.[A-Za-z0-9_-]+\.[A-Za-z0-9_]+|cred_\S+_[0-9a-f]{32})$"
_USD_STEP = Decimal("0.000001")


def is_house_claude_ref(key_ref: str | None) -> bool:
    """True for a reference to one of the operator's own Claude API keys.

    Either the provider reference ``llm.anthropic.<name>`` or a catalogued credential of
    the house tenant for ``anthropic``. A customer's credential is neither, so it is
    never counted here and never refused by the operator's limits.
    """
    if key_ref is None:
        return False
    if key_ref.startswith("llm.anthropic."):
        return True
    return (
        is_tenant_credential_ref(key_ref)
        and "_anthropic_" in key_ref
        and is_house_tenant(tenant_hint_from_ref(key_ref))
    )


class _Row(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ModelClaudeApiCreditKey(_Row):
    """One key of an account: its store reference and, when declared, its workspace id."""

    key_ref: str = Field(..., pattern=_KEY_REF)
    workspace_id: str | None = Field(default=None, min_length=1)


class ModelClaudeApiCreditAccount(_Row):
    """One Claude API account: its amount per month and its ordered keys."""

    monthly_usd: Decimal = Field(..., gt=0)
    reserve_usd: Decimal = Field(..., ge=0)
    cycle_anchor_at: AwareDatetime
    keys: tuple[ModelClaudeApiCreditKey, ...] = Field(..., min_length=1)


class ModelClaudeApiCreditCounter(_Row):
    """The one shared counter: its database, and how long a caller waits for it.

    ``database`` is ``<server identifier>/<database name>`` as Postgres itself reports
    them, not an address. The address comes from the process, so two processes can hold
    two; without this name each database would allow the whole limit. While it is unset
    no Claude API call is made.
    """

    connect_timeout_seconds: int = Field(..., ge=1)
    lock_timeout_ms: int = Field(..., ge=1)
    database: str | None = Field(default=None, pattern=r"^[0-9]+/[^/\s]+$")


class ModelClaudeApiCreditPrice(_Row):
    """The price of a model the pricing manifest does not carry."""

    input_usd_per_million: Decimal = Field(..., gt=0)
    output_usd_per_million: Decimal = Field(..., gt=0)


class ModelClaudeApiCreditsOverlay(_Row):
    """The accounts, their limits, the counter's waits and the work that gets the credit."""

    schema_version: int = 1
    month_days: int | None = Field(default=None, ge=1)
    counter: ModelClaudeApiCreditCounter | None = None
    accounts: dict[str, ModelClaudeApiCreditAccount] = Field(default_factory=dict)
    prices: dict[str, ModelClaudeApiCreditPrice] = Field(default_factory=dict)
    # Task class to the Claude backend tried first for it.
    routes: dict[str, str] = Field(default_factory=dict)
    # Task class to the Claude backend tried first only when no local server has a free place.
    routes_when_local_full: dict[str, str] = Field(default_factory=dict)
    # A prompt that holds one of these words never goes to a Claude backend.
    never_send: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _one_account_per_key(self) -> ModelClaudeApiCreditsOverlay:
        refs = Counter(k.key_ref for a in self.accounts.values() for k in a.keys)
        repeated = sorted(ref for ref, count in refs.items() if count > 1)
        if repeated:
            raise ValueError(f"key(s) declared more than once: {repeated}")
        strangers = [r for r in refs if not is_house_claude_ref(r)]
        if strangers:
            raise ValueError(f"not a house Claude API key reference: {strangers}")
        if (self.routes or self.routes_when_local_full) and not any(
            word.strip() for word in self.never_send
        ):
            raise ValueError("routes need never_send: the words no routed prompt holds")
        return self

    def account_of(self, key_ref: str | None) -> str | None:
        """The account ``key_ref`` spends, or None for a key no account declares."""
        return next(
            (
                name
                for name, account in self.accounts.items()
                if any(k.key_ref == key_ref for k in account.keys)
            ),
            None,
        )

    def ordered_keys(self) -> tuple[ModelClaudeApiCreditKey, ...]:
        """Every key, account by account."""
        return tuple(k for a in self.accounts.values() for k in a.keys)

    def withheld(self, prompt: str) -> bool:
        """True when ``prompt`` holds a word that keeps it off every Claude backend."""
        text = prompt.casefold()
        return any(w.strip().casefold() in text for w in self.never_send if w.strip())

    def daily_limit_usd(self, account: ModelClaudeApiCreditAccount) -> Decimal:
        if self.month_days is None:
            raise ValueError("month_days is not set")
        return (account.monthly_usd / self.month_days).quantize(
            _USD_STEP, rounding=ROUND_DOWN
        )

    def policy(self) -> ModelReviewBudgetPolicy:
        """The budget authority's policy: one limit per account, each day and each cycle."""
        if self.month_days is None or self.counter is None or not self.accounts:
            raise ValueError(
                "month_days, counter and accounts must all be set before a Claude API call"
            )
        accounts = self.accounts
        return ModelReviewBudgetPolicy(
            version=hashlib.sha256(self.model_dump_json().encode()).hexdigest()[:16],
            cycle_anchor_at=min(a.cycle_anchor_at for a in accounts.values()),
            aggregate_limit_usd=sum(
                (a.monthly_usd for a in accounts.values()), Decimal(0)
            ),
            pacing_reserve_usd=Decimal(0),
            key_limits={
                name: ModelReviewKeyLimit(
                    cycle_anchor_at=a.cycle_anchor_at,
                    allowance_usd=a.monthly_usd,
                    reserve_usd=a.reserve_usd,
                    daily_limit_usd=self.daily_limit_usd(a),
                )
                for name, a in accounts.items()
            },
            personas={
                CREDIT_PERSONA: ModelReviewPersonaPolicy(
                    tier=CREDIT_PERSONA, enforce_pacing=False
                )
            },
        )


__all__ = [
    "CREDIT_PERSONA",
    "OVERLAY_ID",
    "ModelClaudeApiCreditAccount",
    "ModelClaudeApiCreditCounter",
    "ModelClaudeApiCreditKey",
    "ModelClaudeApiCreditPrice",
    "ModelClaudeApiCreditsOverlay",
    "is_house_claude_ref",
]
