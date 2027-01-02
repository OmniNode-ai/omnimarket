# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Bifrost delegation config wire DTOs."""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from typing import Any, Final, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    TypeAdapter,
    model_validator,
)

from omnimarket.enums.enum_deployment_fact_kind import EnumDeploymentFactKind
from omnimarket.models.delegation.model_deployment_fact_marker import deployment_fact


class EnumDelegationBackendKind(StrEnum):
    """How a delegation backend is executed (OMN-20287, plan step 7)."""

    ENDPOINT = "endpoint"
    """An HTTP inference endpoint, posted verbatim through the call effect."""

    HARNESS = "harness"
    """A coding-agent harness CLI run by the coding-agent invoke effect.

    Allowed by the INV-064 amendment (RULING 2026-10-05T22:27:48Z, decision D1
    of the delegation canonical-workflow plan): internal surface and house
    tenant only, checked at routing and again at execution.
    """


class EnumDelegationHarness(StrEnum):
    """The harness a ``kind: harness`` backend runs (OMN-20287)."""

    CODEX = "codex"
    CLAUDE_GLM = "claude-glm"
    CLAUDE = "claude"
    LAB_AGENT = "lab-agent"
    GROK_BUILD = "grok-build"


class EnumDelegationBackendSurface(StrEnum):
    """Which caller surface may reach a backend (OMN-20287)."""

    ANY = "any"
    INTERNAL = "internal"


class EnumDelegationBackendTenantScope(StrEnum):
    """Which tenant may reach a backend (OMN-20287, INV-068)."""

    ANY = "any"
    HOUSE = "house"


class ModelDelegationShadowConfig(BaseModel):
    """Shadow routing comparison settings."""

    model_config = ConfigDict(frozen=True, extra="forbid", from_attributes=True)

    enabled: bool = Field(default=False, description="Whether shadow mode is active.")
    policy_version: str = Field(
        default="unknown",
        max_length=128,
        description="Human-readable version of the loaded shadow policy checkpoint.",
    )
    log_sample_rate: float = Field(
        default=1.0,
        ge=0.0,
        le=1.0,
        description="Fraction of requests to log shadow decisions for.",
    )
    comparison_logging_enabled: bool = Field(
        default=True,
        description="Whether to emit comparison events for shadow decisions.",
    )
    max_shadow_latency_ms: float = Field(
        default=5.0,
        ge=0.1,
        le=100.0,
        description="Maximum allowed latency for shadow policy evaluation (ms).",
    )
    shadow_label: Literal["SHADOW"] = Field(
        default="SHADOW",
        description="Label applied to all shadow comparison events.",
    )


class ModelDelegationFallbackPolicy(BaseModel):
    """Per-rule fallback behavior when backend attempts fail."""

    model_config = ConfigDict(frozen=True, extra="forbid", from_attributes=True)

    action: str = Field(
        ...,
        description="Action on backend failure: 'escalate_to_next_tier' or 'return_error'.",
    )
    max_retries: int = Field(
        default=1,
        ge=0,
        le=10,
        description="Maximum retry attempts across backends in this rule.",
    )
    on_exhaust: str = Field(
        default="return_error",
        description="Behavior when all retries are exhausted.",
    )


class ModelDelegationRoutingRule(BaseModel):
    """Routing rule from task class constraints to ordered backend IDs."""

    model_config = ConfigDict(frozen=True, extra="forbid", from_attributes=True)

    rule_id: UUID = Field(
        ..., description="Stable UUID for audit logging and provenance."
    )
    priority: int = Field(
        default=100,
        ge=0,
        description="Evaluation order - lower values evaluated first.",
    )
    task_class: str = Field(..., description="Task class this rule targets.")
    task_class_contract_version: str = Field(
        ...,
        description="Version of the task class contract this rule was authored against.",
    )
    backend_policy_version: str = Field(
        ...,
        description="Version of the backend policy applied by this rule.",
    )
    match_operation_types: tuple[str, ...] = Field(
        default_factory=tuple,
        description="Operation types this rule matches (empty = any).",
    )
    match_capabilities: tuple[str, ...] = Field(
        default_factory=tuple,
        description="Capabilities the request must declare (empty = any).",
    )
    latency_sla_ms: int | None = Field(
        default=None,
        ge=1,
        description="SLA latency constraint.",
    )
    cost_ceiling_usd_per_1k_tokens: float | None = Field(
        default=None,
        ge=0.0,
        description="Maximum allowed cost per 1K tokens for this rule's backends.",
    )
    backend_ids: tuple[str, ...] = Field(
        ...,
        min_length=1,
        description="Ordered backend IDs to try when this rule matches.",
        json_schema_extra=deployment_fact(EnumDeploymentFactKind.ROUTING_ORDER),
    )
    fallback_policy: ModelDelegationFallbackPolicy = Field(
        ...,
        description="Failover behavior when backends are exhausted.",
    )
    shadow_policy_id: UUID = Field(
        ..., description="Shadow policy UUID for A/B evaluation."
    )


class ModelDelegationBackendConfig(BaseModel):
    """Backend definition for the Bifrost delegation gateway."""

    model_config = ConfigDict(frozen=True, extra="forbid", from_attributes=True)

    explicit_pin_only: StrictBool = Field(
        default=False,
        description="Exclude from ordinary routing; execute only when explicitly pinned by backend id.",
    )

    backend_id: str = Field(
        ...,
        min_length=1,
        description="Stable human-readable slug.",
        json_schema_extra=deployment_fact(EnumDeploymentFactKind.BACKEND),
    )
    provider: str | None = Field(
        default=None,
        min_length=1,
        description=(
            "Declared provider identity for provenance. None is retained only for "
            "legacy config parsing; a provenance-capable route must declare it."
        ),
        json_schema_extra=deployment_fact(EnumDeploymentFactKind.PROVIDER),
    )
    endpoint_url_env: str | None = Field(
        default=None,
        description=(
            "Env var name holding the COMPLETE endpoint URL for local backends "
            "(incl. /v1/chat/completions). Resolved verbatim — no construction "
            "(OMN-13159 / OMN-12815)."
        ),
    )
    endpoint_url: str | None = Field(
        default=None,
        description="COMPLETE endpoint URL (incl. the full chat/completions path) populated by the deploy-time overlay, posted verbatim. Null for local backends until the overlay is applied.",
        json_schema_extra=deployment_fact(EnumDeploymentFactKind.ENDPOINT),
    )
    model_name: str | None = Field(
        default=None,
        description="Model identifier sent in outbound requests. Null for local backends resolved at deploy time.",
        json_schema_extra=deployment_fact(EnumDeploymentFactKind.MODEL_NAME),
    )
    api_key_env: str | None = Field(
        default=None,
        description=(
            "Legacy environment variable name holding the backend API key. "
            "Use secret_ref for new backends."
        ),
        json_schema_extra=deployment_fact(EnumDeploymentFactKind.SECRET_REF),
    )
    api_key_ref: str | None = Field(
        default=None,
        description=(
            "Legacy non-secret API-key reference. Use secret_ref for new backends."
        ),
        json_schema_extra=deployment_fact(EnumDeploymentFactKind.SECRET_REF),
    )
    secret_ref: str | None = Field(
        default=None,
        description=(
            "Logical secret reference resolved through the lane secret mapping "
            "and ProtocolSecretStore at the effect boundary."
        ),
        json_schema_extra=deployment_fact(EnumDeploymentFactKind.SECRET_REF),
    )
    extra_headers: dict[str, str] | None = Field(
        default=None,
        description="Optional static HTTP headers required by the backend provider.",
    )
    tier: str = Field(..., description="Routing tier: 'local' or 'frontier_api'.")
    timeout_ms: int = Field(
        default=30000,
        ge=100,
        le=600000,
        description="Per-backend HTTP timeout in milliseconds.",
    )
    max_tokens: int = Field(
        default=65536,
        ge=1,
        le=200000,
        description=(
            "Per-backend output-token budget/ceiling, resolved from the routing "
            "contract (overlay-overridable). Bounded by the backend model's "
            "context window. Local Qwen 128k backends carry 65536; cloud backends "
            "carry their real provider output ceiling (OMN-13161)."
        ),
    )
    max_grounded_input_tokens: int | None = Field(
        default=None,
        ge=1,
        description=(
            "OMN-18297 -- per-backend INPUT budget beyond which this backend's "
            "answers stop being reliably grounded in their own input. This is "
            "NOT the model's context window and is far below it: the lab's "
            "Qwen3.6-35B-A3B reports max_model_len 131072 and accepted an 18245-"
            "token prompt without complaint, then cited eight pull requests that "
            "occur nowhere in it. A prompt measured above this budget is not sent "
            "to this backend and is not truncated to fit -- the chain of "
            "responders escalates to the next rung, and the receipt records both "
            "the budget and the measured input. None means NOT DECLARED, which "
            "leaves the backend unbounded: no backend is silently assigned a "
            "budget nobody measured."
        ),
    )
    inline_reasoning_terminator: str | None = Field(
        default=None,
        min_length=1,
        description=(
            "OMN-18278: the backend serves a reasoning model and its server runs "
            "no reasoning parser, so response content may open with the model's "
            "reasoning, ended by this terminator. None means not declared: "
            "nothing is stripped at the response adapter."
        ),
    )
    capabilities: tuple[str, ...] = Field(
        default_factory=tuple,
        description="Capabilities this backend supports.",
    )
    supports_response_format_json_schema: bool = Field(
        default=False,
        description=(
            "OMN-18989 -- whether this backend honours OpenAI-style "
            "``response_format: {'type': 'json_schema', ...}`` structured "
            "output. Its own field rather than a member of ``capabilities`` "
            "above, deliberately: those are TASK capabilities that routing "
            "matches a class's ``required_capabilities`` against, and a "
            "provider-protocol feature put among them would make a task class "
            "able to require it, which is a different and wrong thing.\n\n"
            "False means NOT DECLARED and is the safe default. The directive "
            "is only sent to a backend that declares it, because asserting it "
            "at a provider that ignores it is the silent-fidelity class the "
            "request model refuses ``json_schema`` to avoid -- the caller "
            "believes it constrained the response when it did not -- and "
            "asserting it at one that REJECTS it turns a gradeable near-miss "
            "into an HTTP 400. Declare it only from a live probe of that "
            "backend, never by reading a vendor's documentation."
        ),
    )

    kind: EnumDelegationBackendKind = Field(
        default=EnumDelegationBackendKind.ENDPOINT,
        description=(
            "OMN-20287: how the backend is executed. ``endpoint`` (the default) "
            "is an HTTP inference endpoint; ``harness`` is a coding-agent CLI run "
            "by the coding-agent invoke effect, internal surface and house tenant "
            "only (INV-064 as amended by decision D1, INV-068)."
        ),
    )
    harness: EnumDelegationHarness | None = Field(
        default=None,
        description="OMN-20287: the harness a ``kind: harness`` backend runs. None for an endpoint.",
        # The harness names the vendor CLI the backend runs: a deployment's
        # choice, refused in a packaged config like any provider.
        json_schema_extra=deployment_fact(EnumDeploymentFactKind.PROVIDER),
    )
    surface: EnumDelegationBackendSurface = Field(
        default=EnumDelegationBackendSurface.ANY,
        description=(
            "OMN-20287: the caller surface allowed to reach this backend. A "
            "harness backend must declare ``internal``."
        ),
    )
    tenant_scope: EnumDelegationBackendTenantScope = Field(
        default=EnumDelegationBackendTenantScope.ANY,
        description=(
            "OMN-20287: the tenant allowed to reach this backend. A harness "
            "backend must declare ``house``: no customer reaches it (INV-068)."
        ),
    )

    @model_validator(mode="after")
    def _validate_backend_kind(self) -> ModelDelegationBackendConfig:
        """A harness backend is internal, house-only and has no endpoint or key."""
        if self.kind is EnumDelegationBackendKind.ENDPOINT:
            if self.harness is not None:
                msg = f"{self.backend_id}: harness is set on an endpoint backend"
                raise ValueError(msg)
            return self
        problems: list[str] = []
        if self.harness is None:
            problems.append("harness is not declared")
        if self.surface is not EnumDelegationBackendSurface.INTERNAL:
            problems.append("surface must be internal")
        if self.tenant_scope is not EnumDelegationBackendTenantScope.HOUSE:
            problems.append("tenant_scope must be house")
        if self.endpoint_url is not None or self.endpoint_url_env is not None:
            problems.append("a harness backend has no endpoint_url")
        if self.resolved_secret_ref is not None:
            problems.append(
                "a harness backend has no secret_ref; the harness owns its login"
            )
        if self.model_name is None and self.harness is not EnumDelegationHarness.CODEX:
            # Codex runs the account's configured default model; a model pin is
            # never passed to it. Every other harness names its model.
            problems.append("model_name is not declared")
        if (
            self.harness is EnumDelegationHarness.GROK_BUILD
            and not self.explicit_pin_only
        ):
            # OMN-28950: ordinary routing never picks it; a request pins it by id.
            problems.append("a grok-build backend must be explicit_pin_only")
        if problems:
            msg = f"{self.backend_id}: " + "; ".join(problems)
            raise ValueError(msg)
        return self

    @model_validator(mode="after")
    def _validate_secret_ref_fields(self) -> ModelDelegationBackendConfig:
        """Reject ambiguous canonical secret refs while allowing migration aliases."""
        canonical_refs = {
            value
            for value in (self.secret_ref, self.api_key_ref)
            if value is not None and value.strip()
        }
        if len(canonical_refs) > 1:
            msg = "secret_ref and api_key_ref must match when both are declared"
            raise ValueError(msg)
        return self

    @property
    def resolved_secret_ref(self) -> str | None:
        """Return the canonical non-secret reference for this backend."""
        return self.secret_ref or self.api_key_ref or self.api_key_env


class ModelDelegationCircuitBreakerConfig(BaseModel):
    """Circuit breaker settings applying to all Bifrost backends."""

    model_config = ConfigDict(frozen=True, extra="forbid", from_attributes=True)

    failure_threshold: int = Field(
        default=5,
        ge=1,
        le=100,
        description="Consecutive failures that open the circuit.",
    )
    window_seconds: int = Field(
        default=30,
        ge=1,
        le=3600,
        description="Cooldown duration after circuit opens, in seconds.",
    )


class ModelDelegationFailoverConfig(BaseModel):
    """Gateway-level failover settings."""

    model_config = ConfigDict(frozen=True, extra="forbid", from_attributes=True)

    max_attempts: int = Field(
        default=3,
        ge=1,
        le=10,
        description="Maximum backend attempts per request.",
    )
    backoff_base_ms: int = Field(
        default=500,
        ge=0,
        le=10000,
        description="Base exponential backoff delay in milliseconds.",
    )


# --------------------------------------------------------------------------
# Provider quota + saturation policy (OMN-16891)
# --------------------------------------------------------------------------


class EnumQuotaDisposition(StrEnum):
    """What to do with the tier that produced a quota response."""

    RETRYABLE = "retryable"
    """Transient throttle; the tier may retry, then escalate normally."""

    DISABLE_UNTIL_RESET = "disable_until_reset"
    """A periodic cap is spent. Disable until the provider's stated reset."""

    DISABLE_UNTIL_BILLING = "disable_until_billing"
    """No balance/package. No reset is coming — alert, never retry."""

    COOLDOWN = "cooldown"
    """A capacity refusal (OMN-20154): the provider is throttling this key now.

    Skip the key until the provider's ``Retry-After`` (header, then a delay in
    the message) or the rule's ``fallback_cooldown_seconds``, and take the next
    rung immediately. Unlike ``retryable`` it is recorded, so the NEXT
    delegation does not walk into the same throttle; unlike
    ``disable_until_reset`` it names no periodic window, only a short backoff.
    """


class EnumQuotaScope(StrEnum):
    """Which part of the quota key a rule's refusal bars (OMN-20154).

    The key is (tenant, credential_ref, provider, model). ``provider`` bars
    every model behind that credential, because the provider pools one counter
    across models (the z.ai Coding Plan). ``model`` bars only the model that
    answered, because the provider counts per model (for example the Gemini
    free tier). A provider's daily cap can have a wider scope than its throttle.
    """

    PROVIDER = "provider"
    MODEL = "model"


#: The coming key of a code rule: the IANA zone of a reset that states no offset.
NAIVE_RESET_TIMEZONE_KEY: Final[str] = "naive_reset_timezone"
_NAIVE_RESET_TIMEZONE: Final[TypeAdapter[ZoneInfo | None]] = TypeAdapter(
    ZoneInfo | None
)


class ModelQuotaCodeRule(BaseModel):
    """One provider error code and the disposition it maps to."""

    model_config = ConfigDict(frozen=True, extra="forbid", from_attributes=True)

    code: str = Field(..., description="Provider-native error code, as a string.")
    disposition: EnumQuotaDisposition = Field(...)
    reset_from: str | None = Field(
        default=None,
        description=(
            "How to source the reset instant. 'message_reset_timestamp' reads an "
            "absolute stamp the provider states inline (z.ai); "
            "'message_retry_delay' reads a relative 'retry in <N>s' delay "
            "(Gemini, OMN-16932); 'rate_limit_reset_milliseconds' reads "
            "X-RateLimit-Reset from response or error.metadata.headers. "
            "Anything else falls back to the cooldown."
        ),
    )
    fallback_cooldown_seconds: int = Field(
        default=0,
        ge=0,
        description="Cooldown applied when a declared reset cannot be parsed.",
    )
    alert: bool = Field(
        default=False,
        description="Whether this condition needs an operator, not a retry.",
    )
    scope: EnumQuotaScope = Field(
        default=EnumQuotaScope.PROVIDER,
        description=(
            "OMN-20154. Whether the refusal bars the whole provider behind the "
            "credential or only the model that answered."
        ),
    )
    alert_hint: str | None = Field(
        default=None,
        description=(
            "Operator-facing cause for this code, declared in the contract and "
            "appended verbatim to the verdict reason. Exists because a "
            "provider's own error text can name the wrong cause: z.ai 1113 "
            "reads 'Insufficient balance' but on a Coding-Plan key it means the "
            "request hit the pay-as-you-go surface (OMN-6790)."
        ),
    )

    @model_validator(mode="before")
    @classmethod
    def accept_forthcoming_zone(cls, data: Any) -> Any:
        """Check the coming zone key, then drop it (OMN-24676).

        Readers first: the field is not declared here, so no rule can carry it to a
        reader installed before this one. An unknown zone is refused, never dropped.
        """
        if not isinstance(data, Mapping) or NAIVE_RESET_TIMEZONE_KEY not in data:
            return data
        _NAIVE_RESET_TIMEZONE.validate_python(data[NAIVE_RESET_TIMEZONE_KEY])
        return {
            key: value for key, value in data.items() if key != NAIVE_RESET_TIMEZONE_KEY
        }


class ModelQuotaProviderRule(BaseModel):
    """Quota rules for one provider, matched by endpoint host."""

    model_config = ConfigDict(frozen=True, extra="forbid", from_attributes=True)

    provider_id: str = Field(...)
    match_endpoint_host: str = Field(...)
    codes: tuple[ModelQuotaCodeRule, ...] = Field(default_factory=tuple)
    required_path_prefix: str | None = Field(
        default=None,
        description=(
            "OMN-6790. When set, EVERY backend whose endpoint host matches "
            "``match_endpoint_host`` must carry an endpoint_url whose path "
            "starts with this prefix, or the config fails to load. Exists "
            "because one provider host can serve two different PRODUCTS on "
            "two path prefixes, and presenting our key to the wrong one is "
            "refused with an error that names the wrong cause (z.ai 429 code "
            "1113 'Insufficient balance' on /api/paas/v4 when the account "
            "holds a Coding Plan served only at /api/coding/paas/v4). The "
            "committed contract is already correct; this field makes a WRONG "
            "one un-loadable on the host that has it, which is the only place "
            "a stale installed build or a bad overlay can be caught."
        ),
    )
    required_path_prefix_hint: str | None = Field(
        default=None,
        description=(
            "Operator-facing explanation appended verbatim to the "
            "``required_path_prefix`` load failure, so the reader is told the "
            "cause instead of being sent to the provider's billing page."
        ),
    )


class ModelProviderQuotaPolicy(BaseModel):
    """Contract-declared reading of each provider's 429 responses.

    A 429 is not one failure class: a periodic cap, a billing gap, and an
    ordinary throttle all share the status line but need opposite handling.
    Declaring the mapping here keeps it swappable by overlay (OMN-13215).
    """

    model_config = ConfigDict(frozen=True, extra="forbid", from_attributes=True)

    schema_version: str = Field(...)
    default_disposition: EnumQuotaDisposition = Field(
        default=EnumQuotaDisposition.RETRYABLE,
        description="Applied when a provider match yields no explicit code entry.",
    )
    providers: tuple[ModelQuotaProviderRule, ...] = Field(default_factory=tuple)


class ModelTierSaturationRule(BaseModel):
    """Bounded-wait budget for one tier, and how much of it can run at once."""

    model_config = ConfigDict(frozen=True, extra="forbid", from_attributes=True)

    tier: str = Field(...)
    max_wait_ms: int = Field(..., ge=0)
    poll_interval_ms: int = Field(default=1000, ge=1)
    max_concurrent_generations: int = Field(
        default=1,
        ge=1,
        description=(
            "How many generations this tier's backends can serve AT ONCE "
            "(OMN-18349). The bounded wait above already says this tier can be "
            "saturated; this says by how little. It was prose in the overlay "
            "header -- 'one local endpoint serves both local-coder and "
            "local-heavy-reasoning and permits a SINGLE running generation' -- "
            "which no caller could read, so a probe that wanted to publish at "
            "the rate the tier can serve had to guess it. A caller that fans "
            "out wider than this number does not get parallelism; it gets a "
            "queue it cannot see, and every request in that queue spends its "
            "own execution budget waiting."
        ),
    )


class ModelSaturationPolicy(BaseModel):
    """Bounded-wait-then-escalate budgets per tier.

    Never queue on owned capacity indefinitely, and never skip to a metered
    tier while owned capacity is idle. A tier with no rule escalates
    immediately — there is no owned capacity worth waiting for.
    """

    model_config = ConfigDict(frozen=True, extra="forbid", from_attributes=True)

    schema_version: str = Field(...)
    default_max_wait_ms: int = Field(default=0, ge=0)
    tiers: tuple[ModelTierSaturationRule, ...] = Field(default_factory=tuple)


class ModelBifrostDelegationConfig(BaseModel):
    """Bifrost delegation gateway configuration."""

    model_config = ConfigDict(frozen=True, extra="forbid", from_attributes=True)

    config_version: str = Field(..., description="Semver config version.")
    schema_version: str = Field(
        ..., description="Schema identifier for this config format."
    )
    backends: tuple[ModelDelegationBackendConfig, ...] = Field(
        ...,
        min_length=1,
        description="Backend definitions with deployed endpoint URLs.",
    )
    routing_rules: tuple[ModelDelegationRoutingRule, ...] = Field(
        ...,
        min_length=1,
        description="Routing rules evaluated in ascending priority order.",
    )
    default_backends: tuple[str, ...] = Field(
        default_factory=tuple,
        description="Fallback backend IDs when no routing rule matches.",
        json_schema_extra=deployment_fact(EnumDeploymentFactKind.ROUTING_ORDER),
    )
    circuit_breaker: ModelDelegationCircuitBreakerConfig = Field(
        default_factory=ModelDelegationCircuitBreakerConfig,
        description="Circuit breaker settings applying to all backends.",
    )
    failover: ModelDelegationFailoverConfig = Field(
        default_factory=ModelDelegationFailoverConfig,
        description="Gateway-level failover settings.",
    )
    shadow_mode: ModelDelegationShadowConfig = Field(
        default_factory=ModelDelegationShadowConfig,
        description="Shadow mode configuration for delegation A/B testing.",
    )
    # OMN-16891: both blocks are OPTIONAL so an overlay or a test fixture that
    # omits them still validates, but the loaders that consume them fail loud
    # when they are absent from the committed contract (Rule 8) rather than
    # silently defaulting to "every 429 is retryable" / "never wait".
    provider_quota_policy: ModelProviderQuotaPolicy | None = Field(
        default=None,
        description="How each provider's 429 responses are classified.",
    )
    saturation_policy: ModelSaturationPolicy | None = Field(
        default=None,
        description="Per-tier bounded-wait budgets before escalating.",
    )


__all__: list[str] = [
    "EnumQuotaDisposition",
    "EnumQuotaScope",
    "ModelBifrostDelegationConfig",
    "ModelDelegationBackendConfig",
    "ModelDelegationCircuitBreakerConfig",
    "ModelDelegationFailoverConfig",
    "ModelDelegationFallbackPolicy",
    "ModelDelegationRoutingRule",
    "ModelDelegationShadowConfig",
    "ModelProviderQuotaPolicy",
    "ModelQuotaCodeRule",
    "ModelQuotaProviderRule",
    "ModelSaturationPolicy",
    "ModelTierSaturationRule",
]
