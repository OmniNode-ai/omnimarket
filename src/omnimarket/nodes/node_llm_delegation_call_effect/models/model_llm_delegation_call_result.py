# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Output model for the LLM delegation call effect node."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from omnibase_core.models.delegation.wire import ModelDelegationRawResponse
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr

from omnimarket.enums.enum_anthropic_stop_reason import EnumAnthropicStopReason
from omnimarket.enums.enum_cost_basis import EnumCostBasis
from omnimarket.enums.enum_cost_source import EnumCostSource
from omnimarket.enums.enum_delegation_failure_class import EnumDelegationFailureClass
from omnimarket.enums.enum_provider_finish_reason import EnumProviderFinishReason
from omnimarket.enums.enum_secret_source import EnumSecretSource
from omnimarket.enums.enum_usage_source import EnumUsageSource
from omnimarket.events.provider_quota import ModelProviderQuotaObserved
from omnimarket.models.delegation.local_credential_refusal import (
    ModelLocalCredentialRefusal,
)
from omnimarket.nodes.node_llm_delegation_call_effect.models.model_credential_slot_attempt import (
    ModelCredentialSlotAttempt,
)
from omnimarket.nodes.node_llm_delegation_call_effect.models.model_earlier_model_attempt import (
    ModelEarlierModelAttempt,
)
from omnimarket.nodes.node_llm_delegation_call_effect.models.model_reply_charge_evidence import (
    ModelReplyChargeEvidence,
)


class ModelLlmDelegationCallResult(BaseModel):
    """Result from HandlerLlmDelegationCall after one LLM API call attempt.

    On success, content and cost fields are populated. On failure, failure_class
    and error_message are populated and content is None.
    """

    model_config = ConfigDict(frozen=True, extra="forbid", from_attributes=True)

    _local_output_ceiling: int | None = PrivateAttr(default=None)

    def record_local_output_ceiling(self, tokens: int) -> None:
        """Carry the worker's budget to the local attempt recorder without changing the wire."""
        self._local_output_ceiling = tokens

    @property
    def local_output_ceiling(self) -> int | None:
        return self._local_output_ceiling

    _charge_evidence: ModelReplyChargeEvidence | None = PrivateAttr(default=None)

    def record_charge_evidence(self, evidence: ModelReplyChargeEvidence) -> None:
        """Carry what the reply said of its charge to the credit guard, off the wire (OMN-27099)."""
        self._charge_evidence = evidence

    @property
    def charge_evidence(self) -> ModelReplyChargeEvidence | None:
        return self._charge_evidence

    request_id: str
    success: bool
    file_tool_calls: tuple[dict[str, Any], ...] = ()
    """OMN-19998: every read-only file tool call the model made, with its result."""
    inference_posts: int = Field(default=0, ge=0)
    """OMN-26043: chat-completion POSTs this call sent, tool rounds included.

    0 on a result that never reached the POST (a refusal before the call, an
    unhealthy endpoint), which is "none sent", not a count to compare against.
    """

    # Populated on success
    content: str | None = None
    raw_response: ModelDelegationRawResponse | None = Field(
        default=None,
        description="Bounded provider message content captured before any extraction.",
    )
    reasoning_stripped_chars: int = Field(
        default=0,
        ge=0,
        description="Characters removed as leading inline reasoning by the adapter.",
    )
    output_hash: str | None = None
    tokens_in: int = 0
    tokens_out: int = 0
    # OMN-20910: cache usage the provider reported, None when it reported no
    # figure (never read as zero: a provider without a cache is not a miss).
    cache_read_tokens: int | None = None
    cache_write_5m_tokens: int | None = None
    cache_write_1h_tokens: int | None = None
    latency_ms: int = 0

    # Cost telemetry (populated on success from MEASURED API response)
    actual_cost_usd: Decimal = Decimal("0")
    opus_equivalent_cost_usd: Decimal = Decimal("0")
    savings_usd: Decimal = Decimal("0")
    # Token evidence only; cost provenance is carried separately by cost_basis.
    usage_source: EnumUsageSource = EnumUsageSource.UNKNOWN
    cost_basis: EnumCostBasis = EnumCostBasis.UNKNOWN
    # Which figure ``actual_cost_usd`` is: the charge the provider reported in
    # its usage accounting, or the provider's token counts times a price.
    cost_source: EnumCostSource = EnumCostSource.ESTIMATED
    # OMN-23413 AC35: which source priced this call (the provider's own list,
    # models.dev, or packaged configuration) and when that source was read
    # (ISO UTC; None for packaged configuration). Both None when unpriced.
    price_source: str | None = None
    price_read_at: str | None = None

    @property
    def cost_usage_source(self) -> EnumUsageSource:
        """Preserve the existing cost-source contracts at downstream boundaries."""
        return (
            EnumUsageSource.UNKNOWN
            if self.cost_basis is EnumCostBasis.UNKNOWN
            else EnumUsageSource.MEASURED
        )

    # OMN-23756: the cost the provider itself reported for this call in its
    # usage accounting (``usage.cost``), beside the cost booked from the
    # declared price. None when the provider reported none.
    provider_reported_cost_usd: Decimal | None = Field(default=None, ge=0)

    # OMN-18278: why the provider stopped generating, read off
    # ``choices[0].finish_reason``. ``LENGTH`` means the output-token budget ran
    # out mid-generation, so the text on ``content`` is a fragment of a thought
    # rather than a finished answer — a fact no content heuristic can recover
    # once the response is separated from its envelope. The bus-less local
    # dispatch port threads this into the quality gate, which vetoes acceptance
    # on it.
    #
    # ``ABSENT`` is the honest value for a failure result (no provider choice
    # was ever parsed) and for a backend that omits the field. It is a record
    # that no signal accompanied the response — never a claim that the response
    # completed.
    finish_reason: EnumProviderFinishReason = EnumProviderFinishReason.ABSENT

    # OMN-20910: the native Messages API's own stop reason, typed, so a parser
    # receives ``MAX_TOKENS`` as a cut reply and never a bare string. ``None``
    # on every OpenAI-compatible call (``finish_reason`` above carries theirs);
    # on a native call ``finish_reason`` is the equivalent mapped value.
    stop_reason: EnumAnthropicStopReason | None = None

    # OMN-20910: prompt-cache usage the provider measured. ``tokens_in`` is the
    # whole prompt (uncached + written + read); these say how much of it the
    # cache served. Zero on a call that does not use the native protocol.
    cache_creation_input_tokens: int = Field(default=0, ge=0)
    cache_creation_5m_input_tokens: int = Field(default=0, ge=0)
    cache_creation_1h_input_tokens: int = Field(default=0, ge=0)
    cache_read_input_tokens: int = Field(default=0, ge=0)

    # OMN-20154: the HTTP status the provider answered and its native error
    # code, so the attempt record built from this result can say what the
    # provider said. None when no HTTP response was received.
    http_status: int | None = Field(default=None, ge=100, le=599)
    provider_code: str | None = None
    # OMN-20154: this call's provider quota observation, for the caller to
    # deliver (the in-process port emits it to the provider_quota_state
    # projection). None for a call to an unmetered endpoint.
    quota_observation: ModelProviderQuotaObserved | None = None

    # Quality gate result
    quality_score: float | None = None
    quality_gate_passed: bool = True

    # Populated on failure
    failure_class: EnumDelegationFailureClass | None = None
    error_message: str | None = None

    # OMN-18696: the typed credential refusal, populated ONLY when this failure
    # is one. It is not a second copy of the class -- ``failure_class`` above is
    # built from ``credential_refusal.failure_class`` when one is present, so
    # the two cannot disagree. Callers that only read ``failure_class`` keep
    # working; the escalation ladder and the CLI read this for the reference
    # name, the remediation and the non-retryable verdict, none of which a
    # failure class alone can carry. ``None`` on every other failure and on
    # every success -- a refusal is a fact about a credential, never a default.
    credential_refusal: ModelLocalCredentialRefusal | None = None

    # Health probe outcome (informational)
    endpoint_healthy: bool = True

    # OMN-16419: the model id CONFIRMED served by the endpoint's own
    # GET /v1/models at call time, populated only when that probe succeeded and
    # matched ``request.model_id`` (the fail-closed guard in
    # HandlerLlmDelegationCall rejects the call before reaching here on a
    # mismatch). ``None`` means the probe found no evidence either way (e.g. a
    # cloud backend that doesn't expose this path) — callers fall back to the
    # configured name in that case, preserving OMN-8022's behavior. When set,
    # this is MORE TRUSTWORTHY attribution than the configured name alone and
    # should be preferred for event/receipt attribution.
    served_model_id: str | None = None

    # OMN-18079: the provider's own id for this generation (an OpenRouter
    # ``gen-...`` id, the chat completion ``id``), so the answering model can be
    # looked up at the provider. ``None`` when the provider returned none; it is
    # never filled from the requested model.
    provider_generation_id: str | None = None

    # OMN-19205: earlier calls of this same customer route that the provider
    # could not serve (a throttle, or an upstream outage inside a 200), in the
    # order they were tried. The model of THIS result is the one that answered
    # (or the last one tried, on a failure). Empty on every call that was not
    # re-resolved.
    earlier_model_attempts: tuple[ModelEarlierModelAttempt, ...] = ()

    # OMN-27099: the ordered-credential failover record. ``credential_slot`` is
    # the 1-based slot that answered (None on a failure or a single-credential
    # call); ``credential_slots_tried`` names every attempt in order. Slot
    # numbers and outcomes only: a key value has no field here.
    credential_slot: int | None = None
    credential_slots_tried: tuple[ModelCredentialSlotAttempt, ...] = ()

    # OMN-18695: WHERE the credential for this call was resolved from, and the
    # reference it was resolved by. Recorded because a resolver that reads the
    # right place is otherwise unobservable — a call authenticated from the
    # customer's own store and one authenticated from a leftover environment
    # variable produce identical output, and the difference is the whole point
    # of the local path.
    #
    # The VALUE is never carried and there is no field it could be carried in.
    # ``None`` on both is the honest record for an unauthenticated local
    # backend (no credential was resolved) and for a failure result built
    # before resolution was reached — never a claim that the store answered.
    secret_source: EnumSecretSource | None = None
    secret_ref: str | None = None
