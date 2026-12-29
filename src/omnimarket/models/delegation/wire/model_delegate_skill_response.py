# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Consumer-facing delegate-skill response model."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from typing import Any, Literal, Self
from uuid import UUID

from omnibase_core.enums.enum_delegation_content_verdict import (
    EnumDelegationContentVerdict,
)
from omnibase_core.enums.enum_delegation_operational_outcome import (
    EnumDelegationOperationalOutcome,
)
from omnibase_core.models.delegation.wire import (
    EnumDelegationTerminalFailureCause,
    EnumQualityScoreComparison,
    ModelDelegationBudgetEvidence,
    ModelDelegationBudgetRefusal,
    ModelDelegationContractEvidence,
    ModelDelegationOutputRefusal,
    ModelDelegationProvenance,
    ModelPremiumCounterfactual,
)
from omnibase_core.models.delegation.wire.model_quality_gate import (
    ModelQualityRuleEvaluation,
)
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ModelWrapValidatorHandler,
    PrivateAttr,
    field_validator,
    model_validator,
)

from omnimarket.delegation.deciding_cause import (
    is_gate_refusal,
    ladder_is_gate_decided,
)
from omnimarket.enums.enum_delegation_acceptance import (
    EnumDelegationAcceptanceDecision,
    EnumDelegationAcceptanceReason,
)
from omnimarket.enums.enum_delegation_attempt_kind import EnumDelegationAttemptKind
from omnimarket.enums.enum_delegation_end_of_ladder_reason import (
    EnumDelegationEndOfLadderReason,
)
from omnimarket.enums.enum_delegation_failure_class import EnumDelegationFailureClass
from omnimarket.enums.enum_delegation_stop_reason import EnumDelegationStopReason
from omnimarket.enums.enum_provider_finish_reason import EnumProviderFinishReason
from omnimarket.enums.enum_secret_source import EnumSecretSource
from omnimarket.enums.enum_usage_source import EnumUsageSource
from omnimarket.handlers.provider_secret_scrubbing import scrub_secrets
from omnimarket.models.delegation.credential_withheld_rung import (
    ModelCredentialWithheldRung,
)
from omnimarket.models.delegation.delegation_caller_lane import CALLER_LANE_PATTERN
from omnimarket.models.delegation.delegation_lineage import LINEAGE_KEYS
from omnimarket.models.delegation.delegation_ticket_id import TICKET_ID_PATTERN
from omnimarket.models.delegation.local_credential_refusal import (
    ModelLocalCredentialRefusal,
)
from omnimarket.models.delegation.wire.model_attempt_configuration import (
    ModelAttemptConfiguration,
)
from omnimarket.models.delegation.wire.model_attempt_rubric_verdict import (
    ModelAttemptRubricVerdict,
)
from omnimarket.models.delegation.wire.model_delegation_output_files import (
    ModelDelegationOutputFile,
    ModelDelegationOutputManifest,
)
from omnimarket.models.delegation.wire.model_quality_gate_record import (
    ModelQualityGateRecord,
)
from omnimarket.models.delegation.wire.model_response_source_attempt import (
    ModelResponseSourceAttempt,
)
from omnimarket.models.model_answer_limit_facts import (
    ANSWER_LIMIT_WIRE_KEYS,
    ModelAnswerLimitFacts,
)
from omnimarket.models.model_delegation_split_recombine import EnumDelegationSizeBand

# OMN-19436 first accepted ``finish_reason`` and ``truncated`` on attempts,
# and those two plus ``reasoning_preamble_rule`` on terminals, consumer-first.
# Both models are ``extra="forbid"``, so a consumer released before those
# fields existed would refuse every terminal carrying them and dead-letter
# it (OMN-18852). The wire-compatibility gate (OMN-18868) therefore requires a
# RELEASED consumer that decodes the new shape before the producer can merge.
#
# OMN-19436 now declares those keys as real fields below, so they are no
# longer discarded. The frozensets and before-validators remain the mechanism
# for accepting exactly the keys still awaiting their own declared fields;
# every other unknown key is still refused.
#
# OMN-19765 added ``substituted_from_backend_id`` the same way, then this
# same PR declares it as a real field below, so it is not listed here: the
# frozenset holds only keys still awaiting their own declared field.
#
# OMN-20154 now declares ``provider_id``, ``http_status`` and ``provider_code``
# as real attempt fields below. They retain the provider facts stamped by the
# producer and are no longer listed among the forthcoming keys.
#
# OMN-20165 declared ``rubric_verdict`` as a recorded-only field below.
#
# OMN-20168 declared the attempt lineage and placement fields below.
#
# OMN-19855 adds ``backend_pinned``: true on the attempt whose backend the
# request's ``backend_id`` pin chose, so a pinned run's tier entry is not read
# as a weighted spread draw. The producer and the declared field land in the
# change after the release that carries this consumer.
#
# OMN-20717 declared ``usage_source`` on the attempt and ``cost_measured`` on
# the metrics below, after the release that carried their consumer-first keys.
#
# OMN-20168 declared ``configuration`` on the attempt below, after omniclaude's
# pin carried the consumer that dropped it.
#
# OMN-19996 adds ``secret_ref``: the key reference a customer-key rung ran on.
# The deployed delegation terminal carries none, so a later change declares
# the field and has both dispatch ports fill it per attempt, after a release
# carrying this consumer reaches omniclaude's pin.
#
# OMN-21842 declared ``gate_record`` below (step 2 of its two-PR delivery,
# after omniclaude's pin carried the consumer that accepted it), so it is no
# longer listed here.
#
# OMN-22224 adds ``duration_ms``: how long a rung took, 0 for a rung never
# sent. This consumer-first step 1 of 2 accepts and drops it; a later change
# declares the field once omniclaude's pin carries this consumer.
#
# OMN-22474 declared ``secret_ref`` below (step 2 of OMN-19996's two-PR
# delivery), so it is no longer listed here.
#
# OMN-26043 adds ``inference_posts`` and ``file_tool_calls``: the chat-completion
# POSTs a rung sent and each read-only file tool call it made (OMN-19998). The
# C14 routing check counts POSTs against rungs and could not tell a tool round
# from a call nothing recorded. This consumer accepts and drops them first (step
# 1 of 2, OMN-18868 consumer-first); a later change declares the fields once
# omniclaude's pin carries this consumer.
#
# OMN-27977 declared ``inference_posts`` and ``file_tool_calls`` below (step 2 of
# OMN-26043's two-PR delivery, after omniclaude's pin carried the consumer that
# accepted them), so they are no longer listed here.
#
# OMN-21313 adds ``endpoint_source``, the declared source that supplied the rung's
# endpoint, under the same consumer-first order.
_FORTHCOMING_ATTEMPT_KEYS: frozenset[str] = frozenset(
    {"backend_pinned", "duration_ms", "endpoint_source"}
)
# OMN-20274: the savings baseline keys omnimarket#3172 (OMN-19969) declares.
_FORTHCOMING_BASELINE_RESPONSE_KEYS: frozenset[str] = frozenset(
    {"baseline_source", "baseline_state"}
)
# OMN-20383 declared ``command_id`` as a real terminal field below, so it is no
# longer listed here: the set holds only terminal keys still awaiting their own
# declared field.
#
# OMN-19437 AC1 declared ``trace_id`` and ``span_id`` as real terminal fields
# below, so they are no longer listed here either.
#
# Response-source provenance is declared after its consumer-first release.
#
# OMN-21344 declared ``budget_source`` as a real terminal field below, after
# omniclaude's pin carried the consumer that accepted it, so the set is empty
# until the next consumer-first terminal key.
#
# OMN-27099 adds ``credential_slot`` and ``credential_slots_tried``: the slot of a
# backend's ordered credentials that answered and each slot tried. This consumer
# accepts and drops them first (step 1 of 2, OMN-18868 consumer-first); a later
# change declares the fields once omniclaude's pin carries this consumer.
_FORTHCOMING_TERMINAL_KEYS: frozenset[str] = frozenset(
    {"credential_slot", "credential_slots_tried"}
)
# Accept the next receiver's keys without declaring producer fields. Keep the
# construction-failure distinction privately: its failed topic can preserve a
# true gate flag, and its absent score must not become a measured zero.
_FORTHCOMING_CONSTRUCTION_KEYS: frozenset[str] = frozenset(
    {
        "operational_outcome",
        "content_verdict",
        "terminal_failure_reason",
        "rule_evaluations",
    }
)
_CONSTRUCTION_FAILED = "terminal_construction_failed"


def _without_forthcoming_keys(data: Any, keys: frozenset[str]) -> Any:
    """Drop the named forthcoming keys from a raw payload, and nothing else."""
    if not isinstance(data, dict) or keys.isdisjoint(data):
        return data
    return {key: value for key, value in data.items() if key not in keys}


def _accept_answer_limit_facts(data: Any, declared: Mapping[str, object]) -> Any:
    """Check the two answer-limit facts, then drop the ones this class does not declare.

    OMN-28664, consumer first: no producer writes them yet, and a consumer released
    before this one forbids them. A bad or half pair is refused, never dropped.
    """
    if not isinstance(data, Mapping) or ANSWER_LIMIT_WIRE_KEYS.isdisjoint(data):
        return data
    ModelAnswerLimitFacts.model_validate(dict(data))
    undeclared = ANSWER_LIMIT_WIRE_KEYS - declared.keys()
    return {key: item for key, item in data.items() if key not in undeclared}


#: The terminal key that carries the ticket a delegation worked (OMN-19514).
#: The request carries it in ``metadata`` under the same name.
TICKET_ID_WIRE_KEY = "ticket_id"

#: The terminal keys that name who issued a delegation (OMN-19860): the caller's
#: ledger lane (the request carries it in ``metadata`` under the same name) and
#: the caller's session (the request's own ``session_id``).
CALLER_LANE_WIRE_KEY = "caller_lane"
SESSION_ID_WIRE_KEY = "session_id"
_CALLER_IDENTITY_WIRE_KEYS: frozenset[str] = frozenset(
    {CALLER_LANE_WIRE_KEY, SESSION_ID_WIRE_KEY}
)


#: The terminal keys that echo a client call's admission and identity (OMN-21098,
#: plan TB.3): whether it was admitted, the mode it ran under, and the call key
#: and request fingerprint the client verdict compute compares with its own.
CLIENT_CALL_ECHO_WIRE_KEYS: frozenset[str] = frozenset(
    {"admitted", "effective_mode", "client_call_key", "request_fingerprint"}
)


class ModelDelegateSkillAttemptRecord(BaseModel):
    """One tier/backend attempt in a delegation's escalation ladder (OMN-14063).

    Populated for the bus-less local dispatch path from the per-attempt list
    ``LocalDelegationDispatchPort.dispatch`` already builds internally; prior to
    OMN-14063 that list was computed but never threaded onto the typed response,
    so a local->cloud escalation (e.g. triggered by a flaky health probe) was
    invisible to the caller — visible only by grepping the capture-file log.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    tier: str = Field(...)
    backend_id: str = Field(...)
    model_id: str = Field(...)
    quality_gate_passed: bool = Field(...)
    quality_score: float | None = Field(default=None)
    cost_usd: float = Field(default=0.0, ge=0.0)
    # OMN-20717: whether this rung's cost was measured, estimated or unknown,
    # as the transport reported it. None when no source reached this record
    # (a skipped rung, or a producer that does not report one).
    usage_source: EnumUsageSource | None = Field(default=None)
    # OMN-19436: retain the provider's stop reason on each rung.
    finish_reason: EnumProviderFinishReason | None = Field(
        default=None,
        description=(
            "How the provider said generation stopped, as this rung observed "
            "it. None when the rung produced no response at all (a failed "
            "call). 'absent' when a response arrived but no stop reason "
            "reached this record, which is the bus path's success case today."
        ),
    )
    truncated: bool = Field(
        default=False,
        description=(
            "Whether the output-token budget cut this rung's response short. "
            "Derived from finish_reason and refused when it disagrees."
        ),
    )
    failure_class: str | None = Field(
        default=None,
        description="Transport failure_class (e.g. 'model_unavailable') when this "
        "attempt was skipped/failed before inference ran; None for a quality-gate "
        "verdict or a successful attempt.",
    )
    error_message: str = Field(
        default="",
        description="Why this tier was skipped/failed, e.g. 'endpoint <url> failed "
        "health probe' — the same reason previously visible only in the capture log.",
    )
    # OMN-20154: which provider the rung called and what it answered, so a
    # capacity storm is countable per provider from the durable row. None
    # when the rung made no provider call.
    provider_id: str | None = Field(
        default=None,
        description="Quota domain of the endpoint called (zai, openrouter, google-gemini, host:<host>).",
    )
    http_status: int | None = Field(
        default=None,
        ge=100,
        le=599,
        description="HTTP status the provider answered; None when none was received.",
    )
    provider_code: str | None = Field(
        default=None,
        description="Provider-native error code (z.ai 1302, RESOURCE_EXHAUSTED).",
    )
    # OMN-22474: the customer key this rung ran on, so a run that used keys X
    # then Y moves both keys' last_used_at. A reference, never a value; left out
    # of the dump when absent, so a run with no customer key serialises as before.
    secret_ref: str | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description="Minted tenant key reference this rung ran on; absent otherwise.",
    )
    # OMN-27977: the chat-completion POSTs this rung sent and each read-only file
    # tool call it made (OMN-26043), so a reader can tell a tool round from a call
    # nothing recorded. Left out of the dump when absent: absent is "not
    # measured", never a zero to compare against.
    inference_posts: int | None = Field(
        default=None,
        ge=0,
        exclude_if=lambda value: value is None,
        description="Chat-completion POSTs this rung sent; absent when not measured.",
    )
    file_tool_calls: list[dict[str, Any]] | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description="Each read-only file tool call this rung made; absent when not measured.",
    )
    # OMN-21842: what this rung's gate decision evaluated, skipped and failed and
    # the rule that decided, keyed by correlation id and attempt index. Left out of
    # the dump when absent, so an attempt no gate judged serialises as before.
    gate_record: ModelQualityGateRecord | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description="The port-path quality-gate decision record; absent when no gate judged this attempt.",
    )
    # OMN-16932: the accept/climb verdict for this rung, carried onto the
    # CONSUMER-facing terminal rather than left in orchestrator-internal state.
    # The ticket exists because an escalation past a working free rung was
    # invisible here: a reader could see that a later rung ran and had to infer
    # why the earlier one was abandoned. ``None`` means this attempt never
    # reached an accept/climb decision (a transport skip on the bus-less path),
    # which is a different fact from "it was rejected" and is typed as such.
    acceptance_decision: EnumDelegationAcceptanceDecision | None = Field(
        default=None,
        description="Whether this rung's response was accepted or the ladder climbed past it.",
    )
    acceptance_reason: EnumDelegationAcceptanceReason | None = Field(
        default=None,
        description="Typed reason for the accept/climb decision on this rung.",
    )
    # OMN-18297: the two numbers a reader needs to judge an over-budget climb.
    # Recorded as a PAIR: a measurement with no budget beside it, or a budget
    # with no measurement, is not evidence that the comparison happened.
    input_tokens_measured: int | None = Field(
        default=None,
        ge=0,
        description=(
            "Input size measured before the call, in the same character-derived "
            "units the budget is declared in (OMN-18297). None when no budget "
            "comparison was performed on this rung."
        ),
    )
    input_token_budget: int | None = Field(
        default=None,
        ge=1,
        description=(
            "The backend's contract-declared max_grounded_input_tokens at the "
            "moment of the comparison (OMN-18297). None when the backend "
            "declares no budget, which means NOT DECLARED, never unlimited."
        ),
    )
    # OMN-18889: three facts the local dispatch port has always appended to
    # its per-rung record and this model has never declared. They reached the
    # CLI response anyway, because that payload is assembled as raw dicts and
    # never validated against this model -- so the omission was invisible
    # until the ladder was routed through the typed terminal projection, where
    # `extra="forbid"` refused the whole evidence write and the row silently
    # did not materialize. They are declared here rather than dropped at the
    # producer: each one is the reason a rung was refused, which is the single
    # most useful thing on a rung.
    acceptance_detail: str = Field(
        default="",
        description=(
            "Human-readable detail behind the accept/climb decision, e.g. the "
            "measured score against the required bar."
        ),
    )
    rubric_verdict: ModelAttemptRubricVerdict | None = Field(
        default=None,
        description="Recorded class rubric verdict; decides nothing. None when no gate judged this attempt.",
    )
    reasoning_preamble_rule: str | None = Field(
        default=None,
        description=(
            "Which declared rule found the seam between a leaked reasoning "
            "scratchpad and the answer (OMN-18379). None when no segmentation "
            "was attempted on this rung."
        ),
    )
    reasoning_preamble: str = Field(
        default="",
        description=(
            "What was removed from in front of the answer before any check "
            "ran (OMN-18379), retained so a refusal can be audited against "
            "exactly the text that was judged."
        ),
    )
    substituted_from_backend_id: str | None = Field(
        default=None,
        description=(
            "OMN-19765: the pinned or house backend_id the local BYOK route "
            "(``substitute_local_byok_route``) replaced to produce THIS "
            "attempt's backend_id, carried verbatim from "
            "``ModelResolvedDelegationBackend``. None when no substitution "
            "occurred. Lets a caller's pin check tell a BYOK-substituted "
            "first attempt apart from a real escalation off the pinned rung."
        ),
    )

    # OMN-20168: lineage and placement of this rung within the delegation.
    attempt_id: UUID | None = Field(
        default=None, description="Stable identity of this delegation attempt."
    )
    attempt_kind: EnumDelegationAttemptKind | None = Field(
        default=None, description="How this attempt relates to earlier work."
    )
    parent_attempt_id: UUID | None = Field(
        default=None, description="Earlier attempt from which this attempt arose."
    )
    split_id: UUID | None = Field(
        default=None, description="Split that produced the unit or recombine check."
    )
    host: str | None = Field(
        default=None,
        min_length=1,
        description="Hostname of the endpoint for this attempt.",
    )
    size_band: EnumDelegationSizeBand | None = Field(
        default=None,
        description="Size band of the attempted work; None when the class declares no thresholds.",
    )
    configuration: ModelAttemptConfiguration | None = Field(
        default=None,
        description="Call parameters and context strategy this attempt was sent with.",
    )

    @model_validator(mode="after")
    def refuse_a_lineage_that_contradicts_the_attempt_kind(self) -> Self:
        """OMN-20168: a declared kind must agree with its lineage."""
        kind = self.attempt_kind
        if kind is None:
            return self
        if self.attempt_id is None:
            raise ValueError(f"{kind.value} requires attempt_id")
        if self.parent_attempt_id == self.attempt_id:
            raise ValueError(
                f"{kind.value} forbids parent_attempt_id equal to attempt_id"
            )
        if kind is EnumDelegationAttemptKind.FIRST_TRY:
            if self.parent_attempt_id is not None:
                raise ValueError(f"{kind.value} forbids parent_attempt_id")
        elif self.parent_attempt_id is None:
            raise ValueError(f"{kind.value} requires parent_attempt_id")
        if kind in (
            EnumDelegationAttemptKind.FIRST_TRY,
            EnumDelegationAttemptKind.WHOLE_ESCALATION,
            EnumDelegationAttemptKind.CONFIG_SWAP,
        ):
            if self.split_id is not None:
                raise ValueError(f"{kind.value} forbids split_id")
        elif self.split_id is None:
            raise ValueError(f"{kind.value} requires split_id")
        return self

    @model_validator(mode="before")
    @classmethod
    def accept_forthcoming_keys(cls, data: Any) -> Any:
        """Decode an attempt from a producer one release ahead (OMN-19436)."""
        data = _accept_answer_limit_facts(data, cls.model_fields)
        return _without_forthcoming_keys(data, _FORTHCOMING_ATTEMPT_KEYS)

    @property
    def stop_reason(self) -> EnumDelegationStopReason | None:
        """Why this rung's answer ended, read from its finish reason and failure class.

        Not a wire field: a pinned consumer refuses a key it does not know, so the
        value is derived here and carried to the receipt only after a consumer that
        accepts the key lands (the wire gate's consumer-first order).
        """
        failure = (self.failure_class or "").lower()
        if "timeout" in failure or "timed_out" in failure:
            return EnumDelegationStopReason.TIMEOUT
        reason = self.finish_reason
        if reason is None or reason == EnumProviderFinishReason.ABSENT:
            return None
        if reason == EnumProviderFinishReason.LENGTH:
            return EnumDelegationStopReason.MAX_TOKENS
        if reason == EnumProviderFinishReason.STOP:
            return EnumDelegationStopReason.END_TURN
        return EnumDelegationStopReason.OTHER

    @model_validator(mode="before")
    @classmethod
    def derive_truncated_from_the_stop_reason(cls, data: Any) -> Any:
        """Fill ``truncated`` from ``finish_reason`` when the producer omitted it."""
        if not isinstance(data, dict) or "truncated" in data:
            return data
        reason = data.get("finish_reason")
        return {
            **data,
            "truncated": reason is not None
            and str(getattr(reason, "value", reason))
            == EnumProviderFinishReason.LENGTH,
        }

    @model_validator(mode="after")
    def refuse_a_flag_that_contradicts_the_stop_reason(self) -> Self:
        """A truncation flag set beside the stop reason must agree with it."""
        expected = self.finish_reason is EnumProviderFinishReason.LENGTH
        if self.truncated != expected:
            reason = self.finish_reason.value if self.finish_reason else None
            msg = (
                f"truncated={self.truncated} contradicts finish_reason={reason}: "
                "only a 'length' stop reason is a truncation"
            )
            raise ValueError(msg)
        return self


class ModelDelegateSkillResponseMetrics(BaseModel):
    """Cost and latency metrics for a delegation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    tokens_to_compliance: int = Field(default=0, ge=0)
    compliance_attempts: int = Field(default=0, ge=0)
    cost_usd: float = Field(default=0.0, ge=0.0)
    cost_measured: bool | None = Field(
        default=None,
        description=(
            "OMN-20717: whether cost_usd was measured. True when at least one "
            "attempt's cost was measured, False when attempts reported a usage "
            "source and none was measured (the call was not priced, so a zero "
            "cost_usd means unknown, not free). None when no attempt reported a "
            "source; cost_usd is then taken as given."
        ),
    )
    cost_savings_usd: float | None = Field(default=None, ge=0.0)
    frontier_costs_usd: dict[str, float] = Field(default_factory=dict)
    premium_counterfactual: ModelPremiumCounterfactual | None = Field(
        default=None,
        description=(
            "Pinned premium counterfactual {model, price, as_of, tokens, cost} "
            "(OMN-13355). cost_savings_usd = counterfactual_cost_usd - cost_usd."
        ),
    )
    latency_ms: int = Field(default=0, ge=0)

    @model_validator(mode="after")
    def total_covers_the_reported_tokens(self) -> Self:
        """OMN-27692: readers take total_tokens; a producer that sent none gets one.

        An unset total is filled once, here, from input and output (a producer
        with cache counts sends the total itself), so no reader adds input and
        output on its own.
        """
        if self.total_tokens == 0 and self.input_tokens + self.output_tokens:
            object.__setattr__(
                self, "total_tokens", self.input_tokens + self.output_tokens
            )
        return self


class ModelDelegateSkillResponse(BaseModel):
    """Typed delegation result returned to requesting adapters."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    _terminal_construction_failed: bool = PrivateAttr(default=False)

    @property
    def terminal_construction_failed(self) -> bool:
        """Decoded failure evidence, private to this consumer release."""
        return self._terminal_construction_failed

    def retain_terminal_construction_failure(self, failed: bool) -> Self:
        """Keep decode evidence without adding a producer field."""
        self._terminal_construction_failed = failed
        return self

    status: Literal["completed", "failed", "timeout"] = Field(...)
    # OMN-19013: the typed pair Core reserves for a terminal whose carrier failed
    # validation. Declared together or not at all; see the validator below.
    operational_outcome: EnumDelegationOperationalOutcome | None = Field(default=None)
    content_verdict: EnumDelegationContentVerdict | None = Field(default=None)
    terminal_failure_reason: str | None = Field(default=None)
    correlation_id: UUID = Field(...)
    task_type: str = Field(...)
    # string-id-ok: tenant_id is a named tenant identifier (slug), not a UUID.
    # OMN-14485: the terminal event `delegate-skill-completed.v1` is auto-published
    # from this response, and node_projection_delegation reads the row's tenant
    # from that terminal. Before this field the response could not carry the
    # request-resolved tenant, so the terminal was tenant-less and every row fell
    # back to the 'omninode' column default -- a LIVE NO-OP for tenant-carry on the
    # merged multitenant write-path (OMN-14208 epic). None means no tenant was
    # resolved (request tenant_id absent AND ONEX_TENANT_ID unset); the projection
    # then applies the column default. The verified value is resolved upstream and
    # via the ONEX_TENANT_ID interim (OMN-14058), never self-reported here.
    tenant_id: str | None = Field(
        default=None,
        description=(
            "Multi-tenant isolation identifier carried onto the terminal event so "
            "the delegation_events projection row stamps a real tenant. None means "
            "the 'omninode' column default applies."
        ),
    )
    provenance: ModelDelegationProvenance | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description=(
            "Typed request provenance carried unchanged onto the terminal event. "
            "None is explicit legacy/unclassified provenance."
        ),
    )
    secret_source: EnumSecretSource | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description=(
            "OMN-18695. Where the provider credential for this delegation was "
            "resolved from. 'store' means the customer's own local secret "
            "store answered the contract-declared reference. Omitted for an "
            "unauthenticated backend, which is the honest record of 'no "
            "credential was resolved' rather than a false claim of a store "
            "read. The VALUE is never carried."
        ),
    )
    secret_ref: str | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description=(
            "The secret REFERENCE the credential was resolved by -- a name the "
            "routing authority already publishes, safe to log and display. "
            "Paired with secret_source so a receipt says which key was used "
            "and from where, without ever carrying the key."
        ),
    )
    provider: str = Field(default="")
    model_name: str = Field(default="")
    model_cloud_baseline: str = Field(default="")
    baseline_source: Literal[
        "session_model", "overlay", "store", "most_used", "fixed_default"
    ] = Field(default="fixed_default")
    baseline_state: Literal["RESOLVED", "BASELINE_UNRESOLVED"] = Field(
        default="RESOLVED"
    )
    pricing_manifest_version: int = Field(default=0, ge=0)
    prompt_text: str = Field(default="")
    response: str = Field(
        default="",
        description=(
            "OMN-21088: the final answer only, on every output mode. No reasoning "
            "block, no answer header, no leading or trailing blank lines."
        ),
    )
    # Consumer first: v0.4.313 forbids the response_reasoning wire key.
    # Retain it for in-process callers while accepting a future producer's
    # key, without emitting it until a consumer carrying this decoder releases.
    # Durable reasoning continues to use attempts[].reasoning_preamble.
    _response_reasoning: str = PrivateAttr(default="")

    @property
    def response_reasoning(self) -> str:
        """Removed reasoning for in-process callers; not a new wire field."""
        return self._response_reasoning

    @property
    def failed_acceptance_declared(self) -> bool:
        """True when the terminal records its own failed acceptance (OMN-21607)."""
        return declares_failed_acceptance(self)

    def retain_response_reasoning(self, reasoning: str) -> Self:
        """Attach in-process evidence without changing the frozen wire fields."""
        self._response_reasoning = reasoning
        return self

    @model_validator(mode="wrap")
    @classmethod
    def retain_response_reasoning_without_emitting_it(
        cls, data: Any, handler: ModelWrapValidatorHandler[Self]
    ) -> Self:
        if not isinstance(data, Mapping) or "response_reasoning" not in data:
            return handler(data)
        reasoning = data["response_reasoning"]
        if not isinstance(reasoning, str):
            raise ValueError("response_reasoning must be a string")
        return handler(
            {key: value for key, value in data.items() if key != "response_reasoning"}
        ).retain_response_reasoning(reasoning)

    # OMN-28293: None is a completed code answer that no test ran.
    quality_gate_passed: bool | None = Field(default=False)
    # None means the terminal was never scored. A terminal whose construction
    # failed carries None on purpose: a graded zero would read as a measured
    # failing score (OMN-19013).
    quality_score: float | None = Field(default=None, ge=0.0, le=1.0)
    required_quality_bar: float | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        ge=0.0,
        le=1.0,
        description="Authoritative minimum quality score applied to this result.",
    )
    score_vs_required_bar: EnumQualityScoreComparison | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description="Typed comparison between quality_score and its required bar.",
    )
    failed_acceptance_criteria: tuple[str, ...] = Field(
        default=(),
        exclude_if=lambda value: not value,
        description="Authoritative quality-gate criteria that rejected this result.",
    )
    rule_evaluations: tuple[ModelQualityRuleEvaluation, ...] = Field(
        default=(),
        exclude_if=lambda value: not value,
        description="Authoritative per-rule quality-gate evaluations.",
    )
    terminal_failure_cause: EnumDelegationTerminalFailureCause | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description="Stable machine-readable terminal failure cause, when known.",
    )
    response_contract_evidence: ModelDelegationContractEvidence | None = Field(
        default=None,
        description=(
            "Observed response-contract delivery and validation evidence. Present "
            "for every contract-governed terminal."
        ),
    )
    budget_evidence: ModelDelegationBudgetEvidence | None = Field(
        default=None,
        description=(
            "Requested and resolved execution budget for a dispatched terminal. "
            "An omitted CLI timeout is explicit null inside this evidence."
        ),
    )
    budget_refusal: ModelDelegationBudgetRefusal | None = Field(
        default=None,
        description=(
            "Typed pre-dispatch timeout refusal. It is present instead of "
            "budget_evidence when no execution was dispatched."
        ),
    )
    output_refusal: ModelDelegationOutputRefusal | None = Field(
        default=None,
        description=(
            "Typed refusal when the declared output contract cannot locate a "
            "safe customer deliverable."
        ),
    )
    # OMN-19599 (OMN-19602 step 2 of 2): present only on a completed terminal
    # whose request declared output files. Step 1 (OMN-19600, v0.4.225) taught
    # this model to decode both keys, so the wire compatibility gate accepts
    # declaring them. ``exclude_if`` keeps every other terminal byte-identical.
    output_manifest: ModelDelegationOutputManifest | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description=(
            "Exactly which declared files the delegation produced (path, kind, "
            "sha256, size, artifact ref) and which it refused, with a digest "
            "over the entries. Present only when the request declared outputs."
        ),
    )
    output_files: tuple[ModelDelegationOutputFile, ...] | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description=(
            "The accepted files with their content, in declaration order, "
            "each matching its output_manifest entry. Present only when the "
            "request declared outputs."
        ),
    )
    preamble_chars: int | None = Field(
        default=None,
        ge=0,
        description=(
            "Raw provider-response characters removed before response is returned. "
            "The response field contains only the extracted deliverable."
        ),
    )
    quality_gates_failed: list[str] = Field(default_factory=list)
    metrics: ModelDelegateSkillResponseMetrics = Field(
        default_factory=ModelDelegateSkillResponseMetrics,
    )
    # OMN-18696: the typed credential refusal from the local path, when the
    # terminal was one. Populated only for a credential refusal -- ``None`` for
    # every other terminal, success or failure, so its presence IS the fact that
    # this delegation was refused on a credential rather than failed on a
    # provider. ``error_message`` above carries the same refusal as prose for a
    # human; this carries the reference name, the remediation and the
    # non-retryable verdict as fields a skill can branch on without parsing.
    credential_refusal: ModelLocalCredentialRefusal | None = Field(
        default=None,
        description="Typed credential refusal, when the terminal was one.",
    )
    # OMN-18696 (second pass): a SIBLING of the field above and deliberately
    # not the same field. That one says this delegation was REFUSED on a
    # credential. This one says a cheaper rung was never attempted because the
    # credential it declares does not resolve -- the run may have failed for an
    # entirely unrelated reason, or, in principle, for none. Folding the two
    # together would report a quality failure as a credential refusal, which is
    # what ``test_a_non_credential_failure_carries_no_refusal_key`` exists to
    # stop. Populated only on a FAILED terminal: a run that succeeded on a
    # cheaper rung has nothing to tell the customer about a rung it never
    # needed.
    credential_withheld: ModelCredentialWithheldRung | None = Field(
        default=None,
        description=(
            "A ladder rung skipped because its declared credential does not "
            "resolve, when a failed terminal had one."
        ),
    )
    error_message: str = Field(default="")
    escalation_count: int = Field(
        default=0,
        ge=0,
        description="Number of up-tier escalations before the terminal attempt "
        "(OMN-14063). 0 means the first-resolved tier answered directly.",
    )
    attempts_count: int = Field(
        default=1,
        ge=0,
        description="Authoritative total inference calls including compliance "
        "repairs, same-tier retries, and the terminal attempt. Zero is reserved "
        "for a request refused before dispatch (OMN-19004); an omitted count "
        "retains one.",
    )
    attempts: list[ModelDelegateSkillAttemptRecord] = Field(
        default_factory=list,
        description="Best available per-attempt detail in order. Rich local "
        "attempts include the terminal attempt; escalation_history fallback may "
        "contain rejected attempts only. attempts_count remains authoritative.",
    )
    response_source_attempt: ModelResponseSourceAttempt | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description="Recorded attempt that supplied response, including a retained refused answer.",
    )
    # OMN-19436: terminal facts belong to the accepted rung, else the last rung.
    finish_reason: EnumProviderFinishReason | None = Field(
        default=None,
        description="Provider stop reason of the deciding rung: the accepted rung, "
        "else the last. None when no stop reason was recorded.",
    )
    truncated: bool = Field(
        default=False,
        description="Whether the output-token budget cut the deciding rung's "
        "response short: the accepted rung, else the last. Must agree with "
        "finish_reason; a completed or quality-passed terminal cannot be truncated.",
    )
    reasoning_preamble_rule: str | None = Field(
        default=None,
        description="Declared reasoning-preamble segmentation rule of the deciding "
        "rung: the accepted rung, else the last. None when no rule was recorded.",
    )
    # OMN-18852. Two facts a caller previously could not tell apart, because
    # only their SUM was observable as wall clock. Measured on the .201 dev
    # lane 2026-09-19: a control delegation took 181 s end to end of which the
    # inference was 1.559 s -- 99 % queue. Reported as "slow", it was not slow.
    #
    # Both are OPTIONAL and both mean NOT MEASURED when absent, never zero.
    # ``queue_wait_ms`` is derivable only when the producer stamped
    # ``published_at`` on the request; recording 0 for an unstamped request
    # would assert an empty queue nobody observed, which is the one reading
    # that would make this pair worse than having neither.
    queue_wait_ms: int | None = Field(
        default=None,
        ge=0,
        exclude_if=lambda value: value is None,
        description=(
            "Milliseconds between the command record being published and the "
            "handler picking it up. Absent means not measured."
        ),
    )
    execution_duration_ms: int | None = Field(
        default=None,
        ge=0,
        exclude_if=lambda value: value is None,
        description=(
            "Milliseconds the handler spent on this delegation, from pickup to "
            "terminal. Absent means not measured."
        ),
    )
    # OMN-19514, step 2 of 2: the ticket the delegation worked, copied from the
    # request's metadata by the delegate-skill handler, so the projection can
    # join the run to its ticket and to the DoD verdicts for that ticket. Step 1
    # (a consumer that decoded the key before declaring it) is released, so the
    # OMN-18868 gate's replay through the last release accepts this field.
    # Omitted from serialisation when None, so an unticketed run emits exactly
    # what it emitted before.
    ticket_id: str | None = Field(
        default=None,
        pattern=TICKET_ID_PATTERN.pattern,
        exclude_if=lambda value: value is None,
        description=(
            "Ticket the delegation worked, as the caller named it. Absent means "
            "no ticket was named; a malformed name is never guessed into one."
        ),
    )
    # OMN-19860, step 2: the released consumer already decodes these keys.
    # The handler stamps the caller's lane and session at the same point as
    # ticket_id; absent identity leaves an anonymous terminal's wire unchanged.
    caller_lane: str | None = Field(
        default=None,
        pattern=CALLER_LANE_PATTERN.pattern,
        exclude_if=lambda value: value is None,
        description=(
            "Lane that issued the delegation, as the caller named it. Absent "
            "means no lane was named; a malformed name is never guessed into one."
        ),
    )
    session_id: str | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description=(
            "Session that issued the delegation, as the caller named it, stored "
            "as a canonical UUID string. Absent means no UUID session was named."
        ),
    )
    # OMN-20383 (OMN-19437 AC4): the id of the delivering command message, the
    # same id the OMN-18887 claim keys on. Correlation is the retry identity and
    # callers reuse it, so it cannot tell two commands sharing a correlation
    # apart, nor a served replay from a second run; this can. Absent means no
    # delivering command was bound (a direct call), never a substitute id.
    command_id: UUID | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description=(
            "Id of the delivering command message the terminal answers. A served "
            "replay keeps the id of the command it replays. Absent means the "
            "terminal was not produced for a bus delivery."
        ),
    )

    # OMN-19437 AC1: the trace and span ids of the command that produced the
    # terminal, copied by the handler from the command. Absent means the command
    # carried none; an id is never minted here.
    trace_id: UUID | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description=(
            "Trace id of the command the terminal answers. Absent means the "
            "command carried none."
        ),
    )
    span_id: UUID | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description=(
            "Span id of the command the terminal answers. Absent means the "
            "command carried none."
        ),
    )

    # OMN-21344 AC2: where the execution budget this run was held to came from,
    # the task-class contract entry or a site overlay file. The receipt copies
    # it beside budget_evidence or budget_refusal. Absent means the producer
    # resolved no budget for the class.
    budget_source: str | None = Field(
        default=None,
        min_length=1,
        exclude_if=lambda value: value is None,
        description=(
            "``contract:<file>#execution_budgets.<class>`` or "
            "``overlay:<path>#execution_budgets.<class>``. Absent means no "
            "budget was resolved for the task class."
        ),
    )

    @field_validator("session_id", mode="before")
    @classmethod
    def _canonical_session_id(cls, value: object) -> str | None:
        """Store a UUID session in its canonical spelling; drop anything else.

        Attribution, not policy (the same posture as the projection model): a
        session that is not a UUID is dropped rather than refused, so a
        malformed session never dead-letters the terminal that carries it and
        is never guessed into one.
        """
        if isinstance(value, UUID):
            return str(value)
        if isinstance(value, str):
            try:
                return str(UUID(value))
            except ValueError:
                return None
        return None

    # OMN-20274, step 1 of 2 (OMN-19969): a CONSUMER that decodes the savings
    # baseline keys before any producer emits them. omnimarket#3172 declares
    # ``baseline_source`` and ``baseline_state`` on this model; the Wire
    # Compatibility Gate refuses that while the last release forbids extras, so
    # this release tolerates and drops the keys, and #3172 declares them once a
    # release carrying this is out. Only an undeclared key is dropped, so this
    # decoder is a no-op the moment the fields are declared.
    @model_validator(mode="before")
    @classmethod
    def _tolerate_baseline_keys_before_they_are_declared(cls, data: Any) -> Any:
        if not isinstance(data, Mapping):
            return data
        undeclared = {
            key
            for key in _FORTHCOMING_BASELINE_RESPONSE_KEYS
            if key in data and key not in cls.model_fields
        }
        if not undeclared:
            return data
        return {key: item for key, item in data.items() if key not in undeclared}

    # OMN-20606, step 1 of 2: a CONSUMER that decodes the delegation lineage
    # keys (``parent_correlation_id``, ``lineage_kind``,
    # ``parent_failure_cause``) before this model declares them. The in-process
    # evidence terminal carries them from this release on; the Wire
    # Compatibility Gate (OMN-18868) refuses declaring them here while the last
    # release forbids extras, so this release tolerates and drops them, and the
    # second half declares them once a release carrying this is out. Only an
    # undeclared key is dropped: the projection model declares all three and
    # keeps them.
    @model_validator(mode="before")
    @classmethod
    def _tolerate_lineage_keys_before_they_are_declared(cls, data: Any) -> Any:
        if not isinstance(data, Mapping):
            return data
        undeclared = {
            key for key in LINEAGE_KEYS if key in data and key not in cls.model_fields
        }
        if not undeclared:
            return data
        return {key: item for key, item in data.items() if key not in undeclared}

    # OMN-19514, step 1 of 2: a CONSUMER that decodes ``ticket_id`` before any
    # producer on this package emits it (the OMN-18931 pattern on the request).
    #
    # Declaring the field outright is the OMN-18852 class, and the OMN-18868
    # Wire Compatibility Gate refuses it: the last released response model
    # forbids extras, so a producer stamping the ticket would dead-letter on
    # every consumer still carrying that release. This release decodes the key
    # and drops it; step 2 declares the field and the delegate-skill handler
    # copies the request's ticket onto the terminal, once a release carrying
    # this is out.
    #
    # Dropping is safe here in a way it was not for ``no_escalation``: the
    # ticket is attribution, not policy, so a consumer that ignores it changes
    # no behaviour. A subclass that declares the field (the terminal projection
    # model) keeps it; only a class that does not declare it drops it.
    @model_validator(mode="before")
    @classmethod
    def _tolerate_ticket_id_before_it_is_declared(cls, data: Any) -> Any:
        if (
            not isinstance(data, Mapping)
            or TICKET_ID_WIRE_KEY not in data
            or TICKET_ID_WIRE_KEY in cls.model_fields
        ):
            return data
        return {key: item for key, item in data.items() if key != TICKET_ID_WIRE_KEY}

    # OMN-19860, step 2 is done: both identity fields are now declared, so this
    # released step-1 decoder is a no-op for this class. Keep the validator in
    # place for subclasses and older payloads that still route through it:
    # only an undeclared identity key is dropped; every other unknown key is
    # still refused.
    @model_validator(mode="before")
    @classmethod
    def _tolerate_caller_identity_before_it_is_declared(cls, data: Any) -> Any:
        if not isinstance(data, Mapping):
            return data
        undeclared = {
            key
            for key in _CALLER_IDENTITY_WIRE_KEYS
            if key in data and key not in cls.model_fields
        }
        if not undeclared:
            return data
        return {key: item for key, item in data.items() if key not in undeclared}

    # OMN-21098, step 1 of 2: a CONSUMER that decodes the client-call echo
    # (``admitted``, ``effective_mode``, ``client_call_key``,
    # ``request_fingerprint``) before any producer on this package emits it.
    # The Wire Compatibility Gate refuses declaring the keys while the pinned
    # consumer forbids extras, so this release tolerates and drops them and
    # step 2 declares them once a release carrying this is pinned. Dropping is
    # safe: the client verdict compute refuses a terminal whose echo does not
    # equal the caller's, so an absent echo never becomes an answer. Only an
    # undeclared key is dropped, so a subclass that declares one keeps it.
    @model_validator(mode="before")
    @classmethod
    def _tolerate_client_call_echo_before_it_is_declared(cls, data: Any) -> Any:
        if not isinstance(data, Mapping):
            return data
        undeclared = {
            key
            for key in CLIENT_CALL_ECHO_WIRE_KEYS
            if key in data and key not in cls.model_fields
        }
        if not undeclared:
            return data
        return {key: item for key, item in data.items() if key not in undeclared}

    @model_validator(mode="before")
    @classmethod
    def accept_forthcoming_keys(cls, data: Any) -> Any:
        """Decode a terminal from a producer one release ahead (OMN-19436)."""
        data = _accept_answer_limit_facts(data, cls.model_fields)
        return _without_forthcoming_keys(data, _FORTHCOMING_TERMINAL_KEYS)

    @model_validator(mode="before")
    @classmethod
    def derive_attempts_count_from_the_record(cls, data: Any) -> Any:
        """Derive ``attempts_count`` from the attempt list when none was given.

        OMN-19004. The field carried ``default=1``, so a terminal that supplied
        an attempt list and no count asserted ONE attempt regardless of how
        many it had just recorded. That is the defect this ticket is named for
        in its purest form: a summary field SET beside the record instead of
        DERIVED from it, disagreeing with it, and nothing noticing.

        It is not hypothetical. The bus-less dispatch port builds its terminal
        payload with the attempt list and no count, so a three-rung refusal
        published ``attempts_count=1`` next to three records.

        Derived only when the field is ABSENT. An explicit count stays
        authoritative, because a count above the list is the legitimate
        incomplete-ladder shape and the producer is entitled to state it; a
        count below the list is refused after the fact, in
        ``validate_structured_terminal_evidence``.

        An empty attempt list keeps the legacy floor of one rather than
        deriving zero: an omitted count cannot tell a run that made no attempt
        from one whose record was lost (a handler-budget timeout). Only a
        producer that KNOWS nothing was attempted states zero, and the model
        accepts it for a request refused before dispatch alone, in
        ``validate_structured_terminal_evidence``.
        """
        if not isinstance(data, dict):
            return data
        if data.get("attempts_count") is not None:
            return data
        attempts = data.get("attempts")
        if isinstance(attempts, (list, tuple)) and attempts:
            data = {**data, "attempts_count": len(attempts)}
        return data

    @model_validator(mode="after")
    def validate_response_source_attempt(self) -> Self:
        """A named response source must identify an answered recorded attempt."""
        source = self.response_source_attempt
        if source is None:
            return self
        if not self.response.strip() or source.attempt_index >= len(self.attempts):
            raise ValueError(
                "response_source_attempt requires a response and recorded attempt"
            )
        attempt = self.attempts[source.attempt_index]
        if (source.tier, source.backend_id) != (attempt.tier, attempt.backend_id):
            raise ValueError(
                "response_source_attempt identity must match the recorded attempt"
            )
        if (
            attempt.failure_class
            not in {
                None,
                EnumDelegationFailureClass.QUALITY_GATE_FAILED,
                EnumDelegationFailureClass.RUBRIC_FAILED,
                EnumDelegationFailureClass.INVALID_JSON,
            }
            or attempt.finish_reason is None
            or attempt.acceptance_reason
            is EnumDelegationAcceptanceReason.PROVIDER_CALL_FAILED
        ):
            raise ValueError("response_source_attempt names an attempt with no answer")
        return self

    @model_validator(mode="after")
    def validate_terminal_truncation(self) -> Self:
        """Keep the deciding rung's truncation facts consistent (OMN-19436)."""
        expected = self.finish_reason is EnumProviderFinishReason.LENGTH
        if self.truncated != expected:
            reason = self.finish_reason.value if self.finish_reason else None
            msg = (
                f"truncated={self.truncated} contradicts finish_reason={reason}: "
                "only a 'length' stop reason is a truncation"
            )
            raise ValueError(msg)
        if self.truncated and (self.status == "completed" or self.quality_gate_passed):
            msg = "completed or quality_gate_passed terminal cannot have truncated=True"
            raise ValueError(msg)
        return self

    def _validate_construction_failure_pair(self) -> None:
        """Hold the OMN-19013 construction-failure invariants.

        A terminal whose carrier failed validation is the one pair
        ``TERMINAL_CONSTRUCTION_FAILED`` / ``UNDETERMINED``, with the stable
        reason, and carries no quality evidence: the content was never graded by
        a terminal that survived construction. ``quality_gate_passed`` is the one
        quality fact it keeps, because that is the gate's own earlier decision
        and the failed topic must not rewrite it.
        """
        if (self.operational_outcome is None) != (self.content_verdict is None):
            msg = "operational_outcome and content_verdict must be provided together"
            raise ValueError(msg)
        construction_failed = (
            self.operational_outcome
            is EnumDelegationOperationalOutcome.TERMINAL_CONSTRUCTION_FAILED
        )
        undetermined = self.content_verdict is EnumDelegationContentVerdict.UNDETERMINED
        if undetermined and not construction_failed:
            msg = "undetermined content verdict requires construction failure outcome"
            raise ValueError(msg)
        if not construction_failed:
            return
        if not undetermined:
            msg = "construction failure requires undetermined content verdict"
            raise ValueError(msg)
        if self.status == "completed":
            msg = "construction failure must not use completed status"
            raise ValueError(msg)
        if self.terminal_failure_reason != "terminal_construction_failed":
            msg = "construction failure requires stable terminal_failure_reason"
            raise ValueError(msg)
        if self.quality_score is not None or self.required_quality_bar is not None:
            msg = "construction failure cannot carry quality score evidence"
            raise ValueError(msg)
        if (
            self.score_vs_required_bar is not None
            or self.failed_acceptance_criteria
            or self.rule_evaluations
            or self.quality_gates_failed
        ):
            msg = "construction failure cannot carry quality evidence"
            raise ValueError(msg)
        if self.terminal_failure_cause is not None:
            msg = "construction failure cannot claim provider failure cause"
            raise ValueError(msg)

    @model_validator(mode="after")
    def validate_structured_terminal_evidence(self) -> Self:
        """Preserve the canonical Core terminal-evidence invariants.

        This mirrors ``ModelDelegationResult.validate_structured_terminal_evidence``
        in omnibase_core 0.46.8 clause for clause (OMN-15539 / OMN-15464). The two
        models are the two ends of one delegation terminal, so any verdict Core
        refuses to construct must also be un-constructable here — otherwise a
        producer that bypasses the Core model (the bus-less local dispatch port, a
        direct response construction, a future adapter) publishes a contradiction
        that the canonical wire DTO would have blocked. The agreement is pinned by
        ``tests/unit/delegation/test_seam_quality_gate_semantics_omn15539.py``,
        which drives BOTH models from one fixture; keep the two validators in
        step or that seam test fails.
        """
        if any(not item.strip() for item in self.failed_acceptance_criteria):
            msg = "failed_acceptance_criteria entries must not be blank"
            raise ValueError(msg)
        if self.budget_evidence is not None and self.budget_refusal is not None:
            msg = "budget_evidence and budget_refusal are mutually exclusive"
            raise ValueError(msg)

        self._validate_construction_failure_pair()

        required_bar = self.required_quality_bar
        comparison = self.score_vs_required_bar
        if (required_bar is None) != (comparison is None):
            msg = (
                "required_quality_bar and score_vs_required_bar must be "
                "provided together"
            )
            raise ValueError(msg)

        if required_bar is not None and comparison is not None:
            if self.quality_score is None:
                msg = "quality-bar evidence requires quality_score"
                raise ValueError(msg)
            expected = (
                EnumQualityScoreComparison.BELOW_BAR
                if self.quality_score < required_bar
                else EnumQualityScoreComparison.AT_OR_ABOVE_BAR
            )
            if comparison is not expected:
                msg = (
                    "score_vs_required_bar must match quality_score and "
                    "required_quality_bar"
                )
                raise ValueError(msg)

            if (
                comparison is EnumQualityScoreComparison.BELOW_BAR
                and self.quality_gate_passed
            ):
                msg = (
                    "quality_gate_passed response cannot be below required_quality_bar"
                )
                raise ValueError(msg)

            if (
                comparison is EnumQualityScoreComparison.AT_OR_ABOVE_BAR
                and not self.quality_gate_passed
                and not self.failed_acceptance_criteria
            ):
                msg = (
                    "quality-failed response at or above required_quality_bar must "
                    "carry failed_acceptance_criteria"
                )
                raise ValueError(msg)

        if self.quality_gate_passed and self.failed_acceptance_criteria:
            msg = "quality_gate_passed response cannot carry failed_acceptance_criteria"
            raise ValueError(msg)
        if self.quality_gate_passed and self.terminal_failure_cause is not None:
            msg = "successful delegation cannot carry terminal_failure_cause"
            raise ValueError(msg)

        # OMN-19004. A summary field may not contradict the record it summarises.
        #
        # ``attempts_count`` is the total-call authority and ``attempts`` is the
        # per-attempt detail, and the relationship between them is deliberately
        # ONE-directional. A count ABOVE the list is legitimate and common: the
        # escalation-history fallback carries rejected attempts only, and
        # ``_authoritative_attempt_ladder_verdict`` reads exactly that
        # inequality to decide the ladder is incomplete and withhold a verdict.
        # A count BELOW the list has no reading at all -- nothing can record
        # more attempts than it made -- so it is refused here.
        #
        # Measured on correlation ``8371bb34-3aa4-48d6-bdce-dffae3eb4b7f``: a
        # terminal reporting ``attempts_count=2`` while carrying an escalation
        # history of FOUR rejected attempts in the same payload. OMN-15464
        # closed that in the PRODUCER, via ``_truthful_attempts_count``. A
        # derivation that lives only in the producer protects only the
        # producers that call it, so the shape stayed constructible for the
        # bus-less dispatch port, a direct construction, or a future adapter --
        # the same relocation this model's other clauses exist to prevent.
        #
        # Both numbers are named in the message. A reader should not have to
        # reconstruct which two fields disagreed, or by how much.
        if self.attempts_count < len(self.attempts):
            msg = (
                f"attempts_count ({self.attempts_count}) is below the "
                f"{len(self.attempts)} attempt record(s) this terminal carries; "
                "a terminal cannot record more attempts than it counted"
            )
            raise ValueError(msg)

        # OMN-19004. A count of zero says nothing was attempted. It cannot sit
        # beside a recorded attempt (the clause above refuses that), and it is
        # reserved for the one event that has no ladder -- a request refused
        # before dispatch. A timeout or a provider fault made at least one
        # call, and a zero there hides the rung that was in flight.
        #
        # OMN-23165: the second event with no ladder is a run that found no
        # rung it could call. It made no provider call, so its count is zero,
        # and it ends ``returned_to_caller`` naming ``no_rung_reachable``: the
        # caller does the task, the same as when every chosen model failed.
        if (
            self.attempts_count == 0
            and self.terminal_failure_cause
            is not EnumDelegationTerminalFailureCause.REFUSED_BEFORE_DISPATCH
            and not (
                self.terminal_failure_cause
                is EnumDelegationTerminalFailureCause.RETURNED_TO_CALLER
                and self.terminal_failure_reason
                == EnumDelegationEndOfLadderReason.NO_RUNG_REACHABLE.value
            )
        ):
            msg = (
                "attempts_count (0) is reserved for a request refused before "
                "dispatch or a run with no reachable rung: terminal_failure_cause "
                "must be refused_before_dispatch, or returned_to_caller with "
                "terminal_failure_reason no_rung_reachable, got "
                f"{self.terminal_failure_cause}"
            )
            raise ValueError(msg)

        # OMN-19004. The cause names the event that DECIDED the run. When the
        # record shows the quality gate refused the answers the ladder got and
        # accepted none, a provider member is a contradiction of that record:
        # it sends a reader to the provider, the credential or the endpoint,
        # where nothing was wrong. Measured on ``73aba966`` (five rungs, all
        # answered, all refused by the gate, emitted ``provider_error``) and on
        # ``6ce51f77`` (three gate refusals then a real 429, emitted
        # ``provider_quota_exhausted``). The 429 is real, and it stays on its
        # own rung's record; it did not decide the run.
        #
        # Refused rather than corrected, the same as the count clause above: a
        # producer that does not derive the cause from the record must not be
        # able to publish one that disagrees with it.
        #
        # One exception (operator RULING 2026-10-10T00:27:40Z): a run the
        # handler budget cancelled carries status timeout and names timeout. The
        # budget stopped its ladder with a rung in flight, so the gate did not
        # decide it; the earlier gate refusals stay on their own rungs.
        cause = self.terminal_failure_cause
        budget_cancelled = (
            self.status == "timeout"
            and cause is EnumDelegationTerminalFailureCause.TIMEOUT
        )
        # OMN-21264: a run handed back to its caller is not a provider claim;
        # the gate refusals stay on their rungs, the hand-back is the outcome.
        returned = cause is EnumDelegationTerminalFailureCause.RETURNED_TO_CALLER
        if (
            cause is not None
            and cause is not EnumDelegationTerminalFailureCause.QUALITY_GATE_REFUSED
            and not budget_cancelled
            and not returned
            and _gate_decided(self.attempts)
        ):
            refused = sum(
                1
                for attempt in self.attempts
                if is_gate_refusal(
                    attempt.acceptance_decision, attempt.acceptance_reason
                )
            )
            msg = (
                f"terminal_failure_cause={cause.value} contradicts the attempt "
                f"record: {refused} of {len(self.attempts)} rung(s) were answered "
                "and refused by the quality gate and none was accepted, so the "
                "deciding cause is "
                f"{EnumDelegationTerminalFailureCause.QUALITY_GATE_REFUSED.value}; "
                "a provider fault on another rung stays on that rung's record"
            )
            raise ValueError(msg)
        return self

    @model_validator(mode="wrap")
    @classmethod
    def accept_construction_keys_without_emitting_them(
        cls, data: Any, handler: ModelWrapValidatorHandler[Self]
    ) -> Self:
        """Consumer first: validate the failure before dropping its new keys.

        Wrap the base validators so the private distinction is retained before
        the failed-topic subclass checks whether the gate flag implies success.
        Once a subclass declares the keys, leave those declared fields intact.
        """
        if not isinstance(data, Mapping):
            return handler(data)
        outcome = data.get("operational_outcome")
        verdict = data.get("content_verdict")
        if (outcome is None) != (verdict is None):
            raise ValueError(
                "operational_outcome and content_verdict must be provided together"
            )
        construction_failed = outcome == _CONSTRUCTION_FAILED
        if verdict == "undetermined" and not construction_failed:
            raise ValueError(
                "undetermined content verdict requires construction failure outcome"
            )
        if construction_failed and verdict != "undetermined":
            raise ValueError(
                "construction failure requires undetermined content verdict"
            )
        if construction_failed:
            if data.get("status") == "completed":
                raise ValueError("construction failure must not use completed status")
            if data.get("terminal_failure_reason") != _CONSTRUCTION_FAILED:
                raise ValueError(
                    "construction failure requires stable terminal_failure_reason"
                )
            if (
                data.get("quality_score") is not None
                or data.get("required_quality_bar") is not None
            ):
                raise ValueError(
                    "construction failure cannot carry quality score evidence"
                )
            if any(
                data.get(key)
                for key in (
                    "score_vs_required_bar",
                    "failed_acceptance_criteria",
                    "rule_evaluations",
                    "quality_gates_failed",
                )
            ):
                raise ValueError("construction failure cannot carry quality evidence")
            if data.get("terminal_failure_cause") is not None:
                raise ValueError(
                    "construction failure cannot claim provider failure cause"
                )
        decoded = {
            key: value
            for key, value in data.items()
            if key not in _FORTHCOMING_CONSTRUCTION_KEYS or key in cls.model_fields
        }
        if construction_failed:
            decoded.setdefault("quality_score", None)
        return handler(decoded).retain_terminal_construction_failure(
            construction_failed
        )


# Provider status classes as they appear in raw refusal text. Matched only as a
# FALLBACK, after the typed ``failure_class`` on the attempt ladder: the string
# match exists because the bus dispatch port reports the provider's raw error
# text without classifying it, and a refusal that reaches the terminal
# unclassified is exactly the case this ticket exists to stop mislabelling.
#
# Status and quota body are separate patterns (OMN-16998). Previously one regex
# alternated between them, so quota *wording* alone was sufficient to claim a
# capacity refusal -- and, having no member for anything else, an HTTP 401 fell
# through to the quota label. B7 is measured from this field, so the two must be
# corroborated independently.
_AUTH_STATUS_PATTERN = re.compile(r"\b(?:401|403)\b")
_QUOTA_STATUS_PATTERN = re.compile(r"\b429\b")
_QUOTA_BODY_PATTERN = re.compile(
    r"resource_exhausted|quota exceeded|quota_exceeded|rate limit exceeded",
    re.IGNORECASE,
)
_INFERENCE_TIMEOUT_PATTERN = re.compile(
    r"\bprovider call timed out after\b.*\bagainst a resolved timeout of\b",
    re.IGNORECASE,
)

# OMN-21370: the words every settings reader raises when its store is silent.
_SETTINGS_STORE_UNANSWERED_PATTERN = re.compile(r"\bsettings store did not answer\b")


def names_unanswered_settings_store(text: str) -> bool:
    """Whether ``text`` reports that the settings store did not answer (OMN-21370)."""
    return _SETTINGS_STORE_UNANSWERED_PATTERN.search(text) is not None


# OMN-18696: the escalation taxonomy (``EnumDelegationFailureClass``) and the
# terminal cause vocabulary (``EnumDelegationTerminalFailureCause``) are two
# different enums whose auth members are NEAR-HOMONYMS -- ``provider_auth_failed``
# against ``auth_failed``. ``_typed_cause_claim`` compared the two by string, so
# the typed member never matched and step 1 of the resolution order silently fell
# through to the step-2 regex on free error text. A rejected credential therefore
# reached ``AUTH_FAILED`` only when the words "401" or "403" survived into a
# message -- never from the typed evidence the ladder already had.
#
# ``PROVIDER_CREDENTIAL_MISSING`` maps to ``PROVIDER_ERROR`` and NOT to
# ``AUTH_FAILED``. The core enum's ``AUTH_FAILED`` names one fact, "the provider
# rejected the credential", and an absent credential was never presented to any
# provider. Widening a published member's meaning to gain a distinction here
# would put an unpresented credential into the same bucket a rejected one is
# measured from. The fine-grained distinction lives on ``credential_refusal``
# and on ``attempts[].failure_class``, which is where AC2's three refusal codes
# are read; this coarse rollup keeps the meaning core gave it. A dedicated
# terminal member is a follow-up that has to travel through an omnibase_core
# release and a pin bump.
_TERMINAL_CAUSE_BY_FAILURE_CLASS: Mapping[str, EnumDelegationTerminalFailureCause] = {
    EnumDelegationFailureClass.PROVIDER_AUTH_FAILED.value: (
        EnumDelegationTerminalFailureCause.AUTH_FAILED
    ),
    EnumDelegationFailureClass.PROVIDER_CREDENTIAL_MISSING.value: (
        EnumDelegationTerminalFailureCause.PROVIDER_ERROR
    ),
    # OMN-20157: the provider refused on the account's billing or on the model.
    # Both are the provider answering with an error, and the fine-grained class
    # stays on ``attempts[].failure_class`` for the reader who needs it.
    EnumDelegationFailureClass.PROVIDER_BILLING.value: (
        EnumDelegationTerminalFailureCause.PROVIDER_ERROR
    ),
    EnumDelegationFailureClass.PROVIDER_MODEL_NOT_FOUND.value: (
        EnumDelegationTerminalFailureCause.PROVIDER_ERROR
    ),
    # OMN-26620 Amendment 23, item 5: the provider accepted the key and refused
    # the account (moderation, subscription, suspension).
    EnumDelegationFailureClass.PROVIDER_ACCOUNT_REFUSED.value: (
        EnumDelegationTerminalFailureCause.PROVIDER_ERROR
    ),
}


def _typed_cause_claim(
    attempts: Sequence[ModelDelegateSkillAttemptRecord],
) -> EnumDelegationTerminalFailureCause | None:
    """Return the first attempt's ``failure_class`` that names a terminal cause.

    A class names one either by being a terminal-cause value outright, or
    through ``_TERMINAL_CAUSE_BY_FAILURE_CLASS`` for the escalation-taxonomy
    members whose spelling differs from the terminal member they mean.
    """
    known = {member.value for member in EnumDelegationTerminalFailureCause}
    for attempt in attempts:
        raw = (attempt.failure_class or "").strip().lower()
        if raw in known:
            return EnumDelegationTerminalFailureCause(raw)
        mapped = _TERMINAL_CAUSE_BY_FAILURE_CLASS.get(raw)
        if mapped is not None:
            return mapped
    return None


def _ladder_records_an_acceptance(
    attempts: Sequence[ModelDelegateSkillAttemptRecord],
) -> bool:
    """Whether any rung on the ladder was ACCEPTED, ending the escalation.

    ``quality_gate_passed`` is the uniform field for this across both ladder
    sources: the dispatch-port path reports it directly, and the
    escalation-history path derives it from the typed
    ``acceptance_decision is ACCEPT`` (OMN-16932). Acceptance terminates the
    ladder, so at most one rung can carry it.
    """
    return any(attempt.quality_gate_passed for attempt in attempts)


def _gate_decided(attempts: Sequence[ModelDelegateSkillAttemptRecord]) -> bool:
    """Whether the quality gate decided this ladder, read from its own record.

    OMN-19004. True when at least one rung was answered and refused by the gate
    and no rung was accepted. The reading itself lives in
    ``omnimarket.delegation.deciding_cause`` so the workflow terminal and this
    terminal apply the same rule. A rung whose ``quality_gate_passed`` is set
    counts as an acceptance even without a typed decision, matching
    ``_ladder_records_an_acceptance``.
    """
    if _ladder_records_an_acceptance(attempts):
        return False
    return ladder_is_gate_decided(
        [
            (attempt.acceptance_decision, attempt.acceptance_reason)
            for attempt in attempts
        ]
    )


def resolve_terminal_failure_cause(
    attempts: Sequence[ModelDelegateSkillAttemptRecord],
    *,
    error_message: str = "",
) -> EnumDelegationTerminalFailureCause | None:
    """Classify a delegation's terminal failure cause from its attempt ladder.

    The cause names the event that DECIDED the run (OMN-19004); when that was a
    provider, it names the status class the provider actually reported.
    Resolution order (OMN-16998):

    0. **An abandoned rung is not the terminal (OMN-17979).** When the ladder
       records an ACCEPTED rung, the escalation ended in acceptance and the
       earlier rungs are escalation history, not the terminal's cause. Their
       refusal text is real, and it stays legible on ``attempts[]`` — it simply
       does not classify the outcome of a run that went on to succeed. The one
       exception is fail-closed: an outer ``error_message`` is the run's own
       report about itself, so a ladder that accepted a rung while the run still
       reported an error is classified rather than excused.
    0b. **The gate decided (OMN-19004).** When the ladder records at least one
       rung answered and refused by the quality gate, and none accepted, the
       cause is ``QUALITY_GATE_REFUSED``, whatever text the refusals carried
       and whatever a later rung's provider did. The gate's own refusal text
       (``WEAK_OUTPUT: ...``, ``MALFORMED: ...``) used to fall through to step
       3 and read as ``PROVIDER_ERROR``, and a real 429 on the last rung of a
       gate-refused ladder used to name the whole run quota-exhausted. That
       429 stays on its own rung's record.
    0c. **The settings store was silent (OMN-21370).** The outer error or the
        last rung says so: ``SETTINGS_STORE_UNAVAILABLE``, no provider failed.
    1. **Typed evidence.** An attempt whose ``failure_class`` equals a known
       enum value is authoritative, so a port that learns to classify its own
       failures takes precedence over text matching without a change here.
    2. **Observed status.** 401/403 resolve to ``AUTH_FAILED``; a 429 carrying a
       recognised quota body resolves to ``PROVIDER_QUOTA_EXHAUSTED``.
    2b. **Observed inference timeout.** The inference effect's specific
        ``provider call timed out ... against a resolved timeout`` signal
        resolves to ``TIMEOUT`` when an older bus attempt omitted its typed
        ``failure_class``.
    3. **Observed failure, unrecognised shape.** Anything else the ladder or the
       outer error actually reported resolves to ``PROVIDER_ERROR``.

    One invariant overrides step 1: **no path returns the quota cause without a
    429 in the observed response.** An uncorroborated typed quota claim degrades
    to ``PROVIDER_ERROR`` rather than entering the over-quota metric, which is
    measured from this field.

    Returns ``None`` when nothing was observed at all, and when the ladder
    accepted a rung. Silence is not a provider error, and neither is a rung the
    ladder climbed past — a successful response is forbidden from carrying a
    cause, so manufacturing one from either would make success unconstructible.
    That was the live OMN-17979 defect: an escalated run whose local rung 404'd
    and whose next rung answered at 1.0 against a 0.8 bar acquired a
    ``PROVIDER_ERROR`` here, which downgraded ``quality_gate_passed`` while the
    accepted rung's score and comparison stayed, and the resulting response
    could not be constructed at all.
    """
    if not error_message and _ladder_records_an_acceptance(attempts):
        return None
    if _gate_decided(attempts):
        return EnumDelegationTerminalFailureCause.QUALITY_GATE_REFUSED
    # OMN-21370: the run's own report, or its last rung's, says the settings store
    # was silent. That ended the run; an earlier rung's refusal did not.
    last_error = attempts[-1].error_message if attempts else ""
    if any(map(names_unanswered_settings_store, (error_message, last_error))):
        return EnumDelegationTerminalFailureCause.SETTINGS_STORE_UNAVAILABLE

    observed = [
        text
        for text in (*(attempt.error_message for attempt in attempts), error_message)
        if text
    ]
    # Status and body must corroborate each other within a single reported
    # failure: a 429 on one rung and quota wording on another are not one event.
    quota_corroborated = any(
        _QUOTA_STATUS_PATTERN.search(text) and _QUOTA_BODY_PATTERN.search(text)
        for text in observed
    )

    typed_claim = _typed_cause_claim(attempts)
    if typed_claim is not None:
        if (
            typed_claim is EnumDelegationTerminalFailureCause.PROVIDER_QUOTA_EXHAUSTED
            and not quota_corroborated
        ):
            return EnumDelegationTerminalFailureCause.PROVIDER_ERROR
        return typed_claim

    if any(_AUTH_STATUS_PATTERN.search(text) for text in observed):
        return EnumDelegationTerminalFailureCause.AUTH_FAILED
    if quota_corroborated:
        return EnumDelegationTerminalFailureCause.PROVIDER_QUOTA_EXHAUSTED
    if any(_INFERENCE_TIMEOUT_PATTERN.search(text) for text in observed):
        return EnumDelegationTerminalFailureCause.TIMEOUT
    if observed:
        return EnumDelegationTerminalFailureCause.PROVIDER_ERROR
    return None


#: OMN-23165: the dispatch port's own spelling of a spent escalation budget on
#: ``terminal_failure_reason`` (``port_local_delegation_dispatch``), so a run
#: that stopped on the limit keeps that word through the hand-back.
ESCALATION_LIMIT_PORT_REASON = "max_escalation_attempts_reached"

_RATE_LIMITED_CLASS = EnumDelegationFailureClass.RATE_LIMITED.value
_UNREACHABLE_CLASS = EnumDelegationFailureClass.MODEL_UNAVAILABLE.value


#: Causes that stop a run without the ladder having been exhausted: such a run
#: is not handed back to its caller (OMN-21264).
NOT_AN_EXHAUSTED_LADDER = frozenset(
    {
        EnumDelegationTerminalFailureCause.TIMEOUT,
        EnumDelegationTerminalFailureCause.RUNTIME_SHUTDOWN,
        EnumDelegationTerminalFailureCause.NO_TERMINAL,
        EnumDelegationTerminalFailureCause.REFUSED_BEFORE_DISPATCH,
        EnumDelegationTerminalFailureCause.SETTINGS_STORE_UNAVAILABLE,
    }
)


def ladder_is_handed_back(
    attempts: Sequence[ModelDelegateSkillAttemptRecord],
    *,
    failed: bool,
    error_message: str = "",
) -> bool:
    """True when a failed run with a recorded ladder goes back to its caller.

    One rule for the receipt the caller reads (``_response_from_result``) and
    the row the local port stores (OMN-26690): the run failed, it recorded at
    least one attempt, no attempt passed the quality gate and the ladder's own
    cause is not one that stops a run before the ladder is exhausted.
    """
    return (
        failed
        and bool(attempts)
        and not any(attempt.quality_gate_passed for attempt in attempts)
        and resolve_terminal_failure_cause(attempts, error_message=error_message)
        not in NOT_AN_EXHAUSTED_LADDER
    )


def resolve_end_of_ladder_reason(
    attempts: Sequence[ModelDelegateSkillAttemptRecord],
    *,
    port_stop_reason: str | None = None,
) -> EnumDelegationEndOfLadderReason:
    """Name, from the closed list, why no model in the ladder answered.

    OMN-23165. The last rung's cause is an open set and says what went wrong
    last, not what ended the run. The reason is read from the whole record, in
    this order:

    1. no attempt: no rung could be called, ``no_rung_reachable``;
    2. the port stopped on the task class's escalation budget,
       ``escalation_limit_reached``;
    3. the quality gate refused an answer and none was accepted,
       ``quality_veto``;
    4. every rung answered with a rate limit, ``every_rung_rate_limited``;
    5. every rung was unreachable, ``no_rung_reachable``; a server that refused
       the task (a 4xx) was reached (OMN-26620 AC208);
    6. anything else, ``every_rung_failed``.
    """
    if not attempts:
        return EnumDelegationEndOfLadderReason.NO_RUNG_REACHABLE
    if port_stop_reason == ESCALATION_LIMIT_PORT_REASON:
        return EnumDelegationEndOfLadderReason.ESCALATION_LIMIT_REACHED
    if _gate_decided(attempts):
        return EnumDelegationEndOfLadderReason.QUALITY_VETO
    classes = [(attempt.failure_class or "").strip().lower() for attempt in attempts]
    if all(
        cls == _RATE_LIMITED_CLASS or attempt.http_status == 429
        for cls, attempt in zip(classes, attempts, strict=True)
    ):
        return EnumDelegationEndOfLadderReason.EVERY_RUNG_RATE_LIMITED
    if all(
        cls == _UNREACHABLE_CLASS and (attempt.http_status or 0) // 100 != 4
        for cls, attempt in zip(classes, attempts, strict=True)
    ):
        return EnumDelegationEndOfLadderReason.NO_RUNG_REACHABLE
    return EnumDelegationEndOfLadderReason.EVERY_RUNG_FAILED


def _authoritative_attempt_ladder_verdict(
    response: ModelDelegateSkillResponse,
) -> bool | None:
    """Return an attempt-ladder success verdict only when the ladder is complete."""
    if not response.attempts:
        return None
    if response.attempts_count > len(response.attempts):
        return None
    return any(attempt.quality_gate_passed for attempt in response.attempts)


def _evidence_indicates_success(response: ModelDelegateSkillResponse) -> bool | None:
    """Status-independent success evidence for validating failed terminals."""
    if (
        response.operational_outcome
        is EnumDelegationOperationalOutcome.TERMINAL_CONSTRUCTION_FAILED
        or response.terminal_construction_failed
        or response.terminal_failure_cause is not None
    ):
        return False
    attempt_verdict = _authoritative_attempt_ladder_verdict(response)
    if attempt_verdict is not None:
        return attempt_verdict
    return response.quality_gate_passed


def declares_failed_acceptance(response: ModelDelegateSkillResponse) -> bool:
    """Say whether the terminal itself records that its answer failed acceptance.

    OMN-21607. A terminal that reports ``quality_gate_passed=False`` AND names
    the acceptance it failed (a failed acceptance criterion, a failed quality
    gate, or a score below the required bar) has said the answer was refused.
    A bare ``quality_gate_passed=False`` with none of that still says nothing,
    because several ports never report the flag. Pure: reads the response only.
    """
    if response.quality_gate_passed:
        return False
    return bool(
        response.failed_acceptance_criteria
        or response.quality_gates_failed
        or response.score_vs_required_bar is EnumQualityScoreComparison.BELOW_BAR
    )


def failed_acceptance_reason(response: ModelDelegateSkillResponse) -> str:
    """Name, in one line, the acceptance a declared-failed answer did not meet."""
    parts: list[str] = [*response.failed_acceptance_criteria]
    parts.extend(gate for gate in response.quality_gates_failed if gate not in parts)
    if parts:
        return "; ".join(parts)
    return "answer scored below the required quality bar"


def delegate_skill_succeeded(response: ModelDelegateSkillResponse) -> bool:
    """Resolve the COMPOSITE verdict for a delegation from its own evidence.

    The dispatch port's ``status`` is one input, not the answer. Live on
    2026-07-29 a command whose every ladder attempt was refused with HTTP 429
    still reported ``status="completed"`` / ``quality_gate_passed=true``; the
    honest verdict was already present on the same payload, in the attempt
    ladder, and nothing consulted it.

    A delegation succeeded only when ALL of these hold:

    * the port reported ``completed`` (a ``failed``/``timeout`` port verdict is
      never upgraded here — this function can only ever make a verdict worse);
    * no typed terminal failure cause was classified;
    * the attempt ladder, WHEN AUTHORITATIVE, contains at least one passing
      attempt. An empty ladder is not evidence of failure, and neither is an
      incomplete escalation-history fallback whose ``attempts_count`` says the
      accepted terminal attempt is not present.

    Deliberately NOT a clause: a bare ``quality_gate_passed=False`` with no
    ladder and no typed cause. Several dispatch ports simply do not report that
    field, so treating its absence as a failure would reclassify honest runs
    that have nothing to do with this defect. Quality-gate semantics on the
    terminal are OMN-15464's seam, not this one.
    """
    if response.status != "completed":
        return False
    if (
        response.operational_outcome
        is EnumDelegationOperationalOutcome.TERMINAL_CONSTRUCTION_FAILED
    ):
        return False
    if response.terminal_failure_cause is not None:
        return False
    # OMN-21607: an answer the terminal itself records as failing acceptance is
    # not a success, whatever status the port reported and whether or not it
    # reported a ladder.
    if declares_failed_acceptance(response):
        return False
    attempt_verdict = _authoritative_attempt_ladder_verdict(response)
    if attempt_verdict is False:
        return False
    return True


class ModelDelegateSkillCompleted(ModelDelegateSkillResponse):
    """Business-success terminal routed to ``delegate-skill-completed.v1``.

    Class identity — not a payload field — selects the contract's terminal
    topic: the runtime resolves ``published_events`` by the class name with the
    ``Model`` prefix removed (``DispatchResultApplier._resolve_mapped_output_topic``).
    A response that misses that map falls back to the contract's SUCCESS
    terminal, which is how a 429'd command came to publish
    ``delegate-skill-completed``.
    """

    status: Literal["completed"] = Field(default="completed")

    @model_validator(mode="after")
    def validate_completed_delegation(self) -> Self:
        """Keep the completed class/topic consistent with the composite verdict."""
        if not delegate_skill_succeeded(self):
            msg = (
                "completed delegation requires no typed terminal failure cause "
                "and at least one passing attempt when an attempt ladder is "
                "reported"
            )
            raise ValueError(msg)
        return self


class ModelDelegateSkillFailed(ModelDelegateSkillResponse):
    """Business-failure terminal routed to ``delegate-skill-failed.v1``.

    Carries the same flat payload as the completed variant — only the class
    identity differs, so downstream projections are unchanged.
    """

    status: Literal["failed", "timeout"] = Field(default="failed")

    @model_validator(mode="after")
    def validate_failed_delegation(self) -> Self:
        """Keep the failed class/topic consistent with the composite verdict."""
        if _evidence_indicates_success(self):
            msg = (
                "failed delegation requires a non-completed status, a typed "
                "terminal failure cause, or an attempt ladder with no passing "
                "attempt"
            )
            raise ValueError(msg)
        return self


_PROVIDER_BODY_MARKER = "| provider response:"
_PROVIDER_TYPE_PATTERN = re.compile(r'"type"\s*:\s*"([a-z_]+_error)"')
_PROVIDER_MESSAGE_PATTERN = re.compile(r'"message"\s*:\s*"((?:[^"\\]|\\.)*)')
_PROVIDER_REASON_MAX_CHARS = 600


def provider_failure_reason(
    attempts: Sequence[ModelDelegateSkillAttemptRecord],
) -> str:
    """The provider's own error type and message from the attempts, secrets removed (OMN-27999).

    The call effect appends the provider's response body to an attempt's
    ``error_message`` after ``| provider response:``. This reads the error type and
    message out of that body (the body may be cut mid-string, so the fields are
    read by pattern when it is not whole JSON) and returns ``"<type>: <message>"``.
    Empty when no attempt carries a provider body, so a failure with nothing to
    say keeps the reason it had.
    """
    for attempt in reversed(attempts):
        _, marker, body = attempt.error_message.partition(_PROVIDER_BODY_MARKER)
        if not marker or not body.strip():
            continue
        body = body.strip()
        error_type = message = ""
        try:
            parsed: Any = json.loads(body)
        except ValueError:
            parsed = None
        error = parsed.get("error") if isinstance(parsed, Mapping) else None
        if isinstance(error, Mapping):
            error_type = str(error.get("type") or "")
            message = str(error.get("message") or "")
        else:
            type_match = _PROVIDER_TYPE_PATTERN.search(body)
            message_match = _PROVIDER_MESSAGE_PATTERN.search(body)
            error_type = type_match.group(1) if type_match else ""
            message = message_match.group(1) if message_match else ""
        reason = ": ".join(part for part in (error_type, message) if part) or body
        return scrub_secrets(reason[:_PROVIDER_REASON_MAX_CHARS])
    return ""


def _name_a_silent_failure(
    response: ModelDelegateSkillResponse, data: dict[str, Any]
) -> None:
    """Give a failed terminal the cause and the words its producer left out.

    OMN-18925: the caller reads these two fields to learn why the run ended. A
    port that reports a failure and nothing else is named as exactly that; no
    provider is blamed for a failure nobody described.
    """
    if data.get("terminal_failure_cause") is None:
        data["terminal_failure_cause"] = (
            EnumDelegationTerminalFailureCause.TIMEOUT
            if response.status == "timeout"
            else EnumDelegationTerminalFailureCause.QUALITY_GATE_REFUSED
            if response.status == "completed" and not response.quality_gate_passed
            else resolve_terminal_failure_cause(
                response.attempts, error_message=str(data.get("error_message") or "")
            )
            or EnumDelegationTerminalFailureCause.NO_TERMINAL
        )
    if not str(data.get("error_message") or "").strip():
        cause = EnumDelegationTerminalFailureCause(data["terminal_failure_cause"])
        said = next(
            (
                words
                for attempt in reversed(response.attempts)
                if (words := attempt.error_message.strip())
            ),
            "",
        )
        data["error_message"] = (
            f"delegation ended as {cause.value}; its last attempt reported: "
            f"{scrub_secrets(said)[:_PROVIDER_REASON_MAX_CHARS]}"
            if said
            else f"delegation ended as {cause.value} and the dispatch gave no reason: "
            f"{len(response.attempts)} attempt(s) are on its record"
        )


def delegate_skill_terminal_from_response(
    response: ModelDelegateSkillResponse,
) -> ModelDelegateSkillCompleted | ModelDelegateSkillFailed:
    """Return the typed terminal variant for a delegation response.

    Pure boundary conversion. Both variants serialize to the same flat payload
    the delegation projection already consumes; only the Python class identity
    selects the contract-owned terminal topic.

    When the composite verdict is negative but the port reported ``completed``,
    the status is CORRECTED to ``failed`` rather than carried onto the wire —
    the projection derives ``terminal_ok`` from ``status``, so leaving the
    port's claim intact would move the lie one hop downstream instead of
    ending it. The correction is recorded in ``error_message`` when the port
    left that empty, so the durable row explains itself.
    """
    if delegate_skill_succeeded(response):
        return ModelDelegateSkillCompleted.model_validate(
            response.model_dump(mode="python")
        )
    data = response.model_dump(mode="python")
    if response.terminal_construction_failed:
        # Internal conversion must retain the decoded distinction even though
        # this consumer release does not publish the forthcoming wire keys.
        data.update(
            operational_outcome=_CONSTRUCTION_FAILED,
            content_verdict="undetermined",
            terminal_failure_reason=_CONSTRUCTION_FAILED,
        )
    if (
        not data.get("error_message")
        and (
            response.terminal_failure_cause
            or resolve_terminal_failure_cause(response.attempts)
        )
        is EnumDelegationTerminalFailureCause.PROVIDER_ERROR
    ):
        # OMN-27999: a provider's 400 keeps its error type and message.
        data["error_message"] = provider_failure_reason(response.attempts)
    if data.get("status") == "completed":
        data["status"] = "failed"
        data["quality_gate_passed"] = False
        if (
            data.get("required_quality_bar") is not None
            and data.get("score_vs_required_bar") is not None
            and not data.get("failed_acceptance_criteria")
        ):
            data["failed_acceptance_criteria"] = (
                "composite delegate-skill terminal verdict failed",
            )
        failed_acceptance = declares_failed_acceptance(response)
        if (
            failed_acceptance
            and data.get("terminal_failure_cause") is None
            and response.attempts_count > 0
        ):
            # OMN-21607: the run was decided by the acceptance check, so the
            # failed terminal names that cause, not an empty one.
            data["terminal_failure_cause"] = (
                EnumDelegationTerminalFailureCause.QUALITY_GATE_REFUSED
            )
        if not data.get("error_message"):
            cause = response.terminal_failure_cause
            data["error_message"] = (
                f"delegation terminalized as failed: {cause.value}"
                if cause is not None
                else (
                    "delegation failed its acceptance check: "
                    f"{failed_acceptance_reason(response)}"
                    if failed_acceptance
                    else (
                        "delegation terminalized as failed: no attempt in the "
                        "escalation ladder passed the quality gate"
                    )
                )
            )
    if not response.terminal_construction_failed:
        _name_a_silent_failure(response, data)
    return ModelDelegateSkillFailed.model_validate(data)


__all__ = [
    "CALLER_LANE_WIRE_KEY",
    "ESCALATION_LIMIT_PORT_REASON",
    "NOT_AN_EXHAUSTED_LADDER",
    "SESSION_ID_WIRE_KEY",
    "TICKET_ID_WIRE_KEY",
    "ModelDelegateSkillAttemptRecord",
    "ModelDelegateSkillCompleted",
    "ModelDelegateSkillFailed",
    "ModelDelegateSkillResponse",
    "ModelDelegateSkillResponseMetrics",
    "declares_failed_acceptance",
    "delegate_skill_succeeded",
    "delegate_skill_terminal_from_response",
    "failed_acceptance_reason",
    "ladder_is_handed_back",
    "names_unanswered_settings_store",
    "provider_failure_reason",
    "resolve_end_of_ladder_reason",
    "resolve_terminal_failure_cause",
]
