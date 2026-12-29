# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed projection models for delegate-skill terminal events."""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Protocol, Self
from uuid import UUID

from omnibase_core.models.delegation.wire import ModelPremiumCounterfactual
from omnibase_infra.models.delegation.model_delegation_cohort_key import (
    ModelDelegationCohortKey,
)
from pydantic import (
    AliasChoices,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    PrivateAttr,
    TypeAdapter,
    ValidationError,
    field_validator,
    model_validator,
)

from omnimarket.models.delegation.wire.model_delegate_skill_response import (
    ModelDelegateSkillResponse,
    declares_failed_acceptance,
    failed_acceptance_reason,
)

logger = logging.getLogger(__name__)


class CounterfactualBuilder(Protocol):
    """Builds a pinned premium counterfactual from served token counts.

    OMN-13629: the canonical ``ModelDelegationResult`` terminal does not carry a
    pinned counterfactual, so the savings source re-derives it from the served
    tokens. The builder is injected (rather than importing ``omnimarket.pricing``
    here) to keep this model module free of pricing-manifest I/O and circular
    imports. ``omnimarket.pricing.build_premium_counterfactual`` satisfies this
    Protocol.
    """

    def __call__(
        self, *, prompt_tokens: int, completion_tokens: int
    ) -> ModelPremiumCounterfactual | None: ...


def _coerce_int(*candidates: object) -> int:
    """Return the first candidate coercible to a non-negative int, else 0."""
    for candidate in candidates:
        if isinstance(candidate, bool):
            continue
        if isinstance(candidate, int):
            return candidate if candidate >= 0 else 0
        if isinstance(candidate, float) and candidate.is_integer() and candidate >= 0:
            return int(candidate)
    return 0


# Materializer provenance versions (OMN-12606 / OMN-12488 acceptance-extension).
# PROJECTION_VERSION identifies the projection/schema contract of the
# delegation_events row; REDUCER_VERSION identifies the reducer logic that
# materialized it. Both are stamped on every reducer-materialized row so the
# proof packet can attribute a fresh terminal delegation event to a known
# materializer without an operator backfill.
PROJECTION_VERSION = "1.0.0"
REDUCER_VERSION = "1.0.0"


class ModelProjectionEnvelopeMetadata(BaseModel):
    """Subset of ONEX envelope metadata used by projection materializers."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    envelope_timestamp: AwareDatetime | None = Field(default=None)


class ModelDelegateSkillTerminalProjection(ModelDelegateSkillResponse):
    """Delegate-skill terminal event plus projection-owned metadata."""

    model_config = ConfigDict(frozen=True, extra="ignore", populate_by_name=True)

    _attempts_count_reported: bool = PrivateAttr(default=False)

    # OMN-18534: this count is stored as turn_count, so it is a JSON integer:
    # "2" and true are refused here, never coerced to 2 and 1. The response
    # model keeps its lax field for every other reader of the wire.
    attempts_count: int = Field(
        default=1,
        ge=0,
        strict=True,
        description="Authoritative total inference calls the producer stated "
        "(OMN-19004); strict so a string or a bool is never read as a count.",
    )

    emitted_at: AwareDatetime = Field(
        default_factory=lambda: datetime.now(UTC),
        validation_alias=AliasChoices("emitted_at", "emittedAt", "timestamp"),
    )
    # Projection keeps UUID objects; the wire response stores canonical strings.
    session_id: UUID | None = Field(  # type: ignore[assignment]
        default=None,
        validation_alias=AliasChoices("session_id", "sessionId"),
    )
    # string-id-ok: tenant_id is a named tenant identifier, not a UUID
    # Carried from the delegation FSM's declared tenant identity. A missing
    # value is refused by the terminal writer before SQL (OMN-20651).
    tenant_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices("tenant_id", "tenantId"),
    )
    machine_id: UUID | None = Field(
        default=None,
        validation_alias=AliasChoices("machine_id", "machineId"),
    )
    repo_name: str | None = Field(
        default=None,
        validation_alias=AliasChoices("repo_name", "repoName", "repo"),
    )
    prompt_text: str = Field(
        default="",
        validation_alias=AliasChoices("prompt_text", "promptText", "prompt"),
    )
    context_pack_hash: str = Field(
        default="",
        validation_alias=AliasChoices("context_pack_hash", "contextPackHash"),
    )
    model_cloud_baseline: str = Field(
        default="",
        validation_alias=AliasChoices(
            "model_cloud_baseline",
            "modelCloudBaseline",
            "baseline_model",
            "baselineModel",
        ),
    )
    # OMN-18930 (K3 of OMN-18925): the delegation cohort key the consumer that
    # ran this delegation stamped on its terminal -- every dimension that must
    # be equal before two runs' outcomes are compared (the typed shape is
    # omnibase_infra's ModelDelegationCohortKey). Declared here, on the
    # consumer, before any producer emits it. Deliberately a raw JSON value
    # rather than the key model: a malformed key is refused by the projection's
    # cohort-key fold into the row's cohort_key_refusal column, and must never
    # dead-letter the delegation's own row. None means the terminal carried no
    # key, and the projection then names no cohort-key column at all.
    cohort_key: JsonValue | None = Field(
        default=None,
        validation_alias=AliasChoices("cohort_key", "cohortKey"),
    )
    # OMN-18889 (score half, plan row G2): the terminal attempt's graded score
    # and the task class's declared bar, as the producer measured them. Both
    # were dropped here because this model is ``extra="ignore"`` and declared
    # neither. ``None`` means the terminal was never scored (a transport
    # failure): it is deliberately NOT derived from the inherited
    # ``quality_score``, whose default of 0.0 would turn every unscored
    # terminal into a graded zero in the response-quality baseline.
    actual_score: float | None = Field(
        default=None,
        ge=0.0,
        le=1.0,
        validation_alias=AliasChoices("actual_score", "actualScore"),
    )
    # The deployed producer names the bar ``required_quality_bar``, inherited
    # from ModelDelegateSkillResponse; use it as the last alias fallback.
    required_bar: float | None = Field(
        default=None,
        ge=0.0,
        le=1.0,
        validation_alias=AliasChoices(
            "required_bar", "requiredBar", "required_quality_bar"
        ),
    )
    # OMN-19514 (decision-workflow eval plan, Task 4): the ticket the delegation
    # worked, so the row can be joined to the ticket and to the DoD verdicts for
    # it. Declared here, on the consumer, before any producer emits it. An
    # unconstrained string on purpose, and any non-string value is decoded as
    # its text: a malformed value is refused by the projection's ticket fold
    # and must never dead-letter the delegation's own row. None means the
    # terminal carried no ticket, and the projection then names no ticket
    # column at all.
    ticket_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices("ticket_id", "ticketId"),
    )

    # OMN-19860: the ledger lane that issued the delegation, so per-lane
    # delegation use is queryable from the event stream instead of inferred
    # from ledger windows. Declared here, on the consumer, before any producer
    # emits it; decoded exactly like ``ticket_id``: any non-string value is
    # decoded as its text, and a malformed value is refused by the projection's
    # caller-lane fold and never dead-letters the delegation's own row.
    caller_lane: str | None = Field(
        default=None,
        validation_alias=AliasChoices("caller_lane", "callerLane"),
    )

    # OMN-20606: the delegation this one falls back or escalates from, the kind
    # of relation, and why the parent failed (delegation_lineage.py). Declared
    # here, on the consumer, as text decoded like ``caller_lane``: a malformed
    # value is refused by the projection's lineage fold and never dead-letters
    # the delegation's own row.
    parent_correlation_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices("parent_correlation_id", "parentCorrelationId"),
    )
    lineage_kind: str | None = Field(
        default=None,
        validation_alias=AliasChoices("lineage_kind", "lineageKind"),
    )
    parent_failure_cause: str | None = Field(
        default=None,
        validation_alias=AliasChoices("parent_failure_cause", "parentFailureCause"),
    )

    @field_validator(
        "ticket_id",
        "caller_lane",
        "parent_correlation_id",
        "lineage_kind",
        "parent_failure_cause",
        mode="before",
    )
    @classmethod
    def _attribution_as_text(cls, value: object) -> str | None:
        if value is None or isinstance(value, str):
            return value
        return json.dumps(value, sort_keys=True, default=str)

    @field_validator("session_id", mode="before")
    @classmethod
    def _non_uuid_session_is_no_session(cls, value: object) -> object:
        """OMN-19860: a session id that is not a UUID decodes as no session.

        The session is attribution. A producer that sent free text (a hook's
        own session label, an empty string) used to fail the whole terminal
        decode, which dead-letters the delegation's own row; the row is worth
        more than its attribution, so the session alone is dropped, loudly.
        """
        if value is None or isinstance(value, UUID):
            return value
        try:
            return UUID(str(value))
        except ValueError:
            logger.warning(
                "delegate-skill terminal session_id %r is not a UUID; "
                "projecting the row with no session",
                value,
            )
            return None

    @field_validator("repo_name")
    @classmethod
    def _blank_string_to_none(cls, value: str | None) -> str | None:
        if value is None:
            return None
        text = value.strip()
        return text or None

    @field_validator("prompt_text")
    @classmethod
    def _blank_prompt_to_empty(cls, value: str) -> str:
        # Only an all-whitespace prompt collapses to "". Any other prompt is kept
        # byte for byte: stripping it dropped the trailing newline and made the
        # stored row unequal to the sent prompt, so it could not be replayed.
        return value if value.strip() else ""

    @field_validator("context_pack_hash")
    @classmethod
    def _blank_context_pack_hash_to_empty(cls, value: str) -> str:
        return value.strip()

    @field_validator("model_cloud_baseline")
    @classmethod
    def _blank_baseline_to_empty(cls, value: str) -> str:
        return value.strip()

    def cohort_key_validation_refusal(self) -> str | None:
        """Validate carried cohort evidence without rejecting its terminal.

        An invalid key is persisted as a named refusal by the cohort fold.
        It must not dead-letter an otherwise valid delegation event, and the
        original wire value must not be normalized or filled from defaults.
        """
        if self.cohort_key is None:
            return None
        try:
            ModelDelegationCohortKey.model_validate(self.cohort_key)
        except ValidationError as exc:
            error = exc.errors(
                include_url=False, include_context=False, include_input=False
            )[0]
            path = ".".join(str(part) for part in error["loc"])
            return f"invalid cohort_key: {path} ({error['type']})"
        return None

    @classmethod
    def from_payload(
        cls,
        payload: Mapping[str, object],
    ) -> ModelDelegateSkillTerminalProjection:
        """Validate broker payload using the declared terminal response model."""
        terminal = cls.model_validate(_payload_with_envelope_timestamp(payload))
        terminal.record_raw_attempts_count(payload.get("attempts_count") is not None)
        return terminal

    def record_raw_attempts_count(self, reported: bool) -> None:
        """Note whether the raw payload stated ``attempts_count`` (OMN-18534)."""
        self._attempts_count_reported = reported

    @property
    def turn_count_reported(self) -> bool:
        """True when the raw payload stated ``attempts_count``.

        The response model derives an omitted count from the attempt list, so
        ``attempts_count`` is always set on the model; only the raw payload can
        say whether the producer reported one (OMN-18534).
        """
        return self._attempts_count_reported

    @property
    def has_attempt_record(self) -> bool:
        """True when the terminal lists an attempt it made."""
        return bool(self.attempts)


class ModelDelegationEventProjectionRow(BaseModel):
    """Typed row for delegation_events upserts."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID
    session_id: UUID | None = None
    # string-id-ok: tenant_id is a named tenant identifier, not a UUID
    tenant_id: str | None = None
    timestamp: AwareDatetime
    task_type: str
    delegated_to: str
    model_name: str
    delegated_by: str
    quality_gate_passed: bool | None
    quality_gates_checked: tuple[str, ...]
    quality_gates_failed: tuple[str, ...]
    quality_gate_detail: str
    # OMN-20717: NULL for a call that was not priced, never an invented zero.
    cost_usd: Decimal | None
    cost_savings_usd: Decimal
    # OMN-24615 AC8: NULL for a call that did not complete and timed nothing (latency 0), never a measured 0 ms.
    latency_ms: int | None
    repo_name: str | None = None
    is_shadow: bool = False
    prompt_text: str | None = None
    response_text: str | None = None
    context_pack_hash: str = ""
    tokens_input: int
    tokens_output: int
    tokens_to_compliance: int
    compliance_attempts: int
    pricing_manifest_version: int = 0
    premium_counterfactual: ModelPremiumCounterfactual | None = None
    projection_version: str = PROJECTION_VERSION
    reducer_version: str = REDUCER_VERSION

    @classmethod
    def from_terminal_event(
        cls,
        event: ModelDelegateSkillTerminalProjection,
    ) -> ModelDelegationEventProjectionRow:
        metrics = event.metrics
        delegated_to = event.model_name or event.provider or "delegate-skill"
        tokens_to_compliance = metrics.tokens_to_compliance or metrics.total_tokens
        # OMN-21607: a row that failed its acceptance check says which
        # criterion it failed, not just the status the port reported.
        quality_detail = (
            event.error_message
            or (
                failed_acceptance_reason(event)
                if declares_failed_acceptance(event)
                else ""
            )
            or event.status
        )
        return cls(
            correlation_id=event.correlation_id,
            session_id=event.session_id,
            tenant_id=event.tenant_id,
            timestamp=event.emitted_at,
            task_type=event.task_type,
            delegated_to=delegated_to,
            model_name=event.model_name,
            delegated_by="delegate-skill-orchestrator",
            quality_gate_passed=event.quality_gate_passed,
            quality_gates_checked=("delegate-skill-terminal",),
            quality_gates_failed=tuple(event.quality_gates_failed),
            quality_gate_detail=quality_detail,
            # OMN-20717 AC2: a call whose rungs reported a source and none was
            # measured was not priced; its zero is unknown, stored as NULL. A
            # measured zero (a free local model) stays zero.
            cost_usd=(
                None
                if metrics.cost_measured is False and metrics.cost_usd == 0
                else Decimal(str(metrics.cost_usd))
            ),
            # The legacy delegation_events projection has a NOT NULL savings
            # column. Keep that compatibility projection numeric; the typed
            # receipt and savings_estimates row preserve unresolved as null.
            cost_savings_usd=Decimal(str(metrics.cost_savings_usd or 0.0)),
            latency_ms=(
                None
                if metrics.latency_ms == 0 and event.status != "completed"
                else metrics.latency_ms
            ),
            repo_name=event.repo_name,
            prompt_text=event.prompt_text,
            # OMN-13596: never write a timeout/error string into response_text
            # for a PASS terminal. The ``error_message`` fallback is intentional
            # on the FAILED path (no ``response`` but there is a useful failure
            # reason). On the PASS path, ``error_message`` carries a stale
            # timeout string from the caller's Kafka-wait timeout, not the
            # model's answer. Guard: only fall through to error_message when
            # quality_gate_passed is False.
            response_text=(
                event.response
                or (event.error_message if not event.quality_gate_passed else None)
                or None
            ),
            context_pack_hash=event.context_pack_hash,
            tokens_input=metrics.input_tokens,
            tokens_output=metrics.output_tokens,
            tokens_to_compliance=tokens_to_compliance,
            compliance_attempts=metrics.compliance_attempts,
            pricing_manifest_version=event.pricing_manifest_version,
            # OMN-13355: carry the pinned premium counterfactual onto the row.
            premium_counterfactual=metrics.premium_counterfactual,
            projection_version=PROJECTION_VERSION,
            reducer_version=REDUCER_VERSION,
        )


class ModelDelegateSkillSavingsProjection(BaseModel):
    """Typed row for savings_estimates derived from a terminal delegation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    event_timestamp: AwareDatetime
    session_id: UUID
    model_local: str
    model_cloud_baseline: str
    baseline_source: str = "fixed_default"
    pricing_manifest_version: int = Field(default=0, ge=0)
    local_cost_usd: Decimal
    cloud_cost_usd: Decimal
    savings_usd: Decimal
    repo_name: str | None = None
    machine_id: UUID | None = None
    # string-id-ok: tenant_id is a named tenant identifier, not a UUID
    tenant_id: str | None = None
    # OMN-15533: the task CLASS and the served token counts. Both constructors
    # below already had these in hand — from_terminal_event from the terminal's
    # metrics, from_task_delegated_event from the token basis the counterfactual
    # was computed over — and dropped them, leaving savings_estimates with no
    # column the read view could select. projection_delegation_savings filled the
    # hole with `model_local AS task_type` and a hardcoded 0/0, so a task class of
    # "escalation" rendered as "gemini-2.5-flash". Carried through to the row now
    # (migration 082); None means "not recorded", never a substituted value.
    task_type: str = Field(
        default="",
        description=(
            "Task class from the source terminal (e.g. 'escalation', 'document'). "
            "Never a model identifier."
        ),
    )
    prompt_tokens: int | None = Field(
        default=None,
        ge=0,
        description="Served input tokens. None = not recorded by the source.",
    )
    completion_tokens: int | None = Field(
        default=None,
        ge=0,
        description="Served output tokens. None = not recorded by the source.",
    )

    # OMN-20274, step 1 of 2 (OMN-19969): tolerate the baseline keys omnimarket
    # #3172 adds to this row before they are declared (see the response model).
    # Only an undeclared key is dropped, so this is a no-op once declared.
    @model_validator(mode="before")
    @classmethod
    def _tolerate_baseline_keys_before_they_are_declared(cls, data: Any) -> Any:
        if not isinstance(data, Mapping):
            return data
        undeclared = {
            key
            for key in ("baseline_source", "pricing_manifest_version")
            if key in data and key not in cls.model_fields
        }
        if not undeclared:
            return data
        return {key: item for key, item in data.items() if key not in undeclared}

    @model_validator(mode="after")
    def _amounts_match(self) -> Self:
        if self.savings_usd != self.cloud_cost_usd - self.local_cost_usd:
            raise ValueError("savings_usd must equal cloud_cost_usd - local_cost_usd")
        return self

    @property
    def _has_token_basis(self) -> bool:
        """Whether the source actually recorded the tokens this row was built on.

        ``None`` means the source recorded nothing. A recorded total of zero is
        also not a basis: both constructors only produce a row for a saving > 0,
        so a zero-token total contradicts the saving rather than evidencing it.
        """
        return (self.prompt_tokens or 0) + (self.completion_tokens or 0) > 0

    @property
    def savings_method(self) -> str:
        """How the SAVING was obtained — stated by the code that computed it.

        OMN-15533. Both constructors work from a measured local cost against a
        cloud baseline tied to really-served tokens: ``from_terminal_event`` takes
        the terminal's own reported ``cost_savings_usd`` alongside the metrics it
        served the call with, and ``from_task_delegated_event`` takes a
        counterfactual that pins the exact ``tokens_in``/``tokens_out`` its cost
        was computed over. That is OMN-13629's measurement, so this row may claim
        ``measured`` when — and only when — that token basis was actually
        recorded; otherwise it refuses to ``estimated``.

        This is NOT the read view's retired ``tokens > 0`` rule. There, a view with
        no access to how a number was produced guessed a provenance for it, and
        mislabelled every estimate that happened to carry token counts. Here the
        writer states a fact about a computation it performed itself. The
        distinction is the whole point of persisting the value instead of
        re-deriving it downstream.
        """
        return "measured" if self._has_token_basis else "estimated"

    @property
    def usage_source(self) -> str:
        """Cost provenance, in the consumer contract's vocabulary.

        Mirrors :attr:`savings_method`, except that an unrecorded token basis is
        reported as the contract's explicit refusal value (``unknown``) rather
        than floored to ``estimated`` — ``usage_source`` has somewhere to put "we
        do not know", and ``savings_method`` does not.
        """
        return "measured" if self._has_token_basis else "unknown"

    @classmethod
    def from_terminal_event(
        cls,
        event: ModelDelegateSkillTerminalProjection,
        *,
        baseline_model: str,
    ) -> ModelDelegateSkillSavingsProjection | None:
        if event.metrics.cost_savings_usd is None or event.baseline_state != "RESOLVED":
            return None
        savings_usd = Decimal(str(event.metrics.cost_savings_usd))
        if savings_usd <= 0:
            return None
        local_cost_usd = Decimal(str(event.metrics.cost_usd))
        model_local = event.model_name or event.provider
        if not model_local:
            return None
        return cls(
            event_timestamp=event.emitted_at.replace(microsecond=0),
            session_id=event.correlation_id,
            model_local=model_local,
            model_cloud_baseline=event.model_cloud_baseline or baseline_model,
            baseline_source=event.baseline_source,
            pricing_manifest_version=event.pricing_manifest_version,
            local_cost_usd=local_cost_usd,
            cloud_cost_usd=local_cost_usd + savings_usd,
            savings_usd=savings_usd,
            repo_name=event.repo_name,
            machine_id=event.machine_id,
            tenant_id=event.tenant_id,
            # OMN-15533: the terminal's own task class and served tokens — the
            # same values ModelDelegationEventProjectionRow.from_terminal_event
            # already writes to delegation_events.
            task_type=event.task_type,
            prompt_tokens=event.metrics.input_tokens,
            completion_tokens=event.metrics.output_tokens,
        )

    @classmethod
    def from_task_delegated_event(
        cls,
        event: ModelTaskDelegatedSavingsSource,
        *,
        baseline_model: str,
    ) -> ModelDelegateSkillSavingsProjection | None:
        """Materialize a savings_estimates row from a canonical task-delegated
        SOURCE event (OMN-12494).

        This closes the projection gap: previously savings_estimates was only
        materialized from the derived delegate-skill terminal event, so the
        Delegation Savings widget stayed truthfully-empty for the canonical
        ``onex.evt.omniclaude.task-delegated.v1`` stream that drives
        delegation_events. The figures are MEASUREMENTS, not estimates — the
        local cost is the serving tier's measured actual cost (OMN-13355) and the
        cloud baseline is the pinned premium counterfactual:

            local_cost_usd  = cost_usd                         (measured actual)
            cloud_cost_usd  = counterfactual_cost_usd          (pinned baseline)
            savings_usd     = cloud_cost_usd - local_cost_usd

        Returns ``None`` (truthful no-row) when there is no pinned premium
        counterfactual to defend the saving, or the resulting saving is <= 0 —
        the dashboard's truthful-empty state is preserved, never fixture data.
        """
        counterfactual = event.premium_counterfactual
        if counterfactual is None:
            return None
        local_cost_usd = Decimal(str(event.cost_usd))
        cloud_cost_usd = counterfactual.counterfactual_cost_usd
        savings_usd = cloud_cost_usd - local_cost_usd
        if savings_usd <= 0:
            return None
        model_local = event.model_name or event.delegated_to
        if not model_local:
            return None
        return cls(
            event_timestamp=event.resolved_timestamp().replace(microsecond=0),
            session_id=event.correlation_id,
            model_local=model_local,
            model_cloud_baseline=counterfactual.model or baseline_model,
            local_cost_usd=local_cost_usd,
            cloud_cost_usd=cloud_cost_usd,
            savings_usd=savings_usd,
            repo_name=event.repo,
            machine_id=None,
            tenant_id=event.tenant_id,
            # OMN-15533: task_type is a REQUIRED field on the source event, and
            # the counterfactual pins the exact token counts its cost was derived
            # from (ModelPremiumCounterfactual.tokens_in/tokens_out). Reading the
            # tokens back off the counterfactual keeps the row self-consistent:
            # the persisted counts are provably the ones cloud_cost_usd was
            # computed over, so a verifier can recompute the saving from the row.
            task_type=event.task_type,
            prompt_tokens=counterfactual.tokens_in,
            completion_tokens=counterfactual.tokens_out,
        )


class ModelTaskDelegatedSavingsSource(BaseModel):
    """Canonical task-delegated SOURCE event fields needed to materialize a
    savings_estimates row (OMN-12494).

    Parsed from ``onex.evt.omniclaude.task-delegated.v1`` — the same stream that
    drives the delegation_events projection. Carries the measured actual cost
    (OMN-13355) and the pinned premium counterfactual (OMN-13355) so the savings
    materialization is a measurement, not an estimate. ``extra="ignore"`` so the
    rich task-delegated payload (quality gates, tokens, scores) parses cleanly.
    """

    model_config = ConfigDict(frozen=True, extra="ignore")

    correlation_id: UUID = Field(
        ..., description="Unique correlation ID; the savings row identity key."
    )
    task_type: str = Field(..., min_length=1)
    delegated_to: str = Field(default="")
    model_name: str = Field(default="")
    repo: str | None = Field(default=None)
    cost_usd: Decimal = Field(default=Decimal("0"), ge=Decimal("0"))
    premium_counterfactual: ModelPremiumCounterfactual | None = Field(default=None)
    timestamp: AwareDatetime | None = Field(default=None)
    # string-id-ok: tenant_id is a named tenant identifier, not a UUID
    tenant_id: str | None = Field(default=None)

    @field_validator("repo", mode="before")
    @classmethod
    def _blank_repo_to_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    def resolved_timestamp(self) -> datetime:
        """Event timestamp, defaulting to now() only when the source omits it."""
        return self.timestamp or datetime.now(tz=UTC)

    @classmethod
    def from_payload(
        cls,
        payload: Mapping[str, object],
    ) -> ModelTaskDelegatedSavingsSource:
        return cls.model_validate(_payload_with_envelope_timestamp(payload))

    @classmethod
    def from_canonical_payload(
        cls,
        payload: Mapping[str, object],
        *,
        counterfactual_builder: CounterfactualBuilder,
    ) -> ModelTaskDelegatedSavingsSource:
        """Build the savings source from a canonical ``ModelDelegationResult``
        terminal payload (``delegation-{completed,failed}.v1``).

        OMN-13629 (WS-F Phase 1): the savings projection was repointed off the
        legacy compat ``task-delegated.v1`` event onto the single canonical
        terminal. The canonical ``ModelDelegationResult`` wire DTO uses different
        field names and — unlike the compat event — does NOT carry a pinned
        ``premium_counterfactual``. The cloud-baseline counterfactual is instead
        re-derived from the served tokens via ``counterfactual_builder`` (the same
        ``omnimarket.pricing.build_premium_counterfactual`` the orchestrator used
        to pin it originally), so the saving stays a deterministic, auditable
        MEASUREMENT recomputed from the same authoritative cost/token figures —
        not an estimate and not fixture data.

        Field mapping (canonical -> savings source):
          * ``model_used``                 -> ``model_name`` / ``delegated_to``
          * ``cumulative_attempt_cost``    -> ``cost_usd`` (total metered spend
            across all attempted tiers; falls back to ``final_attempt_cost``)
          * ``cumulative_input_tokens`` /
            ``cumulative_output_tokens``   -> counterfactual token basis (falls
            back to ``prompt_tokens`` / ``completion_tokens``)

        A saving is only banked on a SUCCEEDED delegation (``quality_passed`` is
        True): a FAILED terminal delivered no useful work, so claiming a saving
        against it would overstate savings. This mirrors the pre-OMN-13629 emitter
        semantic, where the orchestrator pinned ``premium_counterfactual=None`` on
        every failure path. A failed terminal therefore yields
        ``premium_counterfactual=None`` -> truthful no-row.

        Returns a source with ``premium_counterfactual=None`` when the terminal
        failed, or when no counterfactual can be derived (e.g. zero served tokens,
        or the baseline model is absent from the pricing manifest) — the
        projection then yields a truthful no-row, never a placeholder.
        """
        correlation_id = payload.get("correlation_id")
        task_type = payload.get("task_type") or "unknown"
        model_used = str(payload.get("model_used") or "")
        cumulative_cost = payload.get("cumulative_attempt_cost")
        if (
            not isinstance(cumulative_cost, int | float)
            or isinstance(cumulative_cost, bool)
            or float(cumulative_cost) < 0.0
        ):
            cumulative_cost = payload.get("final_attempt_cost")
        cost_usd = (
            float(cumulative_cost)
            if isinstance(cumulative_cost, int | float)
            and not isinstance(cumulative_cost, bool)
            and float(cumulative_cost) >= 0.0
            else 0.0
        )

        counterfactual = cls.counterfactual_from_canonical_payload(
            payload, counterfactual_builder=counterfactual_builder
        )

        source_payload: dict[str, object] = {
            "correlation_id": correlation_id,
            "task_type": task_type,
            "delegated_to": model_used,
            "model_name": model_used,
            "cost_usd": cost_usd,
            "premium_counterfactual": (
                counterfactual.model_dump(mode="json")
                if counterfactual is not None
                else None
            ),
        }
        timestamp = payload.get("timestamp") or payload.get("emitted_at")
        if timestamp is not None:
            source_payload["timestamp"] = timestamp
        # OMN-14058 (OPERATOR-ACCEPTED INTERIM): carry the canonical terminal's
        # tenant_id (when the delegation FSM resolved one) so the savings row
        # stamps a real tenant instead of the 'omninode' column default.
        tenant_id = payload.get("tenant_id")
        if tenant_id is not None:
            source_payload["tenant_id"] = tenant_id
        return cls.from_payload(source_payload)

    @classmethod
    def counterfactual_from_canonical_payload(
        cls,
        payload: Mapping[str, object],
        *,
        counterfactual_builder: CounterfactualBuilder,
    ) -> ModelPremiumCounterfactual | None:
        """The token-derived baseline shared by the savings and delegation rows.

        The delegation projection must retain this basis even if shutdown
        prevented the outer terminal from pinning one. Reading only pricing
        inputs keeps its legacy correlation/tenant validation unchanged.
        """
        if not bool(payload.get("quality_passed")):
            return None
        prompt_tokens = _coerce_int(
            payload.get("cumulative_input_tokens"), payload.get("prompt_tokens")
        )
        completion_tokens = _coerce_int(
            payload.get("cumulative_output_tokens"), payload.get("completion_tokens")
        )
        if prompt_tokens + completion_tokens == 0:
            return None
        return counterfactual_builder(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
        )


def _payload_with_envelope_timestamp(
    payload: Mapping[str, object],
) -> dict[str, object]:
    normalized = {key: value for key, value in payload.items() if key != "_envelope"}
    if not _has_timestamp(normalized):
        # OMN-27552: the runtime-kernel seam injects the envelope time as the
        # typed key ``_envelope_timestamp`` and attaches no ``_envelope``
        # (OMN-18326). Reading only ``_envelope`` let every terminal on that
        # pod fall back to the wall clock.
        injected = payload.get("_envelope_timestamp")
        envelope = payload.get("_envelope")
        if injected is not None:
            metadata = ModelProjectionEnvelopeMetadata.model_validate(
                {"envelope_timestamp": injected}
            )
            if metadata.envelope_timestamp is not None:
                normalized["emitted_at"] = metadata.envelope_timestamp
        elif isinstance(envelope, Mapping):
            metadata = ModelProjectionEnvelopeMetadata.model_validate(envelope)
            if metadata.envelope_timestamp is not None:
                normalized["emitted_at"] = metadata.envelope_timestamp
    return normalized


#: The payload keys ``ModelDelegateSkillTerminalProjection.emitted_at`` reads,
#: in its alias order.
_TERMINAL_TIME_KEYS = ("emitted_at", "emittedAt", "timestamp")
_AWARE_DATETIME: TypeAdapter[datetime] = TypeAdapter(AwareDatetime)


def _has_timestamp(payload: Mapping[str, object]) -> bool:
    return any(payload.get(key) is not None for key in _TERMINAL_TIME_KEYS)


def terminal_event_time(payload: Mapping[str, object]) -> datetime | None:
    """The time ``from_payload`` records for a delegate-skill terminal, or None.

    OMN-19996. The same rule the delegation_events row's ``timestamp`` comes
    from: the payload's own ``emitted_at`` (or its aliases) when present, else
    the wire envelope's ``envelope_timestamp``. Where ``from_payload`` would
    fall back to the current time this returns None, so a caller never records
    an invented time. Raises ``ValidationError`` for a value that is not an
    aware time, as ``from_payload`` does.
    """
    normalized = _payload_with_envelope_timestamp(payload)
    for key in _TERMINAL_TIME_KEYS:
        value = normalized.get(key)
        if value is not None:
            return _AWARE_DATETIME.validate_python(value)
    return None


__all__ = [
    "PROJECTION_VERSION",
    "REDUCER_VERSION",
    "ModelDelegateSkillSavingsProjection",
    "ModelDelegateSkillTerminalProjection",
    "ModelDelegationEventProjectionRow",
    "ModelProjectionEnvelopeMetadata",
    "ModelTaskDelegatedSavingsSource",
    "terminal_event_time",
]
