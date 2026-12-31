"""HandlerProjectionDelegation — project task-delegated events to DB.

Consumes onex.evt.omniclaude.task-delegated.v1 and UPSERTs into
the delegation_events table. Dedup by correlation_id.

Target table schema (from omnidash, OMN-2284):
  id UUID PRIMARY KEY DEFAULT gen_random_uuid()
  correlation_id TEXT UNIQUE NOT NULL
  session_id TEXT
  timestamp TIMESTAMPTZ NOT NULL DEFAULT NOW()
  task_type TEXT NOT NULL
  delegated_to TEXT NOT NULL
  model_name TEXT DEFAULT ''
  delegated_by TEXT
  quality_gate_passed BOOLEAN DEFAULT false
  quality_gates_checked INT
  quality_gates_failed INT
  quality_gates_checked_jsonb JSONB
  quality_gates_failed_jsonb JSONB
  cost_usd NUMERIC DEFAULT 0
  cost_savings_usd NUMERIC DEFAULT 0
  delegation_latency_ms INT
  repo TEXT
  is_shadow BOOLEAN DEFAULT false
  llm_call_id TEXT
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime
from decimal import Decimal
from enum import Enum
from functools import partial
from pathlib import Path
from typing import Any, Protocol
from uuid import UUID

import yaml
from omnibase_core.enums.enum_delegation_terminal_failure_cause import (
    EnumDelegationTerminalFailureCause,
)
from omnibase_core.enums.enum_tier_cost_type import EnumTierCostType
from omnibase_core.models.delegation.wire import ModelPremiumCounterfactual
from omnibase_core.models.projection.model_upsert_plan import WRITE_ATTESTATION_COLUMNS
from pydantic import BaseModel, ConfigDict, Field

from omnimarket.enums.enum_delegation_attempt_kind import EnumDelegationAttemptKind
from omnimarket.events.delegation_judge_verdict import (
    ModelDelegationJudgeVerdictEvent,
)
from omnimarket.events.topics import (
    DELEGATE_SKILL_COMPLETED_TOPIC_V1,
    DELEGATE_SKILL_FAILED_TOPIC_V1,
)
from omnimarket.handlers.delivery_timing import log_delivery_duration
from omnimarket.handlers.handler_modelled_terminal_savings import (
    apply_modelled_terminal_savings,
)
from omnimarket.handlers.routing.byok_provider_backends import (
    byok_declared_price_per_1m,
    resolve_byok_backend_by_id,
)
from omnimarket.inference.task_class_authority import (
    resolve_task_class_execution_required,
)
from omnimarket.models.boundary_failure_terminal import (
    acknowledge_boundary_failure_terminal,
)
from omnimarket.models.delegation.delegation_caller_lane import caller_lane_refusal
from omnimarket.models.delegation.quality_bar_evidence import (
    extract_quality_bar_evidence,
)
from omnimarket.models.delegation.wire.model_bifrost_delegation_config import (
    EnumDelegationBackendKind,
)
from omnimarket.models.delegation.wire.model_delegate_skill_response import (
    ModelDelegateSkillAttemptRecord,
    declares_failed_acceptance,
)
from omnimarket.models.delegation.wire.model_delegate_skill_terminal_projection import (
    ModelDelegateSkillTerminalProjection,
    ModelDelegationEventProjectionRow,
    ModelTaskDelegatedSavingsSource,
)
from omnimarket.models.delegation.wire.model_quality_gate import (
    NO_NAMED_TESTS_UNTESTED_REASON,
    ModelQualityGateResult,
    ModelQualityRuleEvaluation,
)
from omnimarket.models.delegation.wire.model_tests_outcome import ran_untested
from omnimarket.models.model_harness_backend_call import (
    HARNESS_NO_MODEL_EXIT_CAUSES,
)
from omnimarket.models.model_tenant_routing_overlay_backend import (
    TENANT_OVERLAY_TIER_NAME,
)
from omnimarket.models.priced_spend import OTHER_MODEL_ANSWERED, priced_spend
from omnimarket.nodes.node_model_setup_effect.container.container_provider_price_lists import (
    PROVIDER_PRICE_LISTS,
)
from omnimarket.nodes.node_projection_delegation.handlers.byok_actual_cost import (
    byok_priced_actual_cost,
)
from omnimarket.nodes.node_projection_delegation.handlers.cloud_run_prompt_store import (
    capture_request_prompt,
    discard_held_prompt,
    held_prompt_for_terminal,
    request_tenant,
)
from omnimarket.nodes.node_projection_delegation.handlers.delegation_coercion import (
    _as_decimal_local as _as_decimal,
)
from omnimarket.nodes.node_projection_delegation.handlers.delegation_coercion import (
    _as_int_local as _as_int,
)
from omnimarket.nodes.node_projection_delegation.handlers.delegation_coercion import (
    _gate_count,
    _redact_stored_text,
)
from omnimarket.nodes.node_projection_delegation.handlers.handler_budget_state import (
    ModelDelegationBudgetStateEvent,
    materialize_budget_state,
)
from omnimarket.nodes.node_projection_delegation.handlers.handler_delegation_caller_lane_fold import (
    HandlerDelegationCallerLaneFold,
)
from omnimarket.nodes.node_projection_delegation.handlers.handler_delegation_cohort_key_fold import (
    HandlerDelegationCohortKeyFold,
)
from omnimarket.nodes.node_projection_delegation.handlers.handler_delegation_data_source_fold import (
    HandlerDelegationDataSourceFold,
    ModelDataSourceFoldRequest,
)
from omnimarket.nodes.node_projection_delegation.handlers.handler_delegation_lineage_fold import (
    HandlerDelegationLineageFold,
)
from omnimarket.nodes.node_projection_delegation.handlers.handler_delegation_run_attribution_fold import (
    HandlerDelegationRunAttributionFold,
    ModelDelegationRunAttributionFoldRequest,
)
from omnimarket.nodes.node_projection_delegation.handlers.handler_delegation_ticket_fold import (
    HandlerDelegationTicketFold,
)
from omnimarket.nodes.node_projection_delegation.handlers.handler_run_savings import (
    RUN_SAVINGS_DERIVED_COLUMNS,
    RUN_SAVINGS_INPUT_COLUMNS,
    modelled_run_savings_columns,
)
from omnimarket.nodes.node_projection_delegation.models.model_attempt_reduction import (
    reduce_delegation_attempts,
)
from omnimarket.nodes.node_projection_delegation.models.model_run_savings_columns import (
    LOCAL_RUN_SAVINGS_INPUT_COLUMNS,
)
from omnimarket.nodes.node_projection_delegation.models.model_terminal_precedence import (
    NOT_REACHED,
    NOT_ROUTED,
    apply_terminal_precedence,
    derived_attempt_id,
    fold_terminal_ownership,
    is_derived_attempt_history,
    is_failure_terminal,
    keep_undetermined_verdict,
    names_no_model,
    rung_verdict_fill,
    supersedes_handler_failure,
)
from omnimarket.nodes.node_projection_savings import HandlerRunSavingsCost
from omnimarket.pricing import (
    build_premium_counterfactual,
    recompute_actual_cost_and_savings,
)
from omnimarket.projection.discovery import load_projection_exposures_from_contract
from omnimarket.projection.envelope import (
    DATA_SOURCE_REAL,
    DATA_SOURCES,
    envelope_data_source,
    envelope_event_timestamp,
    envelope_tenant_identity,
    strip_runner_injected_keys,
)
from omnimarket.projection.models import ProjectionTableConfig
from omnimarket.projection.protocol_database import (
    DatabaseAdapter,
    ProtocolProjectionAttestedWrite,
)
from omnimarket.projection.relation_domains import tenant_write_stamp
from omnimarket.projection.snapshot_publisher import (
    KafkaSnapshotDeltaPublisher,
    ProtocolSnapshotDeltaPublisher,
    encode_snapshot_delta,
    resolve_snapshot_bootstrap_servers,
)
from omnimarket.projection.sqlite_database import SqliteDatabaseAdapter
from omnimarket.projection.tenant_isolation import (
    HOUSE_TENANT_UUID,
    TenantRequiredError,
    require_tenant_id,
    terminal_write_tenant,
)
from omnimarket.projection.tenant_registry_resolution import (
    resolve_registry_tenant_uuid_or_none,
    sync_registry_tenant_uuid,
)

TABLE = "delegation_events"
CONFLICT_KEY = "correlation_id"
# The delegated_to a delegate-skill terminal states when it names no model or
# provider (ModelDelegationEventProjectionRow.from_terminal_event).
_DELEGATE_SKILL_PLACEHOLDER = "delegate-skill"
# OMN-19448: what a failed run that was never routed reads for model, backend
# and host, and the model values that name no model.
_UNNAMED_MODELS = frozenset({"unknown", "none"})
GENERATION_TABLE = "generation_events"
JUDGE_VERDICT_TABLE = "delegation_judge_verdict_events"
JUDGE_VERDICT_CONFLICT_KEY = "event_hash"

# OMN-14894 (tranche 2): interim single-tenant fallback on this projection
# surface. OMN-19438: stated as the house tenant's canonical UUID, never the
# slug -- ``delegation_events.tenant_id`` is uuid, and every reader binds the
# UUID, so a snapshot header naming the slug named a tenant no reader queries.
DEFAULT_TENANT = str(HOUSE_TENANT_UUID)

# OMN-12775 (close-the-loop A3): canonical owner of the generation_events
# projection — the node that writes the row. Persisted so the dashboard renders
# the real owner instead of its reader-side fallback string.
GENERATION_PROJECTION_OWNER = "node_projection_delegation"

#: The compaction key of a SINGLETON AGGREGATE exposure: which aggregate, and
#: whose. The grain is a constant this process supplies (the exposure's own
#: topic), because the view's grain is "the whole projection for one tenant"
#: and every column it actually has changes on every write; the tenant is read
#: off the written row so the key, the numbers and the header cannot disagree.
AGGREGATE_GRAIN_COLUMN = "snapshot_grain"
AGGREGATE_KEY = (AGGREGATE_GRAIN_COLUMN, "tenant_id")

#: The closed set of relations the aggregate republish may READ. Every one is
#: declared `access: read` in this node's db_io and produced by migration 0039.
#:
#: It exists so the read below is provably bounded rather than bounded by
#: convention: the table name reaches `db.query` from the contract at runtime,
#: which a static resolver cannot follow, so without this the same call site
#: reads as a potential read of every relation the node declares -- including
#: three that are write-only. Checked at construction, so a contract edit that
#: pointed an aggregate exposure at another relation fails at boot rather than
#: at the first message.
AGGREGATE_READ_RELATIONS: frozenset[str] = frozenset(
    {
        "projection_delegation_summary",
        "projection_delegation_model_routing",
        "projection_delegation_quality_gate",
        "projection_delegation_token_usage",
        # OMN-21970: the per-day view, read and republished the same way.
        "projection_delegation_daily",
        # OMN-26623: the weekly delegation-quality view, read and republished the same way.
        "projection_delegation_quality_weekly",
    }
)

#: This node's shipped contract, beside the package rather than resolved from
#: an env var: the exposure a handler republishes is a property of the node,
#: not of the deployment.
_CONTRACT_PATH = Path(__file__).resolve().parent.parent / "contract.yaml"


logger = logging.getLogger(__name__)


def _write_ordering_token(written_at: object) -> int:
    """Microseconds since the epoch, from the database's own write stamp.

    The snapshot cache compares ``source_offset`` to decide staleness, and
    this exposure's key is mutable, so the token has to increase on every
    write to the same ``correlation_id``. ``written_at`` is ``NOW()``
    evaluated by the database, which makes it an ordering authority rather
    than a process-local counter.

    A value that cannot be read as a timestamp is a REFUSAL, not a zero.
    Returning zero would publish a delta that the cache silently drops for
    every row that already has one, and the page would go stale while every
    write reported success -- the failure this token exists to prevent,
    reintroduced by its own fallback.
    """
    if isinstance(written_at, datetime):
        stamp = written_at
    elif isinstance(written_at, str):
        try:
            stamp = datetime.fromisoformat(written_at)
        except ValueError as exc:
            raise RuntimeError(
                f"written_at {written_at!r} is not a timestamp, so the snapshot "
                "delta has no ordering token and the cache would drop every "
                "write after the first for this correlation_id"
            ) from exc
    else:
        raise RuntimeError(
            f"written_at is {type(written_at).__name__}, not a timestamp; the "
            "delegation row must be written through upsert_returning with the "
            "write-attestation columns so the database stamps it"
        )
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=UTC)
    return int(stamp.timestamp() * 1_000_000)


def compute_generation_proof_fields(
    *,
    contract_yaml: str,
    handler_source: str,
    routing_source: str,
    resolved_endpoint: str,
) -> dict[str, str]:
    """Build the six generation_events proof fields (OMN-12775, A3).

    The SHA256 fields are deterministic digests of the FULL stored payload, so a
    verifier can recompute them from the persisted contract_yaml/handler_source
    and prove no truncation occurred. routing_source and resolved_endpoint are
    carried verbatim from the routing authority. projection_owner is the
    canonical node that writes the row. Single source of truth shared by both the
    sync (live-runtime) and async (runner) write paths so they cannot drift.
    """
    contract_sha256 = hashlib.sha256(contract_yaml.encode()).hexdigest()
    handler_sha256 = hashlib.sha256(handler_source.encode()).hexdigest()
    output_payload_sha256 = hashlib.sha256(
        (contract_yaml + handler_source).encode()
    ).hexdigest()
    return {
        "output_payload_sha256": output_payload_sha256,
        "contract_sha256": contract_sha256,
        "handler_sha256": handler_sha256,
        "routing_source": routing_source,
        "resolved_endpoint": resolved_endpoint,
        "projection_owner": GENERATION_PROJECTION_OWNER,
    }


class ModelProjectionGenerationCompletedEvent(BaseModel):
    """Inbound event from onex.evt.omnimarket.node-generation-completed.v1.

    The live runtime dispatches this through HandlerProjectionDelegation.handle()
    (the contract `handler:` field); the *ProjectionRunner sibling is skipped by
    the DB-injection auto-wiring path (OMN-12800).
    """

    model_config = ConfigDict(frozen=True, extra="ignore")

    correlation_id: str = Field(..., description="Unique correlation ID for dedup.")
    task_description: str = Field(default="")
    provider: str = Field(default="")
    model_id: str = Field(default="")
    endpoint_class: str = Field(default="")
    attempt_count: int = Field(default=0, ge=0)
    total_latency_e2e_ms: int = Field(default=0, ge=0)
    contract_passed: bool = Field(default=False)
    # OMN-13166: behavioral verdict carried from the terminal benchmark, persisted
    # alongside contract_passed so the dashboard can show that a shape-valid
    # generation was behaviorally wrong (the gate-zero false-green). semantic_checked
    # records whether any behavioral fixture was applicable.
    semantic_checked: bool = Field(default=False)
    semantic_passed: bool = Field(default=False)
    # OMN-13289 (G0): validator-acceptance (corpus) verdict, carried from the
    # terminal benchmark and persisted alongside contract_passed/semantic_passed.
    # corpus_checked records whether the run carried a validator acceptance
    # corpus; corpus_passed is the deterministic corpus-execution verdict;
    # corpus_errors lists the per-fixture acceptance failures. The handler model
    # used extra="ignore" before OMN-13350, so these emitted fields were dropped
    # on the model side AND never written — and the columns did not exist, so the
    # INSERT raised UndefinedColumn and the whole completion event was dropped.
    corpus_checked: bool = Field(default=False)
    corpus_passed: bool = Field(default=False)
    corpus_errors: list[str] = Field(default_factory=list)
    # OMN-20834: None when the run's model is unpriced; stored as NULL, never 0.
    cost_inference_usd: float | None = Field(default=None)
    timestamp: str | None = Field(default=None, description="ISO 8601 timestamp.")
    # OMN-12780 (Wave 1C): full generated output — empty string is the
    # failed/incomplete-generation sentinel, never coerced to NULL, never truncated.
    contract_yaml: str = Field(default="")
    handler_source: str = Field(default="")
    # OMN-12775 (close-the-loop A3): routing-authority proof carried verbatim from
    # the generation terminal event. The SHA256 proof fields are derived in the
    # write path from the full payload (the projection can recompute them), but
    # the routing decision must be carried — the projection cannot reconstruct it.
    routing_source: str = Field(default="")
    resolved_endpoint: str = Field(default="")


class ModelProjectionTaskDelegatedEvent(BaseModel):
    """Inbound event from onex.evt.omniclaude.task-delegated.v1."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    correlation_id: str = Field(..., description="Unique correlation ID for dedup.")
    session_id: str | None = Field(default=None)
    # string-id-ok: tenant_id is the verified tenant identity as the wire
    # carries it. OMN-16831: on the live delegation topics that is the
    # gateway's canonical UUID in string form, not a slug -- the field stays
    # ``str`` because the e2e-probe and legacy fixtures still carry slugs, and
    # ``tenant_registry_resolution`` keys the mirror column matching whichever
    # shape arrives.
    # OMN-14058 (OPERATOR-ACCEPTED INTERIM): carried from the source event when
    # the delegation FSM resolved a real tenant (ONEX_TENANT_ID). None means the
    # row falls back to the 'omninode' column default.
    tenant_id: str | None = Field(default=None)
    task_type: str = Field(..., description="Task type (e.g. code-review, refactor).")
    delegated_to: str = Field(..., description="Agent that received the task.")
    model_name: str = Field(
        default="", description="LLM model name used for inference."
    )
    delegated_by: str | None = Field(default=None)
    quality_gate_passed: bool = Field(default=False)
    # OMN-18928 (K1): the canonical terminal's runtime disposition and content
    # verdict, copied verbatim. ``None`` is a terminal produced before K1.
    operational_outcome: str | None = Field(default=None)
    content_verdict: str | None = Field(default=None)
    # OMN-19448: the canonical terminal's own failure cause, copied unchanged.
    # ``None`` is a success, or a terminal produced before the cause existed.
    terminal_failure_cause: EnumDelegationTerminalFailureCause | None = Field(
        default=None
    )
    # Canonical terminals state an outcome even when the producer names no
    # cause. None leaves non-terminal task-delegated events unclassified.
    terminal_ok: bool | None = Field(default=None, strict=True)
    # OMN-19448: canonical terminal trace_id, model_used and route respectively.
    trace_id: str | None = Field(default=None)
    routed_model: str | None = Field(default=None)
    answering_backend: str | None = Field(default=None)
    # OMN-20162: the backend and host of the attempt that answered.
    backend_id: str | None = Field(default=None)
    # OMN-24874: the endpoint the terminal's answer came from (the canonical terminal's ``endpoint_url``). A real overlay
    # terminal carries no ``backend_id`` (the canonical result has no such field); this is what prices a zero-cost one.
    endpoint_url: str | None = Field(default=None)
    host: str | None = Field(default=None)
    # OMN-23381: the lane that asked, when the terminal names it.
    caller_lane: str | None = Field(default=None)
    # OMN-19448: the deciding terminal's stop reason and output truncation.
    finish_reason: str | None = Field(default=None)
    truncated: bool | None = Field(default=None)
    # OMN-19448: the first requested model and measured terminal timings (0058).
    requested_model: str | None = Field(default=None)
    queue_wait_ms: int | None = Field(default=None, ge=0, strict=True)
    execution_ms: int | None = Field(default=None, ge=0, strict=True)
    # OMN-18534: the terminal's total inference calls (migration 0069); 0 is a
    # delegation that failed before any turn, None is a count nobody reported.
    turn_count: int | None = Field(default=None, ge=0, strict=True)

    @property
    def turn_count_reported(self) -> bool:
        """True when the terminal carried a count key, even a malformed one."""
        return "turn_count" in self.model_fields_set

    @property
    def has_attempt_record(self) -> bool:
        """True when the terminal carries a record of an attempt it made."""
        return bool(self.escalation_history) or self.escalation_count > 0

    quality_gates_checked: list[str] | None = Field(default=None)
    quality_gates_failed: list[str] | None = Field(default=None)
    quality_gate_detail: str | None = Field(default=None)
    cost_usd: float = Field(default=0.0)
    cost_savings_usd: float = Field(default=0.0)
    delegation_latency_ms: int | None = Field(default=None, ge=0)
    repo: str | None = Field(default=None)
    is_shadow: bool = Field(default=False)
    llm_call_id: str = Field(
        default="",
        description="Upstream LLM call ID for JOIN with llm_cost_aggregates.",
    )
    timestamp: str | None = Field(default=None, description="ISO 8601 timestamp.")
    tokens_input: int = Field(default=0, ge=0)
    tokens_output: int = Field(default=0, ge=0)
    tokens_to_compliance: int = Field(
        default=0,
        ge=0,
        description=(
            "Total tokens consumed across all schema-compliance attempts (OMN-10793)."
        ),
    )
    compliance_attempts: int = Field(
        default=1,
        ge=1,
        description=(
            "Number of LLM invocations needed to produce contract-compliant output "
            "(OMN-10793). 1 = first-try success."
        ),
    )
    prompt_text: str | None = Field(
        default=None,
        description="Raw prompt sent to the delegated agent (OMN-10850).",
    )
    response_text: str | None = Field(
        default=None,
        description="Raw response received from the delegated agent (OMN-10850).",
    )
    context_pack_hash: str = Field(
        default="",
        description=(
            "Stable hash of the context pack injected into the delegated prompt. "
            "Empty string means the OFF arm or no context pack."
        ),
    )
    pricing_manifest_version: int = Field(
        default=0,
        ge=0,
        description="Version of the pricing manifest used to compute cost_savings_usd (OMN-10949).",
    )
    premium_counterfactual: ModelPremiumCounterfactual | None = Field(
        default=None,
        description=(
            "Pinned premium counterfactual {model, price, as_of, tokens, cost} "
            "carried from the durable task-delegated event (OMN-13355). Persisted "
            "as JSONB so the saving (counterfactual - actual) is auditable."
        ),
    )
    # OMN-13234: typed per-tier actual-cost measurement carried from the
    # task-delegated event, persisted to the cost_* columns added in migration
    # 0018 so the OTHER half of the saving (cost_usd actual) is auditable.
    cost_tier_type: str = Field(default="")
    cost_tier_name: str = Field(default="")
    cost_measurement_source: str = Field(default="")
    budget_headroom_consumed_usd: float = Field(default=0.0, ge=0.0)
    required_bar: float | None = Field(default=None, ge=0.0, le=1.0)
    actual_score: float | None = Field(default=None, ge=0.0, le=1.0)
    escalation_count: int = Field(default=0, ge=0)
    # OMN-13535: per-tier escalation attempt records carried from the terminal
    # event. Each entry that the orchestrator priced carries its own ``cost_usd``
    # (the metered spend that attempted tier incurred). The actual-cost recompute
    # adds these prior-attempt costs to the re-priced final-tier cost so a metered
    # tier that was attempted-but-rejected (escalated to a free tier) still
    # contributes its real cost to ``cost_usd`` — the recompute otherwise sees
    # only the final (free) tier and zeroes the row.
    escalation_history: tuple[dict[str, object], ...] = Field(default=())
    # OMN-26688: what the last call alone cost. None: the event states only the total.
    final_attempt_cost_usd: float | None = Field(default=None)
    authority_source: str | None = Field(default=None)
    score_source: str | None = Field(default=None)
    request_override_applied: bool = Field(default=False)
    override_within_bounds: bool = Field(default=True)


class ModelProjectionResult(BaseModel):
    """Result of a projection batch."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    rows_upserted: int = Field(default=0, ge=0)
    table: str = Field(default=TABLE)


ModelTaskDelegatedEvent = ModelProjectionTaskDelegatedEvent


class HandlerProjectionDelegation:
    """Project task-delegated events into delegation_events table."""

    _delegate_skill_terminal_events = frozenset(
        {
            "delegate-skill-completed",
            "delegate-skill-failed",
            DELEGATE_SKILL_COMPLETED_TOPIC_V1,
            DELEGATE_SKILL_FAILED_TOPIC_V1,
        }
    )

    def __init__(
        self,
        *,
        contract_path: Path | None = None,
        publisher: ProtocolSnapshotDeltaPublisher | None = None,
    ) -> None:
        """Load this node's per-row exposure and bind the republish transport.

        Args:
            contract_path: Override for the node's ``contract.yaml``.
            publisher: Transport for encoded snapshot deltas. Injected by
                tests and by any caller that wants to own the lifecycle;
                otherwise a per-call producer is built lazily on first
                publish, so constructing this handler touches no broker and
                reads no settings.
        """
        path = contract_path or _CONTRACT_PATH
        with open(path) as handle:
            contract: dict[str, object] = yaml.safe_load(handle)
        exposures = load_projection_exposures_from_contract(
            contract, str(contract.get("name", "projection_delegation")), path
        )
        # Matched on the TABLE plus the key rather than the topic name, the
        # same way the runner matches it: topic names are the half that gets
        # renamed, and what makes this exposure servable from the write site
        # is that its compaction key IS the table's upsert conflict key.
        rows = [
            exposure
            for exposure in exposures
            if exposure.bus_backed
            and exposure.table == TABLE
            and tuple(exposure.key_columns) == (CONFLICT_KEY,)
        ]
        # Every per-row exposure is republished from the one returned row, so
        # none is left a confident empty page.
        self._row_exposures: tuple[ProjectionTableConfig, ...] = tuple(rows)
        # OMN-18159 Phase 1b(ii). The four singleton aggregates, each a SQL
        # view this node's own migration 0039 grouped on tenant_id. Matched on
        # the aggregate key rather than on the topic name, for the reason the
        # per-row match above gives: topic names are the half that gets
        # renamed, and what makes these servable from here is the key shape.
        #
        # Every OTHER bus_backed shape is a construction failure rather than a
        # silent skip. A flag flipped without a publish site turns an honest
        # `not_yet_bus_backed` refusal into a confident empty page, so a third
        # shape has to arrive with its publisher rather than as a contract
        # edit -- the same rule the runner enforces in its own constructor.
        aggregates = [
            exposure
            for exposure in exposures
            if exposure.bus_backed and tuple(exposure.key_columns) == AGGREGATE_KEY
        ]
        unservable = [
            exposure.topic
            for exposure in exposures
            if exposure.bus_backed
            and exposure not in aggregates
            and exposure not in rows
        ]
        if unservable:
            raise RuntimeError(
                f"contract declares bus_backed exposures {unservable!r} that "
                "this handler has no publish site for; it serves exactly two "
                f"shapes -- the per-row {TABLE} exposure keyed on "
                f"{CONFLICT_KEY!r}, and singleton aggregates keyed on "
                f"{list(AGGREGATE_KEY)!r}. Add the publish call in the same "
                "change as the flag, or the exposure serves a confident empty "
                "page"
            )
        off_roster = sorted({e.table for e in aggregates} - AGGREGATE_READ_RELATIONS)
        if off_roster:
            raise RuntimeError(
                f"aggregate exposures name relations {off_roster!r} that are "
                "not in AGGREGATE_READ_RELATIONS. The republish reads whatever "
                "table the exposure names, so that set is what keeps the read "
                "bounded to relations this node declares `access: read` -- "
                "three of its declared relations are write-only, and a read of "
                "one of those is refused fail-closed at runtime with every "
                "event quarantined while the caller still sees a 202"
            )
        self._aggregate_exposures: tuple[ProjectionTableConfig, ...] = tuple(aggregates)
        self._publisher: ProtocolSnapshotDeltaPublisher | None = publisher

    def _resolve_publisher(self) -> ProtocolSnapshotDeltaPublisher:
        """Return the bound publisher, building the default one lazily.

        Not built in ``__init__``: the runtime constructs every projection
        handler at wiring time, including in processes and tests that never
        publish, and resolving broker settings there would make handler
        construction depend on transport configuration it may not need.
        """
        if self._publisher is None:
            self._publisher = KafkaSnapshotDeltaPublisher(
                bootstrap_servers=resolve_snapshot_bootstrap_servers()
            )
        return self._publisher

    def _write_delegation_row(
        self,
        db: DatabaseAdapter,
        row: dict[str, object],
        *,
        insert_only_columns: frozenset[str] = frozenset(),
        price: Mapping[str, object] | None = None,
    ) -> int:
        """The ONE durable write to ``delegation_events``, attested and republished.

        OMN-18159. All three paths that upsert this table go through here, so
        the attestation and the republish cannot be present on one and absent
        on another. A row durable from one path and invisible to a reader from
        another is worse than either state alone, and worse than the honest
        "no sync publisher at all" this replaces, because the exposure would
        look like it works.

        A store that cannot perform an attested write is REFUSED, not fallen
        back from. Writing through the plain ``upsert`` would still persist the
        row while leaving ``writer_identity`` NULL on every update arm -- a
        column DEFAULT is consulted only on INSERT -- and a NULL there reads to
        the green bar's leg 4 exactly like "nobody wrote this", which is
        indistinguishable from "an unscoped principal wrote this". The runtime
        kernel's own adapter is in that state today (OMN-18159 AC5), so this is
        a live condition rather than a hypothetical one.

        OMN-26688 AC3: the local file also keeps where the run's cost came from
        (``price``). No other store has the columns, so none is asked for them.
        """
        if not isinstance(db, ProtocolProjectionAttestedWrite):
            raise TypeError(
                f"{type(db).__name__} cannot perform an attested write: "
                f"{TABLE} carries writer_identity/written_at columns that only "
                "upsert_returning can stamp as SQL expressions on both arms. "
                "Writing through the plain upsert would persist the row with a "
                "NULL attestation, which is indistinguishable from an unscoped "
                "writer. Implement ProtocolProjectionAttestedWrite on this "
                "adapter (OMN-18159 AC5)."
            )
        local_file = isinstance(db, SqliteDatabaseAdapter)
        if local_file:
            row = {**row, **_price_source_columns(db, row, price)}
        written = db.upsert_returning(
            TABLE,
            CONFLICT_KEY,
            _stored_row(row),
            insert_only_columns=insert_only_columns,
            sql_expression_columns=WRITE_ATTESTATION_COLUMNS,
            returning=tuple(
                dict.fromkeys(c for e in self._row_exposures for c in e.columns)
            ),
            derive=modelled_run_savings_columns,
            input_columns=(
                LOCAL_RUN_SAVINGS_INPUT_COLUMNS
                if local_file
                else RUN_SAVINGS_INPUT_COLUMNS
            ),
            derived_columns=RUN_SAVINGS_DERIVED_COLUMNS,
        )
        self._publish_row_snapshot(written)
        self._publish_aggregate_snapshots(db, written)
        return 1

    def _publish_aggregate_snapshots(
        self, db: DatabaseAdapter, written: list[dict[str, object]]
    ) -> None:
        """Republish every singleton aggregate after a successful write.

        OMN-18159 Phase 1b(ii). These exposures are SQL views over the table
        just written, so there is no upserted row to hand the encoder -- the
        current materialized state IS the row, and it is re-read here. The
        projection API holds no database handle, so this republish is the only
        way an aggregate becomes visible to a reader.

        THE TENANT COMES FROM THE ROW THE DATABASE RETURNED, not from anything
        this process resolved on the way in. Migration 0039 grouped each view
        on ``tenant_id`` precisely so the read can be filtered rather than
        depending on the reader arriving with the right session scope, and
        filtering on the written row's own tenant keeps the aggregate, the
        compaction key and the message header describing one tenant. Before
        that migration a tenant-less read under row-level security saw nothing
        and published zeros, which on a page reads as a quiet period.

        A view that returns no row publishes nothing: an aggregate that cannot
        be measured must stay absent rather than be rendered as a zero, which
        is the same distinction in the other direction.
        """
        if not self._aggregate_exposures or not written:
            return
        tenant = written[0].get("tenant_id")
        if tenant is None:
            return
        tenant_id = str(tenant)
        for exposure in self._aggregate_exposures:
            # projection-access-ok: the table comes from the contract at
            # runtime so the static resolver cannot follow it, but the
            # constructor refuses any aggregate exposure whose table is not in
            # AGGREGATE_READ_RELATIONS -- four views, every one declared
            # `access: read` in this node's db_io. The bound is enforced, not
            # asserted.
            rows = (
                db.query(  # projection-access-ok: bounded by AGGREGATE_READ_RELATIONS
                    exposure.table, {"tenant_id": tenant_id}, limit=1
                )
            )
            if not rows:
                continue
            row = dict(rows[0])
            row[AGGREGATE_GRAIN_COLUMN] = exposure.topic
            message = encode_snapshot_delta(
                exposure,
                op="upsert",
                row=row,
                source_event_id=str(written[0].get(CONFLICT_KEY) or ""),
                source_topic=exposure.topic,
                source_partition=0,
                source_offset=_write_ordering_token(written[0].get("written_at")),
                observed_at=datetime.now(tz=UTC).isoformat(),
                tenant_id=tenant_id,
            )
            if message is not None:
                self._resolve_publisher().publish(message)

    def _publish_row_snapshot(self, written: list[dict[str, object]]) -> bool:
        """Republish the row the database stored onto the per-row exposure.

        The projection API holds no database handle, so this republish is the
        only way a delegation row becomes readable there. It publishes the
        ``RETURNING`` row rather than the dict this process built, and that is
        load-bearing: the two columns the readback exists to prove are stamped
        by the database, so this process cannot know them until the statement
        returns, and publishing its own dict would serve an attestation
        nothing attested to.

        A statement that returned no row publishes nothing -- there is no
        stored row to describe, and inventing one would be the confident-empty
        failure inverted.

        THE ORDERING TOKEN IS ``written_at``, AND THAT IS THE WHOLE REASON THE
        ATTESTATION COLUMN IS LOAD-BEARING TWICE. ``SnapshotCache`` drops a
        delta whose ``source_offset`` is ``<=`` the cached one for the same
        topic and partition. This exposure's key is ``correlation_id``, which
        is MUTABLE -- a terminal writes the row and a quality-gate verdict
        rewrites it -- so a fixed offset would serve the first write per
        correlation and silently drop every later one, freezing the page at a
        row that is real but stale. A sync handler never sees the source
        message's Kafka coordinates (the dispatch seam injects only the
        database, the event type, the topic and the envelope id), so the
        offset has to come from somewhere else, and ``written_at`` is the one
        monotonic value available that the DATABASE produced rather than this
        process -- which is the property that makes it an ordering authority
        rather than the process-local counter an earlier revision of the
        snapshot seam removed.
        """
        if not self._row_exposures or not written:
            return False
        stored = dict(written[0])
        published = False
        for exposure in self._row_exposures:
            # Each topic carries only its own declared columns, so the lean
            # decisions list does not pick up the heavy detail columns.
            row = {c: stored[c] for c in exposure.columns if c in stored}
            tenant = (
                row.get(str(exposure.tenant_column)) if exposure.tenant_column else None
            )
            message = encode_snapshot_delta(
                exposure,
                op="upsert",
                row=row,
                source_event_id=str(row.get(CONFLICT_KEY) or ""),
                # The exposure's own topic, because the source event's topic is
                # not reachable from every one of the three write paths and an
                # inconsistent value across them would partition the ordering
                # comparison by which path happened to write the row.
                source_topic=exposure.topic,
                source_partition=0,
                source_offset=_write_ordering_token(stored.get("written_at")),
                observed_at=datetime.now(tz=UTC).isoformat(),
                tenant_id=str(tenant) if tenant is not None else DEFAULT_TENANT,
            )
            if message is not None:
                published = self._resolve_publisher().publish(message) or published
        return published

    def handle(self, input_data: dict[str, object]) -> dict[str, object]:
        """RuntimeLocal handler protocol shim.

        Delegates to project() with a ModelTaskDelegatedEvent and
        a DatabaseAdapter from input_data['_db'].

        OMN-27557: a boundary failure terminal (a failure_code and no
        task_type) is counted and acknowledged here, before the database
        adapter is read, a model is built or the dispatch can raise into the
        dead letter route. Every delivery is timed, acknowledged ones too.
        """
        with log_delivery_duration(
            "node_projection_delegation_dispatch",
            str(input_data.get("_event_type", "")),
        ):
            if acknowledge_boundary_failure_terminal(
                input_data, node="node_projection_delegation_dispatch"
            ):
                return ModelProjectionResult().model_dump(mode="json")
            return self._handle_delivery(input_data)

    def _handle_delivery(self, input_data: dict[str, object]) -> dict[str, object]:
        payload = dict(input_data)
        db_raw = payload.pop("_db", None)
        if not isinstance(db_raw, DatabaseAdapter):
            raise TypeError("handle() requires a DatabaseAdapter in input_data['_db']")
        event_type = str(payload.pop("_event_type", ""))
        if "delegation-request" in event_type:
            # OMN-27474 AC5: same hold as the async runner; never a row.
            capture_request_prompt(
                payload, request_tenant(payload, envelope_tenant_identity(input_data))
            )
            return ModelProjectionResult().model_dump(mode="json")
        if "delegation-judge-verdict" in event_type:
            # OMN-14855: the multi-topic dispatch fan-out injects an envelope-only
            # "_topic" key into input_data (same pattern as handler_instruction_eval,
            # handler_projection_session_replay, handler_delegation_routing_feedback
            # in this repo). ModelDelegationJudgeVerdictEvent sets extra="forbid", so
            # leaving "_topic" in the payload always trips extra_forbidden and sends
            # every judge-verdict event to the malformed DLQ.
            payload.pop("_topic", None)
            verdict = ModelDelegationJudgeVerdictEvent(**payload)
            result = self.project_judge_verdict(verdict, db_raw)
            return result.model_dump(mode="json")
        if "quality-gate-result" in event_type:
            # OMN-15850: the deterministic-scoring path (no LLM judge) publishes
            # ONLY this topic -- delegation-judge-verdict.v1 above is never
            # emitted for it (handler_quality_gate_intent.py:198-200). Same
            # OMN-14855 "_topic" envelope-metadata-key stripping as the
            # judge-verdict branch: ModelQualityGateResult sets extra="forbid".
            payload.pop("_topic", None)
            # OMN-17422: read the producer-recorded envelope tenant BEFORE the
            # envelope keys are stripped for the extra="forbid" model. It is the
            # only tenant attribution a quality-gate-result carries.
            tenant_identity = envelope_tenant_identity(input_data)
            # OMN-15583: same seam, same reason, for the event TIME.
            # ``delegation_events.timestamp`` is NOT NULL and
            # ``ModelQualityGateResult`` carries no time field, so the
            # producer's ``ModelEventEnvelope.envelope_timestamp`` is the only
            # authoritative value -- read it here, before the envelope keys are
            # stripped for the ``extra="forbid"`` model.
            event_timestamp = envelope_event_timestamp(input_data)
            gate_result = ModelQualityGateResult(**strip_runner_injected_keys(payload))
            result = self.project_quality_gate_result(
                gate_result,
                db_raw,
                tenant_identity=tenant_identity,
                event_timestamp=event_timestamp,
            )
            return result.model_dump(mode="json")
        if (
            "node-generation-completed" in event_type
            or "node-generation-failed" in event_type
        ):
            # OMN-13468: both terminals (completed + failed) share the same payload
            # shape (ModelGenerationBenchmark) and write to generation_events. Only
            # contract_passed differs in value. Route failed terminal here so failed
            # runs are observable at GET /projection/node-generation-failed.v1.
            generation = ModelProjectionGenerationCompletedEvent(**payload)
            result = self.project_generation_completed(generation, db_raw)
            return result.model_dump(mode="json")
        if (
            event_type in self._delegate_skill_terminal_events
            or _is_delegate_skill_terminal_payload(payload)
        ):
            terminal = ModelDelegateSkillTerminalProjection.from_payload(payload)
            result = self.project_delegate_skill_terminal(
                terminal, db_raw, data_source=envelope_data_source(input_data)
            )
            return result.model_dump(mode="json")
        canonical_counterfactual = None
        held_prompt: str | None = None
        if "delegation-completed" in event_type or "delegation-failed" in event_type:
            canonical_counterfactual = (
                ModelTaskDelegatedSavingsSource.counterfactual_from_canonical_payload(
                    payload, counterfactual_builder=build_premium_counterfactual
                )
            )
            payload = _canonical_result_to_task_delegated_payload(payload)
            # OMN-27474 AC5: fill a blank prompt from the same tenant's request.
            held_prompt = held_prompt_for_terminal(payload, payload.get("tenant_id"))
            if held_prompt is not None:
                payload["prompt_text"] = held_prompt
        else:
            _reserve_untested_detail(payload)

        event = ModelTaskDelegatedEvent.model_validate(payload)
        result = self.project(
            event, db_raw, canonical_counterfactual=canonical_counterfactual
        )
        if held_prompt is not None:
            discard_held_prompt(payload, payload.get("tenant_id"))
        return result.model_dump(mode="json")

    def project(
        self,
        event: ModelTaskDelegatedEvent,
        db: DatabaseAdapter,
        *,
        canonical_counterfactual: ModelPremiumCounterfactual | None = None,
    ) -> ModelProjectionResult:
        """UPSERT a single delegation event."""
        now = datetime.now(tz=UTC).isoformat()
        measurement = _measure_actual_cost(event)
        row: dict[str, object] = {
            "correlation_id": event.correlation_id,
            "session_id": event.session_id,
            "timestamp": event.timestamp or now,
            "task_type": event.task_type,
            "delegated_to": event.delegated_to,
            "model_name": event.model_name,
            "delegated_by": event.delegated_by,
            "quality_gate_passed": event.quality_gate_passed,
            "operational_outcome": event.operational_outcome,
            "content_verdict": event.content_verdict,
            "quality_gates_checked": _gate_count(event.quality_gates_checked),
            "quality_gates_failed": _gate_count(event.quality_gates_failed),
            "quality_gates_checked_jsonb": event.quality_gates_checked,
            "quality_gates_failed_jsonb": event.quality_gates_failed,
            "quality_gate_detail": event.quality_gate_detail,
            # OMN-13355: cost_usd is the MEASURED actual cost — the serving tier's
            # typed cost model (OMN-13234) priced against the measured tokens — not
            # the hardcoded 0.0 the workflow handler emits on the durable event.
            # cost_savings_usd is therefore counterfactual - real_actual, not
            # counterfactual - 0. See _measure_actual_cost for the fall-through to
            # the event values when no authoritative measurement is possible.
            "cost_usd": measurement.cost_usd,
            "cost_savings_usd": measurement.cost_savings_usd,
            "delegation_latency_ms": event.delegation_latency_ms,
            "repo": event.repo,
            "is_shadow": event.is_shadow,
            "llm_call_id": event.llm_call_id or None,
            "tokens_input": event.tokens_input,
            "tokens_output": event.tokens_output,
            "tokens_to_compliance": event.tokens_to_compliance,
            "compliance_attempts": event.compliance_attempts,
            "prompt_text": event.prompt_text,
            "response_text": event.response_text,
            "context_pack_hash": event.context_pack_hash,
            "pricing_manifest_version": event.pricing_manifest_version,
            # OMN-13355: persist the pinned premium counterfactual as JSONB so the
            # saving (counterfactual - actual) is auditable from the projection row.
            "premium_counterfactual": (
                event.premium_counterfactual.model_dump(mode="json")
                if event.premium_counterfactual is not None
                else None
            ),
            # OMN-13234/13355: persist the typed per-tier actual-cost measurement
            # provenance (columns from 0018). cost_measurement_source proves HOW
            # cost_usd was derived; the recompute validator asserts it is non-empty
            # whenever a non-zero saving is claimed.
            "cost_tier_type": measurement.cost_tier_type,
            "cost_tier_name": measurement.cost_tier_name,
            "cost_measurement_source": measurement.cost_measurement_source,
            "budget_headroom_consumed_usd": measurement.headroom_consumed_usd,
            "required_bar": event.required_bar,
            "actual_score": event.actual_score,
            "escalation_count": event.escalation_count,
            "authority_source": event.authority_source,
            "score_source": event.score_source,
            "request_override_applied": event.request_override_applied,
            "override_within_bounds": event.override_within_bounds,
        }
        _stamp_declared_failure_cause(row, event.terminal_failure_cause)
        if event.terminal_ok is not None:
            row["terminal_ok"] = event.terminal_ok
        _stamp_terminal_trace_and_routing(row, event)
        _stamp_terminal_stop_reason(row, event.finish_reason, event.truncated)
        # Resolve only the event's declared tenant against the registry.
        # Missing attribution is refused by terminal_write_tenant regardless
        # of enforcement or the writer's configured tenant (OMN-20651).
        require_tenant_id(event.tenant_id, table=TABLE)
        resolved_tenant_uuid = resolve_registry_tenant_uuid_or_none(
            event.tenant_id,
            registry_uuid=sync_registry_tenant_uuid(db, event.tenant_id or ""),
        )
        row["tenant_id"], tenant_insert_only = terminal_write_tenant(
            resolved_tenant_uuid, table=TABLE
        )
        evidence = extract_quality_bar_evidence(row)
        evidence.update(
            extract_quality_bar_evidence(
                {},
                checked_labels=event.quality_gates_checked or (),
            )
        )
        row.update(evidence)
        stored = _preserve_existing_evidence(db, row)
        _stamp_not_routed(row, event, stored_ran_inference=stored)
        # OMN-20303: the canonical completion can outlive the outer handler
        # during shutdown. Keep the same token-derived baseline the savings
        # writer uses, only after retaining any originally pinned baseline.
        if row.get("premium_counterfactual") is None and canonical_counterfactual:
            row["premium_counterfactual"] = canonical_counterfactual.model_dump(
                mode="json"
            )
        # OMN-23413: delegation_events.created_at is NOT NULL, and the local
        # SQLite evidence store has no DB default for it (the OMN-13171 gap this
        # path still had, which failed every Claude gateway receipt). Mirror the
        # event's own time, on insert only, so an update never moves it.
        row.setdefault("created_at", event.timestamp or now)
        ok = bool(
            self._write_delegation_row(
                db, row, insert_only_columns=tenant_insert_only | {"created_at"}
            )
        )
        # OMN-13235: event-source the per-tenant ceiling budget state. No-op for
        # free_local / metered tiers (no monthly cap); for budgeted tiers it draws
        # down the tenant's monthly headroom by the measured drawdown.
        materialize_budget_state(
            ModelDelegationBudgetStateEvent(
                correlation_id=event.correlation_id,
                cost_tier_name=measurement.cost_tier_name,
                cost_measurement_source=measurement.cost_measurement_source,
                budget_headroom_consumed_usd=_as_decimal(
                    measurement.headroom_consumed_usd
                ),
                cost_usd=_as_decimal(measurement.cost_usd),
                # OMN-14058 bug fix (bundled with the interim tenant stamp):
                # this previously passed event.session_id — a session is not a
                # tenant. Use the real tenant_id (ONEX_TENANT_ID-sourced) and
                # let ModelDelegationBudgetStateEvent.resolved_tenant() fall
                # back to DEFAULT_TENANT when none was resolved.
                tenant_id=event.tenant_id,
                timestamp=event.timestamp,
            ),
            db,
        )
        return ModelProjectionResult(rows_upserted=1 if ok else 0)

    def project_delegate_skill_terminal(
        self,
        event: ModelDelegateSkillTerminalProjection,
        db: DatabaseAdapter,
        *,
        data_source: str = DATA_SOURCE_REAL,
        price: Mapping[str, object] | None = None,
    ) -> ModelProjectionResult:
        """UPSERT a typed delegate-skill terminal event into delegation_events.

        OMN-13121: a well-formed terminal event is always upserted, even when
        tokens_input, tokens_output and cost_usd are all zero. Zero-token/zero-cost
        is the steady state for free local-LLM delegations and golden-chain proofs,
        not a malformed event — the prior OMN-11923 guard silently dropped these,
        stranding the organic delegation tail at zero rows. Genuinely malformed or
        empty payloads cannot reach this method: ModelDelegateSkillTerminalProjection
        requires status, correlation_id and task_type, so an empty payload
        raises a validation error in from_payload() rather than being silently
        dropped here. Dedup against synthetic re-emits is handled by the
        correlation_id UPSERT key plus _preserve_existing_evidence.

        ``price`` names where the run's cost came from (OMN-26688 AC3). The in-process
        dispatch knows it. It never comes on the wire, so a terminal from the bus has none.
        """
        # OMN-19448: typed synthetic provenance; the fixture seed wins.
        data_source = HandlerDelegationDataSourceFold().handle(
            ModelDataSourceFoldRequest(terminal=event, envelope_source=data_source)
        )
        if data_source not in DATA_SOURCES:
            raise ValueError(
                f"data_source must be one of {sorted(DATA_SOURCES)}, got {data_source!r}"
            )
        row_model = ModelDelegationEventProjectionRow.from_terminal_event(event)
        timestamp_iso = row_model.timestamp.isoformat()
        row: dict[str, object] = {
            "correlation_id": str(row_model.correlation_id),
            "data_source": data_source,
            "session_id": (
                str(row_model.session_id) if row_model.session_id is not None else None
            ),
            "timestamp": timestamp_iso,
            # OMN-13171: explicit created_at injection. The deployed
            # delegation_events schema declares created_at NOT NULL; a backing
            # store without an implicit DB default (the local SQLite evidence
            # target on a warm volume) raises a NOT NULL constraint when the
            # write omits it. Mirror the event timestamp — deterministic, not an
            # implicit datetime.now() at the DB layer (frozen-schema convention).
            "created_at": timestamp_iso,
            "task_type": row_model.task_type,
            "delegated_to": row_model.delegated_to,
            "model_name": row_model.model_name,
            "delegated_by": row_model.delegated_by,
            "quality_gate_passed": row_model.quality_gate_passed,
            "quality_gates_checked": len(row_model.quality_gates_checked),
            "quality_gates_failed": len(row_model.quality_gates_failed),
            "quality_gates_checked_jsonb": list(row_model.quality_gates_checked),
            "quality_gates_failed_jsonb": list(row_model.quality_gates_failed),
            "quality_gate_detail": row_model.quality_gate_detail,
            "cost_usd": row_model.cost_usd,
            "cost_savings_usd": row_model.cost_savings_usd,
            "delegation_latency_ms": row_model.latency_ms,
            "latency_ms": row_model.latency_ms,
            "repo": row_model.repo_name,
            "is_shadow": row_model.is_shadow,
            "prompt_text": row_model.prompt_text,
            "response_text": row_model.response_text,
            "context_pack_hash": row_model.context_pack_hash,
            "tokens_input": row_model.tokens_input,
            "tokens_output": row_model.tokens_output,
            "tokens_to_compliance": row_model.tokens_to_compliance,
            "compliance_attempts": row_model.compliance_attempts,
            "pricing_manifest_version": row_model.pricing_manifest_version,
            # OMN-13355: persist the pinned premium counterfactual as JSONB.
            "premium_counterfactual": (
                row_model.premium_counterfactual.model_dump(mode="json")
                if row_model.premium_counterfactual is not None
                else None
            ),
            "projection_version": row_model.projection_version,
            "reducer_version": row_model.reducer_version,
        }
        # OMN-19448: prefer the terminal's stop reason, then its deciding rung.
        finish_reason, truncated = (
            (event.finish_reason.value, event.truncated)
            if event.finish_reason is not None
            else _deciding_rung_stop_reason(
                [attempt.model_dump(mode="json") for attempt in event.attempts]
            )
        )
        _stamp_terminal_stop_reason(row, finish_reason, truncated)
        # OMN-15503: reduce the typed attempt ladder to an authoritative outer
        # outcome. The ladder — not the declared status — decides: a terminal
        # that says status="completed" while every inner attempt was refused
        # with HTTP 429 projects as ok=false with a typed
        # PROVIDER_QUOTA_EXHAUSTED cause. The ladder itself is persisted so
        # "refused after N escalations" is provable from the durable row.
        reduction = reduce_delegation_attempts(
            declared_status=event.status,
            declared_quality_gate_passed=event.quality_gate_passed is not False,
            error_message=event.error_message,
            attempts=event.attempts,
            # OMN-19448: the terminal's own cause wins over the ladder's guess.
            declared_failure_cause=event.terminal_failure_cause,
            # OMN-21607: a terminal that records its own failed acceptance
            # projects as failed, whatever status it carries.
            declared_failed_acceptance=declares_failed_acceptance(event),
        )
        row["terminal_ok"] = reduction.terminal_ok
        row["terminal_failure_cause"] = reduction.terminal_failure_cause_value
        # OMN-19448: keep the disposition the terminal declared, just as the
        # canonical terminal path does. Older terminals omit the pair, so do
        # not erase an earlier terminal's evidence with missing values.
        _stamp_terminal_dispositions(row, event)
        row["attempt_history"] = [
            attempt.model_dump(mode="json") for attempt in reduction.attempt_history
        ]
        _stamp_accepting_attempt(row, reduction.attempt_history)
        _stamp_terminal_timing_and_requested_model(
            row,
            event.attempts[0].model_id if event.attempts else None,
            event.queue_wait_ms,
            event.execution_duration_ms,
        )
        _stamp_skill_terminal_turn_count(row, event)
        # OMN-19448: the trace id the terminal copied from its command (OMN-19437).
        if event.trace_id is not None:
            row["trace_id"] = str(event.trace_id)
        _stamp_routing_tier(row, reduction.attempt_history)
        # OMN-18889: how many up-tier re-dispatches this terminal took. The
        # terminal model has always carried it (inherited from the response
        # model) and the local port has always sent it; it was dropped here,
        # because this row builder never named the key. Without it a row
        # carrying a two-rung ladder still reported no escalation, and the
        # column was NULL on all 23,316 rows in the local store.
        row["escalation_count"] = event.escalation_count
        # OMN-18930 (K3 of OMN-18925): the cohort key the terminal carried, as
        # the pure fold returns it -- the key and its digest, or a named
        # refusal. A terminal that carried no key names no column, so a
        # keyless re-emit for this correlation leaves a stored key untouched.
        row.update(HandlerDelegationCohortKeyFold().handle(event).row_columns())
        # OMN-18889 (score half, plan row G2): the graded score and the declared
        # bar, written as the terminal reports them. A terminal that was never
        # scored names neither column, so the row stores NULL (never zero) on
        # insert and an earlier terminal's value survives on update. Naming the
        # column as None instead would erase a genuinely graded 0.0 written by
        # ``project()`` for the same correlation, because the preserve step
        # below treats 0.0 and None alike.
        for column, value in (
            ("actual_score", event.actual_score),
            ("required_bar", event.required_bar),
        ):
            if value is not None:
                row[column] = value
        # OMN-19514: the ticket the terminal carried, as the pure fold returns
        # it. A terminal with no ticket, or a malformed one, names no column,
        # so a ticketless re-emit for this correlation leaves a stored ticket
        # untouched and a bad value never dead-letters the row.
        ticket = HandlerDelegationTicketFold().handle(event)
        if ticket.ticket_id_refusal is not None:
            logger.warning(
                "delegation terminal ticket refused (correlation_id=%s): %s",
                event.correlation_id,
                ticket.ticket_id_refusal,
            )
        row.update(ticket.row_columns())
        # OMN-19860: the lane that issued the delegation, as the pure fold
        # returns it. A terminal with no lane, or a malformed one, names no
        # column, so a laneless re-emit for this correlation leaves a stored
        # lane untouched and a bad value never dead-letters the row.
        caller_lane = HandlerDelegationCallerLaneFold().handle(event)
        if caller_lane.caller_lane_refusal is not None:
            logger.warning(
                "delegation terminal caller lane refused (correlation_id=%s): %s",
                event.correlation_id,
                caller_lane.caller_lane_refusal,
            )
        row.update(caller_lane.row_columns())
        # OMN-20606: the delegation this one falls back or escalates from, as
        # the pure fold returns it. No lineage, or a malformed one, names no
        # column, so a lineage-less re-emit leaves stored lineage untouched and
        # a bad value never dead-letters the row.
        lineage = HandlerDelegationLineageFold().handle(event)
        if lineage.lineage_refusal is not None:
            logger.warning(
                "delegation terminal lineage refused (correlation_id=%s): %s",
                event.correlation_id,
                lineage.lineage_refusal,
            )
        row.update(lineage.row_columns())
        _stamp_gate_verdict(row, reduction.terminal_ok, event)
        # Same declared-tenant boundary as the canonical terminal path.
        require_tenant_id(row_model.tenant_id, table=TABLE)
        resolved_tenant_uuid = resolve_registry_tenant_uuid_or_none(
            row_model.tenant_id,
            registry_uuid=sync_registry_tenant_uuid(db, row_model.tenant_id or ""),
        )
        row["tenant_id"], tenant_insert_only = terminal_write_tenant(
            resolved_tenant_uuid, table=TABLE
        )
        # OMN-13596: preserve an already-correct response_text when this
        # delegate-skill terminal event carries None/empty response_text.
        # Without this guard, a late-arriving timeout terminal (status="timeout",
        # response="") would clobber the real model answer written by an earlier
        # delegation-completed.v1 canonical event. _preserve_existing_evidence
        # retains the existing non-blank value when the incoming row has none.
        stored = _preserve_existing_evidence(db, row)
        _stamp_not_routed(row, event, stored_ran_inference=stored)
        _stamp_unmeasured_latency(row, event.execution_duration_ms)
        apply_modelled_terminal_savings(row, event)
        ok = bool(
            self._write_delegation_row(
                db,
                row,
                insert_only_columns=tenant_insert_only,
                price=price,
            )
        )
        return ModelProjectionResult(rows_upserted=1 if ok else 0)

    def project_generation_completed(
        self,
        event: ModelProjectionGenerationCompletedEvent,
        db: DatabaseAdapter,
    ) -> ModelProjectionResult:
        """UPSERT a node-generation-completed event into generation_events.

        Mirrors DelegationProjectionRunner._project_generation_completed; this is
        the path the live runtime actually invokes (OMN-12800). contract_yaml and
        handler_source are persisted in full — no truncation.
        """
        now = datetime.now(tz=UTC).isoformat()
        proof = compute_generation_proof_fields(
            contract_yaml=event.contract_yaml,
            handler_source=event.handler_source,
            routing_source=event.routing_source,
            resolved_endpoint=event.resolved_endpoint,
        )
        row: dict[str, object] = {
            "correlation_id": event.correlation_id,
            "task_description": event.task_description,
            "provider": event.provider,
            "model_id": event.model_id,
            "endpoint_class": event.endpoint_class,
            "attempt_count": event.attempt_count,
            "total_latency_e2e_ms": event.total_latency_e2e_ms,
            "contract_passed": event.contract_passed,
            # OMN-13166: persist the behavioral verdict next to contract_passed.
            "semantic_checked": event.semantic_checked,
            "semantic_passed": event.semantic_passed,
            # OMN-13289 (G0) / OMN-13350: persist the validator-acceptance (corpus)
            # verdict. corpus_errors is a JSONB column — the sync DB adapter
            # JSON-adapts the list, so it is passed as a list here, not a JSON
            # string (the async runner path serializes its own $N::jsonb param).
            "corpus_checked": event.corpus_checked,
            "corpus_passed": event.corpus_passed,
            "corpus_errors": list(event.corpus_errors),
            "cost_inference_usd": event.cost_inference_usd,
            "timestamp": event.timestamp or now,
            "contract_yaml": event.contract_yaml,
            "handler_source": event.handler_source,
            **proof,
            # OMN-18774: the stamp is resolved from the relation's DECLARED
            # DOMAIN, never asserted by this handler. generation_events is
            # declared `schema: omninode_internal`, so this expands to {} --
            # an internal relation receives no tenant stamping (operator
            # ruling, docs/tracking/ROLLING_WORK_LEDGER.md:654), and the
            # runtime's InternalProjectionTableOperation raises ValueError on
            # the key regardless.
            #
            # OMN-16831 item 4 added an unconditional house stamp here, on the
            # correct general principle that the PRODUCER must author an
            # attribution rather than let a column DEFAULT invent one. On a
            # TENANT relation that principle still holds and this call still
            # returns the same house stamp. On this one it was the wrong
            # relation to apply it to: the key it added is the key the kernel
            # refuses, so the sync generation projection could not write on a
            # runtime-kernel pod at all. It went unobserved because the .201
            # dev lane runs the async twin. Reading the contract instead of
            # naming the relation is what keeps the two twins from diverging
            # again.
            **tenant_write_stamp(table=GENERATION_TABLE),
        }
        ok = db.upsert(GENERATION_TABLE, CONFLICT_KEY, row)
        return ModelProjectionResult(
            rows_upserted=1 if ok else 0, table=GENERATION_TABLE
        )

    def project_judge_verdict(
        self,
        event: ModelDelegationJudgeVerdictEvent,
        db: DatabaseAdapter,
    ) -> ModelProjectionResult:
        """UPSERT a reproducible judge verdict event into its evidence table.

        OMN-14894 (tranche 2): delegation_judge_verdict_events has no tenant
        identity of its own -- ModelDelegationJudgeVerdictEvent never carried
        one. Resolve tenant_id by joining the same correlation_id against
        delegation_events (written by this same node), falling back to
        DEFAULT_TENANT when no match exists yet, so the row is always
        stamped and never silently tenant-less (the OMN-14058
        writer-erasure pattern this tranche closes). See migration 0025's
        own caveat: the join was only verified against a 4-row sample with a
        50% miss rate -- re-verify completeness once volume grows.
        """
        row = _judge_verdict_projection_row(event)
        row["tenant_id"] = _resolve_judge_verdict_tenant_id(event, db)
        ok = db.upsert(JUDGE_VERDICT_TABLE, JUDGE_VERDICT_CONFLICT_KEY, row)
        return ModelProjectionResult(
            rows_upserted=1 if ok else 0, table=JUDGE_VERDICT_TABLE
        )

    def project_quality_gate_result(
        self,
        event: ModelQualityGateResult,
        db: DatabaseAdapter,
        *,
        tenant_identity: str | None = None,
        event_timestamp: datetime | None = None,
    ) -> ModelProjectionResult:
        """Fill what a rung's quality-gate verdict may add to its run's row.

        OMN-19448 supersedes the verdict-first INSERT described below: a verdict
        is one rung's, the run's terminal owns the row, and the verdict now
        creates no row and states no run verdict, detail or score (see
        ``rung_verdict_fill``). The history that follows explains the NOT NULL
        and tenant columns the remaining write still names.

        OMN-15850. The business-proof ``quality_gate`` check
        (``evaluate_business_proof.py::_check_quality_gate``) reads
        ``delegation_events.quality_gate_passed`` via the tenant delegations
        endpoint and FAILs when no row exists for the correlation_id -- absent
        is FAIL, never skip. The deterministic-scoring path (no LLM judge)
        publishes ONLY ``quality-gate-result.v1``, never
        ``delegation-judge-verdict.v1``, so this is the only event this
        projection sees for that path.

        This is a partial UPSERT: only the verdict-owned columns are written.
        ``ModelQualityGateResult`` carries no task_type/delegated_to/model_name
        (those belong to the canonical delegation-completed/failed terminal),
        so when this event lands FIRST the INSERT falls through to the
        delegation_events column defaults (empty string / FALSE) for them
        rather than violating a NOT NULL constraint. When a terminal event has
        already written (or later writes) those columns, the
        ``ON CONFLICT (correlation_id) DO UPDATE SET <only listed columns>``
        semantics shared by every DatabaseAdapter implementation
        (postgres_sync_database.py, sqlite_database.py, the in-memory test
        double) leave them untouched in either write order.

        Two properties this method must hold on a result-first arrival
        (CodeRabbit, PR #2052):

        1. ``created_at`` -- ``delegation_events.created_at`` is NOT NULL. The
           deployed Postgres schema carries a DB-level ``DEFAULT NOW()``, but
           OMN-13171 already documents a backing store without an implicit
           default (the local SQLite evidence target) raising a NOT NULL
           violation when a write omits it -- exactly the same gap
           ``project_delegate_skill_terminal`` closed for its own result-first
           path. Stamped ONLY when no row exists yet: an UPDATE must never
           clobber the terminal event's own ``created_at``.

        1a. ``timestamp`` -- OMN-15583. The paragraph above stopped one column
           short. ``delegation_events.timestamp`` is ALSO NOT NULL, this method
           never named it either, and unlike ``created_at`` its default is
           genuinely missing on a warm lane: on onex-dev the column predates
           migration 0007 and ``ADD COLUMN IF NOT EXISTS`` no-ops on an
           existing column (the OMN-15376 drift class), so every quality
           verdict poisoned with ``null value in column "timestamp" of
           relation "delegation_events" violates not-null constraint``
           (SQLSTATE 23502) and the offset was committed. It is now supplied
           from ``event_timestamp`` -- the producer's
           ``ModelEventEnvelope.envelope_timestamp``, the same authority the
           terminal write paths take their ``timestamp`` from. Never ``now()``:
           a write clock stored in an event-time column reads, forever after,
           as the moment the delegation happened. An event that recorded no
           time raises rather than being stamped with one.
        2. Tenant isolation -- ``project()`` and
           ``project_delegate_skill_terminal()`` both call
           :func:`require_tenant_id` before their UPSERT so a
           ``ENFORCE_TENANT_ISOLATION=true`` lane refuses a write that would
           otherwise fall through to the shared tenant column default.
           ``ModelQualityGateResult`` carries no tenant field of its own, so
           OMN-17422 threads ``tenant_identity`` -- the envelope stamp the
           PRODUCER recorded -- in from the dispatch shim.

           OMN-18565 removed the second half of that sentence. When the
           producer recorded NO tenant this method used to supply the house
           stamp explicitly; it now authors no row at all. A terminal may be
           house-attributed because it owns the row; a derived partial event
           may not, because a house-stamped verdict that wins the race against
           its own terminal makes the terminal unwritable under FORCE ROW LEVEL
           SECURITY. See the refusal below for the full argument.
        """
        # OMN-17422: bind the tenant scope the event actually carries. The
        # async twin ``handler_delegation._project_quality_gate_result`` carries
        # the full rationale; the rules are identical here so the two write
        # paths cannot drift. In short: attribution comes from the envelope
        # stamp the producer recorded, resolved through the same registry path
        # the terminal write uses; a recorded-but-unresolvable tenant raises;
        # and an unattributed event stamps the house tenant EXPLICITLY rather
        # than leaving the value to the deployed column DEFAULT, so the row and
        # the ``app.tenant_id`` GUC agree by construction.
        # OMN-15583: an event with no producer-recorded time is unattributable
        # in time the way an unresolvable tenant is unattributable in scope.
        # Raising reaches the runner's POISON path, which is the right terminal
        # state; inventing a wall clock for an event-time column is not.
        if event_timestamp is None:
            raise ValueError(
                "quality-gate-result event carries no authoritative event time "
                "(OMN-15583): delegation_events.timestamp is NOT NULL and this "
                "row's time is the producer's envelope_timestamp; refusing "
                "rather than stamping the projection's own wall clock"
            )
        # OMN-18565: an unattributable verdict AUTHORS NO ROW.
        #
        # The previous revision stamped the house tenant here (OMN-17422, and
        # the OMN-16831 ruling behind it), which is the right call for a
        # TERMINAL -- the event that owns the row and is its authority on every
        # other column. It is the wrong call for this event. The verdict is a
        # DERIVED, PARTIAL event: it carries no task type, no target, no model,
        # no tokens, and nothing at all about a tenant. Giving it the house
        # tenant turned "this event says nothing about whose delegation this
        # was" into "this event asserts the delegation was the house's", and
        # because both subscriptions UPSERT the same correlation key, whichever
        # landed first CREATED the row. When the verdict won, the terminal's
        # ON CONFLICT DO UPDATE was then evaluated by the tenant_isolation
        # policy's USING half against that pre-existing house row, under FORCE
        # ROW LEVEL SECURITY, and refused -- so the row the tenant-scoped reader
        # needs never existed and the staging business proof failed on
        # quality_gate. Measured on onex-dev 2026-09-17: roughly three passes in
        # sixteen proof runs, the greens being the runs where the terminal
        # happened to win the race.
        #
        # REFUSED WITHOUT RAISING, and that is a deliberate divergence from the
        # async twin (``handler_delegation._project_quality_gate_result``, which
        # raises and reaches its runner's DLQ). This handler runs on the
        # omnibase_infra runtime KERNEL seam, whose classifier
        # (``_is_projection_content_failure``) treats a tenant-authority refusal
        # as the WRITE PATH's defect, not the event's, and therefore WITHHOLDS
        # the offset (OMN-17379). Raising here would convert the loss of one
        # redundant row into a permanently wedged partition for every subsequent
        # verdict. Zero rows is a first-class outcome on this seam: the kernel
        # logs it at ERROR by itself, and the reason is named below so the
        # refusal is never a silent drop.
        #
        # NOTHING IS LOST THAT THE ROW NEEDS. ``quality_gate_passed`` is also
        # carried by the terminal event, which is the authority on it, so a
        # refused verdict costs an early write of a fact the terminal states
        # again. An attributed verdict is still applied, in either order --
        # ``tests/test_omn18565_ordering_independent_verdict_terminal_rls.py``
        # pins that as the negative control, so "fail closed" cannot quietly
        # widen into "drop every verdict".
        resolved_tenant_uuid = resolve_registry_tenant_uuid_or_none(
            tenant_identity,
            registry_uuid=sync_registry_tenant_uuid(db, tenant_identity or ""),
        )
        if resolved_tenant_uuid is None:
            logger.error(
                "quality-gate verdict REFUSED for correlation_id=%s (OMN-18565): "
                "the producer recorded no envelope tenant, and a derived "
                "partial event must not author this row's tenant. No row "
                "written; the delegation terminal for this correlation remains "
                "the authority on both the tenant and the verdict.",
                event.correlation_id,
            )
            return ModelProjectionResult(rows_upserted=0, table=TABLE)
        write_tenant = resolved_tenant_uuid
        # OMN-19448: a rung's verdict is not the run's. The workflow publishes
        # one verdict per rung before the run's terminal, so a verdict that
        # created the row (task type, model, tokens and tier blank, verdict
        # false) showed every climbing run as a failed run with an unknown model
        # until its terminal landed, and a late first-rung refusal rewrote a
        # passed run's verdict. The terminal carries every rung on its ladder
        # and owns the row; the verdict only fills a blank ``score_source``.
        correlation_id = str(event.correlation_id)
        # Probe under the write tenant, as ``_preserve_existing_evidence`` does
        # (OMN-20651): an unscoped read under FORCE RLS sees no row, so the
        # verdict would never fill its terminal's blank ``score_source``.
        existing = db.query(
            TABLE, {CONFLICT_KEY: correlation_id, "tenant_id": write_tenant}
        )
        fill = rung_verdict_fill(
            existing[0] if existing else None,
            {"score_source": event.score_source or None},
        )
        if not fill:
            logger.info(
                "quality-gate verdict for correlation_id=%s writes no row "
                "(OMN-19448): %s",
                correlation_id,
                "the run's terminal has not been projected yet and a rung's "
                "verdict does not author the run row"
                if not existing
                else "the stored terminal owns the run's verdict",
            )
            return ModelProjectionResult(rows_upserted=0, table=TABLE)
        row: dict[str, object] = {
            "correlation_id": correlation_id,
            "tenant_id": write_tenant,
            # OMN-15583 / OMN-17228: named so the proposed INSERT row satisfies
            # NOT NULL on a lane whose DEFAULTs went missing, and held insert-only
            # so they never touch the stored terminal's values.
            "task_type": "",
            "delegated_to": "",
            "timestamp": event_timestamp,
            **fill,
        }
        ok = bool(
            self._write_delegation_row(
                db,
                row,
                insert_only_columns=frozenset(
                    {"task_type", "delegated_to", "timestamp"}
                ),
            )
        )
        return ModelProjectionResult(rows_upserted=1 if ok else 0, table=TABLE)

    def project_batch(
        self,
        events: list[ModelTaskDelegatedEvent],
        db: DatabaseAdapter,
    ) -> ModelProjectionResult:
        """UPSERT a batch of delegation events."""
        count = 0
        for event in events:
            result = self.project(event, db)
            count += result.rows_upserted
        return ModelProjectionResult(rows_upserted=count)


__all__: list[str] = [
    "DEFAULT_TENANT",
    "GENERATION_PROJECTION_OWNER",
    "JUDGE_VERDICT_TABLE",
    "HandlerProjectionDelegation",
    "ModelActualCostProjection",
    "ModelProjectionGenerationCompletedEvent",
    "ModelProjectionResult",
    "ModelProjectionTaskDelegatedEvent",
    "ModelTaskDelegatedEvent",
    "compute_generation_proof_fields",
    "validate_actual_cost_provenance",
]


def _resolve_judge_verdict_tenant_id(
    event: ModelDelegationJudgeVerdictEvent,
    db: DatabaseAdapter,
) -> str:
    """Resolve tenant_id for a judge-verdict row via a correlation_id join.

    OMN-17627: returns the producer-recorded tenant from the matching
    delegation_events row, or raises. It never falls back to DEFAULT_TENANT.
    The ratified OMN-16831/OMN-16804 rule is that tenant attribution is
    producer-recorded or verified, never invented, so a verdict nobody can
    attribute refuses the write rather than claiming the house tenant.

    This supersedes the OMN-14894 tranche-2 default, whose stated goal was
    that the row is "never silently tenant-less". Refusing serves that goal
    too: the async writer routes a refused verdict to the contract-declared
    DLQ, so it stays durably recoverable on the bus instead of being either
    invented or dropped.

    The multiple-match arm is DEFENSIVE -- delegation_events.correlation_id is
    NOT NULL UNIQUE (migration 0007, lines 11 and 138), so it cannot fire on
    any real store. It exists because ``matches[0]`` silently picking a winner
    would be the wrong answer if that constraint ever went away.
    """
    matches = db.query(TABLE, filters={"correlation_id": str(event.correlation_id)})
    if not matches:
        raise TenantRequiredError(
            f"{JUDGE_VERDICT_TABLE} write refused: no delegation_events row "
            f"joins correlation_id {event.correlation_id} (OMN-17627). Late or "
            "out-of-order arrival is not attribution -- refusing rather than "
            "stamping the house tenant."
        )
    attributions: set[str] = set()
    for match in matches:
        candidate = match.get("tenant_id")
        if isinstance(candidate, str) and candidate.strip():
            attributions.add(candidate)
    if len(attributions) != 1:
        raise TenantRequiredError(
            f"{JUDGE_VERDICT_TABLE} write refused: correlation_id "
            f"{event.correlation_id} resolved {len(attributions)} usable tenant "
            f"attributions across {len(matches)} delegation_events row(s) "
            "(OMN-17627). Missing, blank, malformed and conflicting all refuse."
        )
    return attributions.pop()


def _judge_verdict_projection_row(
    event: ModelDelegationJudgeVerdictEvent,
) -> dict[str, object]:
    return {
        "event_hash": event.event_hash,
        "correlation_id": str(event.correlation_id),
        "task_type": event.task_type,
        "score_source": event.score_source,
        "judge_model": event.judge_model,
        "judge_model_version": event.judge_model_version,
        "judge_provider": event.judge_provider,
        "rubric_id": event.rubric_id,
        "rubric_hash": event.rubric_hash,
        "prompt_hash": event.prompt_hash,
        "input_hash": event.input_hash,
        "temperature": event.temperature,
        "judge_node_version": event.judge_node_version,
        "reasoning_hash": event.reasoning_hash,
        "verdict": event.verdict.value,
        "actual_score": event.actual_score,
        "failure_kind": event.failure_kind,
        "failure_message": event.failure_message,
    }


def _is_delegate_skill_terminal_payload(payload: dict[str, object]) -> bool:
    return (
        payload.get("correlation_id") is not None
        and payload.get("status") is not None
        and isinstance(payload.get("metrics"), dict)
    )


def _winning_metered_tier_name(escalation_history: object) -> str:
    """Return the LAST escalation tier that recorded a positive metered ``cost_usd``.

    OMN-13408 (canonical projection). The canonical ``delegation-failed.v1``
    terminal (``ModelDelegationResult``) carries the real metered spend in
    ``cumulative_attempt_cost`` / ``final_attempt_cost`` and in the per-tier
    ``escalation_history`` records, but it has NO top-level ``cost_tier_name``.
    Without a serving-tier name the projection's ``_measure_actual_cost`` takes the
    "unknown serving tier" fall-through and persists the event's ``cost_usd``
    (defaulted to 0.0) — flooring a row whose escalation_history holds real metered
    spend.

    The winning tier is the last attempt that actually incurred metered cost (the
    free local tier records ``cost_usd=0.0`` and is skipped). Empty string when no
    metered attempt is found — a free-only failed terminal honestly stays 0.
    Accepts the raw ``payload.get("escalation_history")`` value (``object``) and
    fails closed (empty string) on any non-iterable / malformed shape.
    """
    if not isinstance(escalation_history, list | tuple):
        return ""
    winner = ""
    for attempt in escalation_history:
        if not isinstance(attempt, dict):
            continue
        raw_cost = attempt.get("cost_usd")
        tier_name = attempt.get("tier_name")
        if (
            isinstance(raw_cost, int | float)
            and float(raw_cost) > 0.0
            and isinstance(tier_name, str)
            and tier_name
        ):
            winner = tier_name
    return winner


# OMN-13596: canonical delegation-timeout sentinel substrings. The orchestrator
# contract emits ``"Delegation timed out before runtime completion"`` and the
# runtime dispatch port (omnibase_infra ports/port_runtime_delegation_dispatch.py)
# returns ``"timed out after <N>s waiting for delegation result"`` on the
# caller-side Kafka-wait timeout. Either string can land in the canonical
# terminal ``content`` field; it is NEVER a model answer and must not be
# projected into ``response_text`` on a row the projection treats as a metered
# PASS. Matched case-insensitively as substrings so a wrapped/prefixed variant
# (e.g. "Delegation timed out before runtime completion (...)") is still caught.
_DELEGATION_TIMEOUT_SENTINELS: tuple[str, ...] = (
    "timed out before runtime completion",
    "timed out after",
)


def _is_delegation_timeout_string(value: object) -> bool:
    """Return True when ``value`` is a canonical delegation timeout/error string.

    OMN-13596. On the canonical terminal path the ``content`` field can carry the
    caller-side delegation-wait timeout text rather than the model's output. A
    PASS row must never project that string into ``response_text`` (a customer
    reading a successful, metered delegation would otherwise see a timeout
    string). Fails closed (``False``) on any non-string shape so a genuine answer
    is never suppressed.
    """
    if not isinstance(value, str):
        return False
    lowered = value.casefold()
    return any(sentinel in lowered for sentinel in _DELEGATION_TIMEOUT_SENTINELS)


def _canonical_response_text(
    payload: dict[str, object],
    *,
    quality_passed: bool,
) -> str | None:
    """Resolve the canonical terminal's ``response_text`` projection value.

    OMN-13596. The canonical ``delegation-completed.v1`` / ``delegation-failed.v1``
    terminal carries the model output in ``content``. On the authoritative metered
    PASS row that ``content`` must be the model's actual answer. When the terminal
    instead carries a delegation timeout/error string in ``content`` (the
    caller-side Kafka-wait timeout text), projecting it onto a PASS row makes a
    success look like a failure. Suppress it to ``None`` on a PASS so the UPSERT's
    COALESCE + ``_preserve_existing_evidence`` keep an already-written genuine
    answer instead of clobbering it with the timeout string. The FAILED path is
    unchanged: a failure honestly surfaces its terminal ``content``.
    """
    content = payload.get("content")
    if quality_passed and _is_delegation_timeout_string(content):
        return None
    return content if isinstance(content, str) else None


def _canonical_result_to_task_delegated_payload(
    payload: dict[str, object],
) -> dict[str, object]:
    # OMN-19013: the one pair Core reserves for a terminal that failed to
    # construct. Its content was never graded, so no score survives into the row.
    construction_failed = (
        payload.get("operational_outcome") == "terminal_construction_failed"
        and payload.get("content_verdict") == "undetermined"
    )
    quality_passed = bool(payload.get("quality_passed"))
    failure_reason = str(payload.get("failure_reason") or "")
    escalation_history = payload.get("escalation_history") or ()
    # OMN-19448: canonical terminals carry the stop reason on their rungs.
    finish_reason, truncated = _deciding_rung_stop_reason(escalation_history)

    # The canonical terminal meters all tiers together. Older emitters carry
    # only the final attempt cost. The winning rung supplies the serving tier.
    cumulative_cost = payload.get("cumulative_attempt_cost")
    if not isinstance(cumulative_cost, int | float) or float(cumulative_cost) <= 0.0:
        cumulative_cost = payload.get("final_attempt_cost")
    cost_usd = (
        float(cumulative_cost)
        if isinstance(cumulative_cost, int | float) and float(cumulative_cost) > 0.0
        else 0.0
    )
    winning_tier = _winning_metered_tier_name(escalation_history)
    # OMN-13649: prefer the AUTHORITATIVE serving tier carried on the canonical
    # terminal (``cost_tier_name`` = ``workflow.current_tier_name`` from the
    # routing decision). This is the tier-drop fix: a COMPLETED local/free
    # delegation has no metered escalation_history winner, so the prior
    # ``_winning_metered_tier_name`` fallback resolved to '' and the projection
    # wrote an empty tier for the most common path. Fall back to the metered
    # winner only when the terminal predates this field (back-compat).
    raw_terminal_tier = payload.get("cost_tier_name")
    terminal_tier = raw_terminal_tier if isinstance(raw_terminal_tier, str) else ""
    resolved_tier = terminal_tier or winning_tier

    converted: dict[str, object] = {
        "correlation_id": payload.get("correlation_id"),
        # OMN-14058 (OPERATOR-ACCEPTED INTERIM): carry the canonical terminal's
        # tenant_id (ONEX_TENANT_ID-sourced at request-acceptance) through the
        # converter so the delegation_events row stamps a real tenant instead
        # of the 'omninode' column default.
        "tenant_id": payload.get("tenant_id"),
        "task_type": payload.get("task_type") or "unknown",
        "delegated_to": payload.get("model_used") or "unknown",
        "model_name": payload.get("model_used") or "",
        "quality_gate_passed": quality_passed,
        "operational_outcome": payload.get("operational_outcome"),
        "content_verdict": payload.get("content_verdict"),
        # OMN-19448: the terminal's own cause; the converter used to drop it.
        "terminal_failure_cause": payload.get("terminal_failure_cause"),
        # A canonical-only failure must participate in failed-row readbacks,
        # including one whose producer omitted the typed cause.
        "terminal_ok": quality_passed and payload.get("terminal_failure_cause") is None,
        # OMN-19448: copy the producer's trace and routing fields; UUID traces
        # are stored as TEXT so the asyncpg writer binds a string safely.
        "trace_id": (
            str(payload["trace_id"]) if payload.get("trace_id") is not None else None
        ),
        "routed_model": payload.get("model_used") or None,
        "answering_backend": payload.get("route") or None,
        # OMN-20162: the accepting attempt's backend and host, when the
        # terminal names them; blank stays NULL, never an empty backend.
        "backend_id": _blank_to_none(payload.get("backend_id")),
        "endpoint_url": _blank_to_none(payload.get("endpoint_url")),
        "host": _blank_to_none(payload.get("host")),
        "caller_lane": _blank_to_none(payload.get("caller_lane")),
        "finish_reason": finish_reason,
        "truncated": truncated,
        # Canonical escalation rungs name model_used, not model_id; only an
        # explicit requested_model identifies the requested model on this wire.
        "requested_model": _blank_to_none(payload.get("requested_model")),
        "queue_wait_ms": _nonnegative_int_or_none(payload.get("queue_wait_ms")),
        # OMN-24615 AC8: execution_ms is the run duration every page shows; a run that ended on a failure
        # cause and timed nothing (0 ms) has no measured duration, never a measured 0 ms.
        "execution_ms": _failed_zero_to_none(
            _nonnegative_int_or_none(payload.get("execution_duration_ms")),
            payload.get("terminal_failure_cause"),
        ),
        "quality_gates_failed": [failure_reason]
        if failure_reason and not quality_passed
        else [],
        "quality_gate_detail": failure_reason or None,
        "delegation_latency_ms": payload.get("latency_ms"),
        # OMN-13644: carry the canonical terminal's context-pack hash through the
        # converter so the row mapping reads the real value (non-empty when the
        # request carried a context pack) instead of the '' field default. The
        # orchestrator now persists this on COMPLETED and FAILED/ESCALATED terminals.
        "context_pack_hash": payload.get("context_pack_hash") or "",
        "prompt_text": payload.get("prompt_text"),
        # OMN-13596: never project a delegation timeout/error string into
        # response_text on a PASS row. _canonical_response_text suppresses the
        # caller-side timeout string (returns None) when quality_passed is True,
        # so the UPSERT COALESCE / _preserve_existing_evidence keep the real
        # model answer instead of overwriting it with "Timed out…".
        "response_text": _canonical_response_text(
            payload, quality_passed=quality_passed
        ),
        "tokens_input": payload.get("prompt_tokens") or 0,
        "tokens_output": payload.get("completion_tokens") or 0,
        "tokens_to_compliance": payload.get("tokens_to_compliance") or 0,
        "compliance_attempts": payload.get("compliance_attempts") or 1,
        # OMN-27474 r6 AC27 (G3): the canonical ModelDelegationResult names the bar required_quality_bar; reading
        # only required_bar dropped it on every cloud run. An explicit required_bar (a compat producer) still wins.
        "required_bar": (
            payload.get("required_bar")
            if payload.get("required_bar") is not None
            else payload.get("required_quality_bar")
        ),
        "actual_score": (
            None
            if construction_failed
            else payload.get("actual_score") or payload.get("quality_score")
        ),
        "escalation_count": payload.get("escalation_count") or 0,
        # Keep the authoritative serving tier alongside the metered total.
        "cost_usd": cost_usd,
        "cost_tier_name": resolved_tier,
        # OMN-13535: carry the per-tier attempt records (each with its priced
        # cost_usd) so the actual-cost recompute can add the prior metered tiers'
        # spend to the re-priced final tier on the completed path.
        "escalation_history": escalation_history,
        "final_attempt_cost_usd": payload.get("final_attempt_cost"),
        "authority_source": payload.get("authority_source")
        or payload.get("required_bar_source"),
        "score_source": payload.get("score_source"),
        "request_override_applied": payload.get("request_override_applied") or False,
        "override_within_bounds": payload.get("override_within_bounds") is not False,
    }
    # OMN-18534: name the count only when the terminal carried the key, so a
    # missing count stays distinguishable from a malformed one (both read None).
    if payload.get("attempts_count") is not None:
        converted["turn_count"] = _nonnegative_int_or_none(payload["attempts_count"])
    _stamp_untested(converted, payload.get("rule_evaluations"))
    return converted


class ModelActualCostProjection(BaseModel):
    """Resolved actual-cost figures written onto a delegation_events row.

    OMN-13355: the projection's authoritative cost provenance. cost_usd is a
    MEASUREMENT (the serving tier's typed cost model priced against the measured
    tokens), not the workflow handler's hardcoded 0.0. cost_savings_usd is
    counterfactual - real_actual. The recompute validator asserts that any row
    claiming a non-zero saving carries a non-empty cost_measurement_source.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    cost_usd: float = Field(default=0.0)
    cost_savings_usd: float = Field(default=0.0)
    headroom_consumed_usd: float = Field(default=0.0, ge=0.0)
    cost_tier_type: str = Field(default="")
    cost_tier_name: str = Field(default="")
    cost_measurement_source: str = Field(default="")


def _sum_escalation_attempt_costs(
    escalation_history: tuple[dict[str, object], ...],
) -> float:
    """Sum the per-tier ``cost_usd`` recorded across escalation attempts (OMN-13535).

    Each attempt record the orchestrator priced carries its own ``cost_usd`` (the
    metered spend that attempted tier incurred). Attempts emitted before OMN-13535
    (or non-priced records) default the field to absent/0.0, so the sum is 0.0 and
    the recompute degrades to its prior single-tier behavior — no regression for
    non-escalated rows.
    """
    total = 0.0
    for attempt in escalation_history:
        raw_cost = attempt.get("cost_usd") if isinstance(attempt, dict) else None
        if isinstance(raw_cost, int | float):
            total += float(raw_cost)
    return total


def _tenant_overlay_cost_usd(event: ModelProjectionTaskDelegatedEvent) -> float:
    """The cost of a tenant overlay run: the terminal's positive cost, else the declared model price.

    OMN-24874: a terminal that priced the run carries it in ``cost_usd`` and that is
    kept. A terminal that arrives with ``cost_usd`` 0 (an older runtime, another
    producer) is priced from the catalogue's declared per-1M price for the endpoint
    the terminal names and its model, at the served tokens: the same lookup the
    workflow terminal uses. The key is what a real terminal carries, its
    ``endpoint_url`` and ``model_used``: the canonical result has no ``backend_id``.
    An endpoint that is not a catalogue BYOK endpoint (a house rung), and a model
    the catalogue does not price, give 0.0.
    """
    if event.cost_usd > 0.0:
        return event.cost_usd
    declared = byok_declared_price_per_1m(event.endpoint_url, event.model_name or "")
    if declared is None:
        return 0.0
    price_in, price_out = declared
    # Rounded to ten places, as the workflow terminal rounds the same quotient, so the
    # floor and a terminal that priced the run itself store the same figure.
    return round(
        float(
            (
                Decimal(event.tokens_input) * price_in
                + Decimal(event.tokens_output) * price_out
            )
            / Decimal(1_000_000)
        ),
        10,
    )


def _measure_actual_cost(
    event: ModelProjectionTaskDelegatedEvent,
    price_of_call: Callable[..., float | None] = byok_priced_actual_cost,
) -> ModelActualCostProjection:
    """Resolve the MEASURED actual cost + honest savings for one delegation row.

    OMN-13355 wiring. The workflow handler emits the durable task-delegated event
    with ``cost_usd`` hardcoded to 0.0, so a saving of ``counterfactual - cost_usd``
    is really ``counterfactual - 0`` — the full counterfactual, overstated by the
    serving tier's real (non-zero, for metered / budgeted-overage) cost. When the
    event carries a pinned premium counterfactual and a serving tier name, this
    re-prices the measured tokens through that tier's typed cost model and returns
    ``cost_savings_usd = counterfactual - measured_actual``.

    Fall-through (preserves the event's own values, no recompute):
      * No cost_tier_name — the serving tier is unknown, so the typed cost model
        cannot be resolved; keep the event values + carried provenance.

    OMN-13408 (FAILED / escalation path, ``premium_counterfactual=None``): the
    terminal's own ``cost_usd`` is the AUTHORITATIVE total — ``_emit_terminal``
    already sums the final tier's measured cost plus the prior attempted tiers'
    banked metered spend, counting the terminal attempt exactly once (its
    escalation_history entry is NOT re-banked). So when the terminal carried a
    non-zero ``cost_usd`` the projection trusts it verbatim (no re-add of
    escalation_history, which would double-count the terminal tier). But when the
    terminal carried ``cost_usd=0.0`` despite a metered serving tier with real
    served tokens — the live defect (CID 21077717: FAILED, escalation_count=1,
    metered ``cheap_cloud`` glm-5.2, served input=103/output=1777, but
    ``cost_usd=0.0`` persisted while a savings number was quoted) — the projection
    re-measures the served tokens through the SAME ``recompute_actual_cost_and_savings``
    the completed/savings path uses, so ``cost_usd > 0`` whenever metered tokens
    were served. The terminal cost is the source of truth; this re-measurement is
    its honest floor, not a second estimate path. On a customer's key the sum in
    escalation_history counts instead when it is larger: the event then left out a charge
    (OMN-26688). The saving stays 0 with no
    counterfactual baseline, but the measured cost is honest — closing the
    dual-path (tokens-carry, cost-does-not) inconsistency the ticket forbids.

    ``price_of_call`` prices a call on a customer's key. The cloud writer hands on one
    that knows the rows of its price table (OMN-26688 AC20).
    """
    if not event.cost_tier_name:
        # Unknown serving tier (e.g. legacy zero-token golden-chain rows, or a
        # remote-agent A2A terminal with no tier): the typed cost model cannot be
        # resolved, so keep the event values + carried provenance verbatim.
        return ModelActualCostProjection(
            cost_usd=event.cost_usd,
            cost_savings_usd=event.cost_savings_usd,
            headroom_consumed_usd=event.budget_headroom_consumed_usd,
            cost_tier_type=event.cost_tier_type,
            cost_tier_name=event.cost_tier_name,
            cost_measurement_source=event.cost_measurement_source,
        )

    # What an earlier call cost although it stated 0. The savings record counts it too.
    unstated_usd = 0.0
    if event.quality_gate_passed and not _is_harness_tier(event.cost_tier_name):
        # OMN-26688 AC17: every answered call is asked, not only the last one. The
        # customer's own machine costs nothing at a provider.
        run = HandlerRunSavingsCost().of_first_event(
            price_of_call=price_of_call,
            history=event.escalation_history,
            tier=event.cost_tier_name,
            route=event.answering_backend,
            backend_id=event.backend_id,
            endpoint_url=event.endpoint_url,
            model=event.model_name or "",
            tokens=(event.tokens_input, event.tokens_output),
            total_usd=event.cost_usd,
            final_usd=event.final_attempt_cost_usd,
        )
        if run.cost_usd is None:
            return ModelActualCostProjection(
                cost_tier_name=event.cost_tier_name, cost_measurement_source=run.source
            )
        unstated_usd = float(run.earlier_unstated_usd)
        source = run.source or ("metered" if run.cost_usd > 0 else "")
        if source and (
            event.cost_tier_name == TENANT_OVERLAY_TIER_NAME
            or resolve_byok_backend_by_id(event.backend_id) is not None
            or run.last_on_unnamed_key
        ):
            return ModelActualCostProjection(
                cost_usd=float(run.cost_usd),
                cost_savings_usd=(
                    0.0
                    if event.premium_counterfactual is None
                    else float(
                        event.premium_counterfactual.counterfactual_cost_usd
                        - run.cost_usd
                    )
                ),
                cost_tier_type=source,
                cost_tier_name=event.cost_tier_name,
                cost_measurement_source=source,
            )

    # OMN-24859: a call made on a customer's own key (BYOK) serves on the
    # tenant_overlay tier, which has no typed cost model, so the recompute below
    # books it at cost_usd=0.0 / no_cost_model even though the BYOK catalogue
    # declares a price for the backend and model. Price it from that declared
    # price first. None (house backend, or a model with no declared price)
    # leaves the tier recompute below untouched.
    #
    # OMN-26953: a real overlay terminal carries no ``backend_id``, so the call above
    # returned None for it and the zero stood. On the tenant overlay tier, a terminal
    # that carries no cost of its own is priced from the endpoint it names; a positive
    # terminal cost is still kept by ``_tenant_overlay_cost_usd`` below.
    #
    # OMN-26688 AC20: a failed run that states a cost keeps it, with that of its earlier
    # calls. A list price is only added for a last call that stated none itself. After a
    # last call without an answer the event names the call before it, but leaves out the
    # charge of that call. Only the history states it then, and so more than the event.
    stated_usd, last_usd = 0.0, event.final_attempt_cost_usd
    if not event.quality_gate_passed:
        stated_usd = max(event.cost_usd, 0.0)
        in_history_usd = round(
            _sum_escalation_attempt_costs(event.escalation_history), 10
        )
        if in_history_usd > round(stated_usd, 10):
            stated_usd, last_usd = in_history_usd, None
    if stated_usd > 0.0 and (last_usd is None or last_usd > 0.0):
        on_own_key = (
            event.cost_tier_name == TENANT_OVERLAY_TIER_NAME
            or resolve_byok_backend_by_id(event.backend_id) is not None
        )
        byok_cost_usd = stated_usd if on_own_key else None
    else:
        byok_cost_usd = price_of_call(
            backend_id=event.backend_id,
            model_name=event.model_name,
            prompt_tokens=event.tokens_input,
            completion_tokens=event.tokens_output,
            endpoint_url=(
                event.endpoint_url
                if event.cost_tier_name == TENANT_OVERLAY_TIER_NAME
                and event.cost_usd <= stated_usd
                else None
            ),
        )
        if byok_cost_usd is not None:
            byok_cost_usd = round(byok_cost_usd + stated_usd, 10)
    if byok_cost_usd is not None:
        # The saving stays auditable the same way the recompute's completed path
        # is: counterfactual - measured actual, against the pinned premium
        # counterfactual. No counterfactual (failed/escalation terminal) quotes
        # saving.
        savings_usd = (
            float(event.premium_counterfactual.counterfactual_cost_usd) - byok_cost_usd
            if event.premium_counterfactual is not None
            else 0.0
        )
        return ModelActualCostProjection(
            cost_usd=byok_cost_usd,
            cost_savings_usd=savings_usd,
            headroom_consumed_usd=0.0,
            cost_tier_type="metered",
            cost_tier_name=event.cost_tier_name,
            cost_measurement_source="metered",
        )

    measurement = recompute_actual_cost_and_savings(
        tier_name=event.cost_tier_name,
        prompt_tokens=event.tokens_input,
        completion_tokens=event.tokens_output,
        premium_counterfactual=event.premium_counterfactual,
    )

    if (
        event.cost_tier_name == TENANT_OVERLAY_TIER_NAME
        and measurement.cost_measurement_source == "no_cost_model"
    ):
        tenant_overlay_cost_usd = _tenant_overlay_cost_usd(event)
        if tenant_overlay_cost_usd > 0.0:
            # OMN-24874: the registry has no cost model for the tenant overlay tier
            # (a run on the customer's own key), so the re-measurement above is a
            # zero that proves nothing. Same authority order as the OMN-13408 branch
            # below: the terminal's own positive ``cost_usd`` is the total (it
            # priced the run from the catalogue's declared model price), and only a
            # terminal that arrives with ``cost_usd`` 0 is floored by pricing the
            # served tokens from the same declared price (OMN-24859 case). Either
            # way the stored source is ``metered``, never the zero
            # re-measurement's ``no_cost_model``. Any other tier without a cost
            # model is not touched here and keeps the registry re-measurement.
            return ModelActualCostProjection(
                cost_usd=tenant_overlay_cost_usd,
                cost_savings_usd=(
                    0.0
                    if event.premium_counterfactual is None
                    else float(
                        event.premium_counterfactual.counterfactual_cost_usd
                        - Decimal(str(tenant_overlay_cost_usd))
                    )
                ),
                # Own-key spend never draws down the platform's ceiling headroom: a
                # ``metered`` tier type draws none (pricing.py), the workflow terminal
                # carries none, and a headroom a producer stamped on this run is not kept.
                headroom_consumed_usd=0.0,
                cost_tier_type="metered",
                cost_tier_name=event.cost_tier_name,
                cost_measurement_source="metered",
            )

    if event.premium_counterfactual is None:
        # FAILED / escalation terminal (OMN-13408). The terminal's ``cost_usd``
        # is the authoritative total (final + prior, counted once). Trust it when
        # it is already non-zero — re-adding escalation_history here would
        # double-count the terminal tier (its own entry is in that history). Only
        # when the terminal lost the cost (0.0) despite a metered serving tier
        # with served tokens do we substitute the tier-priced floor so a row with
        # real metered tokens can never persist ``cost_usd=0``.
        floor_cost_usd = measurement.cash_cost_usd
        total_cost_usd = event.cost_usd if event.cost_usd > 0.0 else floor_cost_usd
        # No auditable counterfactual baseline on the failure path, so there is no
        # honest saving to report — never quote ``counterfactual - 0``.
        return ModelActualCostProjection(
            cost_usd=total_cost_usd + unstated_usd,
            cost_savings_usd=0.0,
            headroom_consumed_usd=measurement.headroom_consumed_usd,
            cost_tier_type=measurement.cost_tier_type,
            cost_tier_name=measurement.cost_tier_name,
            cost_measurement_source=measurement.cost_measurement_source,
        )

    # COMPLETED / accepted path (OMN-13535): the recompute prices only the FINAL
    # accepted tier. Earlier metered tiers that ran and were rejected before the
    # final tier was accepted carry their per-tier spend in ``escalation_history``;
    # add it so an accepted-on-free escalation that burned metered budget reports
    # the real total cost (and honest saving = counterfactual - total), instead of
    # zeroing to the free final tier.
    prior_attempt_cost_usd = _sum_escalation_attempt_costs(event.escalation_history)
    prior_attempt_cost_usd += unstated_usd
    total_cost_usd = measurement.cash_cost_usd + prior_attempt_cost_usd
    total_savings_usd = measurement.cost_savings_usd - prior_attempt_cost_usd
    return ModelActualCostProjection(
        cost_usd=total_cost_usd,
        cost_savings_usd=total_savings_usd,
        headroom_consumed_usd=measurement.headroom_consumed_usd,
        cost_tier_type=measurement.cost_tier_type,
        cost_tier_name=measurement.cost_tier_name,
        cost_measurement_source=measurement.cost_measurement_source,
    )


def validate_actual_cost_provenance(row: dict[str, object]) -> None:
    """Assert a delegation_events row's savings is backed by a measured actual cost.

    OMN-13355 recompute validator. A row that claims a non-zero ``cost_savings_usd``
    must prove its provenance:

      1. ``cost_measurement_source`` is non-empty — it records HOW ``cost_usd`` was
         measured (free_local | metered | budgeted_* | no_cost_model). An empty
         source means the saving was computed against the hardcoded 0.0, the exact
         bug this ticket closes.
      2. If a ``premium_counterfactual`` is present, the saving reconciles:
         ``cost_savings_usd == counterfactual_cost_usd - cost_usd`` (within a
         Decimal tolerance). This is the audit invariant — a verifier recomputes
         the saving from the persisted counterfactual and actual cost.

    Raises ``ValueError`` on a provenance gap so the projection's own tests and
    the OCC evidence path can assert the invariant. Side-effect free.
    """
    savings = _as_decimal(row.get("cost_savings_usd"))
    cost = _as_decimal(row.get("cost_usd"))
    source = str(row.get("cost_measurement_source") or "")
    if savings != Decimal("0") and not source:
        raise ValueError(
            "delegation_events row claims a non-zero cost_savings_usd but carries "
            "no cost_measurement_source — savings was computed without an "
            "actual-cost measurement (OMN-13355 provenance gap)"
        )
    counterfactual = row.get("premium_counterfactual")
    if isinstance(counterfactual, dict):
        cf_cost = _as_decimal(counterfactual.get("counterfactual_cost_usd"))
        if abs((cf_cost - cost) - savings) > Decimal("0.000001"):
            raise ValueError(
                "delegation_events row savings does not reconcile: "
                f"counterfactual_cost_usd({cf_cost}) - cost_usd({cost}) != "
                f"cost_savings_usd({savings}) (OMN-13355 audit invariant)"
            )


def _preserve_existing_evidence(
    db: DatabaseAdapter,
    row: dict[str, object],
) -> bool:
    """Keep terminal evidence when a sparse compatibility event arrives later.

    Returns whether the stored row ran a model and states no count, which the
    caller hands to ``_stamp_not_routed``; the flag never rides on the row, so
    no write can carry it (OMN-18534).
    """
    correlation_id = row.get(CONFLICT_KEY)
    if not correlation_id:
        return False
    # Read under the declared row tenant, matching the async writer. Using
    # the writer's configured tenant here can blind the merge or fail its UUID
    # policy cast even though the terminal carries a valid tenant (OMN-20651).
    filters = {CONFLICT_KEY: correlation_id}
    if row.get("tenant_id"):
        filters["tenant_id"] = row["tenant_id"]
    existing_rows = db.query(TABLE, filters)
    if not existing_rows:
        _settle_first_write(row)
        return False
    existing = existing_rows[0]
    if _is_sparse_task_type(row.get("task_type")) and not _is_sparse_task_type(
        existing.get("task_type")
    ):
        row["task_type"] = existing["task_type"]
    # First, while the row holds only this event's own evidence: the merges
    # below copy tokens and a routed model in from the stored row.
    stored_ran_inference = _inherit_timing_and_turn_count(row, existing)
    # OMN-17427: a stored failure terminal is never partly overwritten by a
    # non-terminal or out-of-order event. Decided from the two events' own
    # terminal meaning and times, before any column is merged.
    carry_score = fold_terminal_ownership(existing, row)
    # OMN-20303: a later terminal that states no counterfactual, session or
    # actor keeps the run's stored ones, so a kept saving keeps its baseline.
    row.update(
        HandlerDelegationRunAttributionFold()
        .handle(ModelDelegationRunAttributionFoldRequest(stored=existing, incoming=row))
        .row_columns()
    )
    for key in ("prompt_text", "response_text", "context_pack_hash"):
        if _is_blank(row.get(key)) and not _is_blank(existing.get(key)):
            row[key] = existing[key]
    # OMN-13596: a confirmed PASS row's response_text must never be overwritten
    # by a later FAILED/timeout terminal's error string. When the existing row
    # has quality_gate_passed=True and the incoming row has quality_gate_passed=False,
    # preserve the existing response_text (which carries the real model answer)
    # regardless of whether the incoming row's response_text is blank.
    if bool(existing.get("quality_gate_passed")) and not bool(
        row.get("quality_gate_passed")
    ):
        existing_response = existing.get("response_text")
        if not _is_blank(existing_response):
            row["response_text"] = existing_response
    for key in (
        "tokens_input",
        "tokens_output",
        "tokens_to_compliance",
        "cost_usd",
        "cost_savings_usd",
        "delegation_latency_ms",
        "pricing_manifest_version",
        "required_bar",
        "actual_score",
        "escalation_count",
    ):
        if key == "actual_score" and not carry_score:
            continue
        if _is_zero(row.get(key)) and not _is_zero(existing.get(key)):
            row[key] = existing[key]
    # OMN-19448: sparse later terminals keep trace, routing and stop reason.
    for key in (
        "authority_source",
        "score_source",
        "trace_id",
        "routed_model",
        "answering_backend",
        "backend_id",
        "host",
        "finish_reason",
        "requested_model",
    ):
        # OMN-17427: a failure over a stored completion owns the model
        # columns, so it inherits no routed model from the event it
        # replaces and both arrival orders read the same failure.
        if key == "routed_model" and not carry_score:
            continue
        if _is_blank(row.get(key)) and not _is_blank(existing.get(key)):
            row[key] = existing[key]
            if key == "finish_reason" and row.get("truncated") is None:
                row["truncated"] = existing.get("truncated")
    _settle_stored_write(existing, row)
    return stored_ran_inference


def _is_unnamed_model(value: object) -> bool:
    """True for a model column that names no model (OMN-19448)."""
    return (
        _is_blank(value)
        or str(value).strip().lower() in _UNNAMED_MODELS
        or names_no_model(value)
    )


def _stamp_gate_verdict(
    row: dict[str, object],
    terminal_ok: bool,
    event: ModelDelegateSkillTerminalProjection,
) -> None:
    """Stamp what the attempt ladder and the named tests say about the gate."""
    if not terminal_ok:
        # A ladder-proven failure must not project as a passing delegation.
        row["quality_gate_passed"] = False
    _stamp_untested(row, event.rule_evaluations)


def _reserve_untested_detail(row: dict[str, object]) -> None:
    """Only test evidence may supply the exact reason the runs page recognises."""
    if row.get("quality_gate_detail") == NO_NAMED_TESTS_UNTESTED_REASON:
        row["quality_gate_detail"] = f"reported: {NO_NAMED_TESTS_UNTESTED_REASON}"


def _stamp_untested(row: dict[str, object], rules: object) -> None:
    _reserve_untested_detail(row)
    if (
        row.get("terminal_ok") is not True
        or row.get("terminal_failure_cause") is not None
        or row.get("quality_gate_passed") is False
        or row.get("operational_outcome") == "terminal_construction_failed"
    ):
        return
    if not isinstance(rules, list | tuple):
        return
    # Match name and reason on one evaluation, using the gate's test vocabulary.
    reason = None
    for rule in rules:
        evaluation = ModelQualityRuleEvaluation.model_validate(rule)
        if ran_untested((evaluation,)) and (
            reason is None or evaluation.detail == NO_NAMED_TESTS_UNTESTED_REASON
        ):
            reason = evaluation.detail
    if reason is not None:
        row["content_verdict"] = "undetermined"
        if resolve_task_class_execution_required(str(row.get("task_type"))):
            row["quality_gate_detail"] = reason


def _is_sparse_task_type(value: object) -> bool:
    return not isinstance(value, str) or value.strip() in {"", "unknown"}


def _settle_first_write(row: dict[str, object]) -> None:
    """Reconcile a row that has no stored predecessor (OMN-19448, OMN-28293)."""
    apply_terminal_precedence({}, row)
    keep_undetermined_verdict({}, row)


def _state_run_cost(
    row: dict[str, object],
    event: ModelDelegateSkillTerminalProjection,
    price_of_call: Callable[..., float | None] = byok_priced_actual_cost,
) -> None:
    """What the run of a delegate-skill terminal cost, unless the canonical one said it.

    The key ``cost_measurement_source`` in the row is the sign that the merge has
    decided (``_settle_run_cost``): this terminal's own row never has it.
    """
    if (
        "cost_measurement_source" in row
        or event.status != "completed"
        or event.quality_gate_passed is False
    ):
        return
    run = HandlerRunSavingsCost().of_second_event(event, price_of_call=price_of_call)
    if run.cost_usd is None:
        row.update(
            cost_usd=None, cost_savings_usd=0.0, cost_measurement_source=run.source
        )
    elif run.source and not _is_harness_tier(row.get("cost_tier_name")):
        row.update(cost_usd=run.cost_usd, cost_measurement_source=run.source)
        if run.source == "free_local":
            row["cost_tier_type"] = run.source


def _settle_run_cost(existing: Mapping[str, object], row: dict[str, object]) -> None:
    """The canonical terminal decides what the run cost, in either order (OMN-26688 AC17).

    It carries more facts than the delegate-skill terminal, and only its row names
    ``cost_measurement_source``. The other one says the cost when the stored row has no
    source and it has an amount of its own, or none is stored. A harness run is left as
    it is.
    """
    if _is_harness_tier(row.get("cost_tier_name")):
        return
    if "cost_measurement_source" in row:
        if row["cost_measurement_source"] == "no_cost_model" and row.get(
            "quality_gate_passed"
        ):
            # The merge has just filled the unknown cost with the stored one.
            row["cost_usd"] = None
        elif existing.get("cost_measurement_source") == "no_cost_model" and row.get(
            "quality_gate_passed"
        ):
            # The delegate-skill terminal came first and did not know the cost, so its
            # saving was not stored. Now the cost is known.
            saving = _price_minus_cost(row)
            if saving is not None:
                row["cost_savings_usd"] = float(saving)
        return
    source = existing.get("cost_measurement_source")
    stored = existing.get("cost_usd")
    if source or (
        # The merge has filled this event's missing amount with the stored one.
        not _is_zero(stored) and _as_decimal(row.get("cost_usd")) == _as_decimal(stored)
    ):
        row["cost_usd"] = stored
        row["cost_measurement_source"] = source or ""


def _settle_stored_write(existing: dict[str, object], row: dict[str, object]) -> None:
    """Finish both writers' evidence merges in the same precedence order."""
    _settle_run_cost(existing, row)
    if bool(existing.get("request_override_applied")):
        row["request_override_applied"] = True
    if existing.get("override_within_bounds") is False:
        row["override_within_bounds"] = False
    if (
        _as_int(row.get("compliance_attempts")) <= 1
        and _as_int(existing.get("compliance_attempts")) > 1
    ):
        row["compliance_attempts"] = existing["compliance_attempts"]
    _preserve_terminal_failure(existing, row)
    # OMN-19448: after precedence, so a model inherited from the stored row
    # never makes an unevidenced handler failure read as evidenced.
    _preserve_run_attribution(existing, row)
    keep_undetermined_verdict(existing, row)
    # The exact reason belongs to the winning verdict. Other details stay event-local.
    if (
        row.get("terminal_ok", existing.get("terminal_ok")) in (True, 1)
        and row.get("content_verdict") == "undetermined"
        and existing.get("content_verdict") == "undetermined"
        and existing.get("quality_gate_detail") == NO_NAMED_TESTS_UNTESTED_REASON
    ):
        row["quality_gate_detail"] = NO_NAMED_TESTS_UNTESTED_REASON


def _preserve_run_attribution(
    existing: Mapping[str, object], row: dict[str, object]
) -> None:
    """Keep the model a stored event named when a later event names none (OMN-19448).

    A failed run names the model of its last rung. A sparse event for the same
    run (a canonical terminal, a late timeout) carries no model, so whichever
    order the events arrive in, the row keeps the model that was named: this
    runs on every write, and a later event that does name a model replaces it.

    A failure terminal over a stored non-failure row owns the model columns
    (OMN-17427), so it inherits no model from the event it replaces: both
    arrival orders then read the same failure.
    """
    if is_failure_terminal(row) and not is_failure_terminal(existing):
        return
    for key in ("model_name", "cost_tier_name"):
        if _is_unnamed_model(row.get(key)) and not _is_unnamed_model(existing.get(key)):
            row[key] = existing[key]
    stored_target = existing.get("delegated_to")
    if (
        (
            _is_blank(row.get("delegated_to"))
            or row.get("delegated_to") == _DELEGATE_SKILL_PLACEHOLDER
        )
        and not _is_unnamed_model(stored_target)
        and stored_target != _DELEGATE_SKILL_PLACEHOLDER
    ):
        row["delegated_to"] = stored_target


class _TurnCountSource(Protocol):
    """A terminal that knows whether it reported a count, and what it recorded."""

    @property
    def turn_count_reported(self) -> bool: ...

    @property
    def has_attempt_record(self) -> bool: ...


def _has_attempt_evidence(row: Mapping[str, object]) -> bool:
    """True when the row records an attempt, or tokens a model call spent (OMN-18534)."""
    history = row.get("attempt_history")
    if isinstance(history, str):
        history = history.strip()
        if history not in ("", "[]", "null"):
            return True
    elif history:
        return True
    return any(_as_int(row.get(key)) > 0 for key in ("tokens_input", "tokens_output"))


def _ran_inference(row: Mapping[str, object]) -> bool:
    """True when the row names a model it ran, or holds attempt evidence."""
    return _has_attempt_evidence(row) or not (
        _is_unnamed_model(row.get("model_name")) and _is_blank(row.get("routed_model"))
    )


def _inherit_timing_and_turn_count(
    row: dict[str, object], existing: Mapping[str, object]
) -> bool:
    """Let a sparse terminal inherit a stored timing or turn count (OMN-18534).

    A measured zero is evidence, so only None may inherit a stored value, and a
    sparse later terminal that ran no model keeps a recorded zero.

    Provenance of a stored zero: the writer stamps a zero only on a failure row
    (``_stamp_not_routed``), so a zero on a row whose terminal did not fail was
    reported and is kept under any later no-count terminal. A zero on a stored
    failure is kept while that failure owns its terminal columns (a typed cause,
    reported or stamped alike); otherwise a later no-count terminal that names a
    model it ran contradicts it, and the count is NULL (that terminal's own
    count is unknown).

    Returns True when the stored row ran a model and states no count: the caller
    hands that to ``_stamp_not_routed`` so an event that ran nothing does not
    stamp a zero over it. The flag is returned, never set on the row.
    """
    stored_ran_inference = existing.get("turn_count") is None and _ran_inference(
        existing
    )
    stored_failed = existing.get("terminal_ok") is not None and not bool(
        existing.get("terminal_ok")
    )
    for key in ("queue_wait_ms", "execution_ms", "turn_count"):
        if row.get(key) is not None or existing.get(key) is None:
            continue
        if (
            key == "turn_count"
            and existing[key] == 0
            and stored_failed
            and _ran_inference(row)
        ):
            row[key] = None  # named, so the write replaces the stored 0 with NULL
            continue
        row[key] = existing[key]
    return stored_ran_inference


def _stamp_not_routed(
    row: dict[str, object],
    event: _TurnCountSource,
    *,
    stored_ran_inference: bool = False,
    price_of_call: Callable[..., float | None] = byok_priced_actual_cost,
) -> None:
    """Name a failed run that carried no try as not routed, with the reason (OMN-19448).

    A run that failed before any try (a timeout before routing, a runtime
    shutdown) has no rung to name a model, backend or host from, and its row
    used to read blank, which the dashboard shows as an unknown model. When
    neither this event nor an earlier one named a model, the row reads
    ``not routed (<cause>)`` for the model and ``not routed`` for the backend and
    host, so a failed run never reads unknown. A run that was routed names its
    routed model and backend instead; only its blank host may be stamped, with
    ``no model reached`` (OMN-23381).

    Both writers call this after the merge with the stored row, so a delegate-skill
    terminal is also asked here what its run cost (OMN-26688 AC17).

    OMN-18534: such a run, or one refused before dispatch, made no inference
    call, so its turn count is stamped 0 only when no terminal reported a count
    (not even a malformed one) and the row holds no attempt evidence. A count
    any terminal reported is kept as it is.
    """
    if isinstance(event, ModelDelegateSkillTerminalProjection):
        _state_run_cost(row, event, price_of_call)
    if row.get("terminal_ok") is not False:
        return
    cause = row.get("terminal_failure_cause")
    not_routed = _is_unnamed_model(row.get("model_name")) and _is_blank(
        row.get("routed_model")
    )
    # A refusal is stamped like any other run that dispatched nothing: only
    # when neither this row nor the stored row names a model it ran or holds
    # attempt evidence. A refusal that arrives over a routed row says nothing
    # about the calls that row's own terminal made, so the count stays NULL:
    # naming the cause here would stamp 0 over exactly that row.
    if (
        row.get("turn_count") is None
        and not event.turn_count_reported
        and not event.has_attempt_record
        and not stored_ran_inference
        and not _ran_inference(row)
    ):
        row["turn_count"] = 0
    if not not_routed:
        _stamp_no_model_reached(row)
        return
    reason = str(cause) if not _is_blank(cause) else "no routing decision recorded"
    row["model_name"] = f"{NOT_ROUTED} ({reason})"
    if _is_blank(row.get("delegated_to")) or (
        row.get("delegated_to") == _DELEGATE_SKILL_PLACEHOLDER
    ):
        row["delegated_to"] = row["model_name"]
    for key in ("backend_id", "host"):
        if _is_blank(row.get(key)):
            row[key] = NOT_ROUTED


async def _price_of_call(
    count: Callable[[Callable[..., float | None]], object], db_for: Callable[..., Any]
) -> Callable[..., float | None]:
    """What prices a call of the run that ``count`` counts, for the cloud writer: the
    price table first (OMN-26688 AC20)."""
    table = await PROVIDER_PRICE_LISTS.prices_in_table(
        count, db_for("provider_price_lists", operation="read")
    )
    return partial(byok_priced_actual_cost, table=table)


async def _measure_at_table_prices(
    event: ModelProjectionTaskDelegatedEvent, db_for: Callable[..., Any]
) -> ModelActualCostProjection:
    """``_measure_actual_cost`` for the cloud writer."""
    price_of_call = await _price_of_call(partial(_measure_actual_cost, event), db_for)
    return _measure_actual_cost(event, price_of_call)


async def _stamp_run_at_table_prices(
    row: dict[str, object],
    event: ModelDelegateSkillTerminalProjection,
    db_for: Callable[..., Any],
    stored_ran_inference: bool,
) -> None:
    """``_stamp_not_routed`` for the cloud writer, then what the run took."""
    price_of_call = await _price_of_call(
        partial(_state_run_cost, dict(row), event), db_for
    )
    _stamp_not_routed(
        row,
        event,
        stored_ran_inference=stored_ran_inference,
        price_of_call=price_of_call,
    )
    _stamp_unmeasured_latency(row, event.execution_duration_ms)


def _stamp_caller_lane(row: dict[str, object], lane: str | None) -> None:
    """Store a well-formed caller lane (OMN-23381).

    A terminal with no lane, or a malformed one, names no column.
    """
    if lane is not None and caller_lane_refusal(lane) is None:
        row["caller_lane"] = lane


def _stamp_no_model_reached(row: dict[str, object]) -> None:
    """Say no model was reached where a routed run would name no host (OMN-23381).

    A harness rung has no endpoint, so a call that was refused before any model
    answered left the host blank. The row keeps the model and backend that were
    asked and reads ``no model reached (<cause>)`` for the host. A named host, a
    run that did not fail, or any try that may have reached a model is left alone.
    """
    if row.get("terminal_ok") is not False or not _is_blank(row.get("host")):
        return
    history = row.get("attempt_history")
    if not isinstance(history, list) or not history:
        return
    causes = [
        str(attempt.get("failure_class") or "") if isinstance(attempt, Mapping) else ""
        for attempt in history
    ]
    if all(cause in HARNESS_NO_MODEL_EXIT_CAUSES for cause in causes):
        row["host"] = f"{NOT_REACHED} ({causes[-1]})"


def _deciding_rung_stop_reason(rungs: object) -> tuple[str | None, bool | None]:
    """Read the last accepted rung's stop reason, or the last rung (OMN-19448)."""
    if not isinstance(rungs, list | tuple) or not rungs:
        return None, None
    rung = rungs[-1]
    for candidate in reversed(rungs):
        if (
            isinstance(candidate, dict)
            and candidate.get("acceptance_decision") == "accept"
        ):
            rung = candidate
            break
    if not isinstance(rung, dict):
        return None, None
    finish_reason = rung.get("finish_reason")
    finish_reason = getattr(finish_reason, "value", finish_reason)
    if not isinstance(finish_reason, str) or not finish_reason.strip():
        return None, None
    truncated = (
        bool(rung["truncated"]) if "truncated" in rung else finish_reason == "length"
    )
    return finish_reason, truncated


def _stamp_terminal_stop_reason(
    row: dict[str, object],
    finish_reason: str | None,
    truncated: bool | None,
) -> None:
    """Name stop reason columns only when the terminal carries one (OMN-19448)."""
    if isinstance(finish_reason, str) and finish_reason.strip():
        row["finish_reason"] = finish_reason
        row["truncated"] = (
            truncated if truncated is not None else finish_reason == "length"
        )


def _stamp_terminal_trace_and_routing(
    row: dict[str, object],
    event: ModelProjectionTaskDelegatedEvent,
) -> None:
    """Name only non-blank terminal trace and routing columns (OMN-19448).

    Omitting absent values keeps a later sparse terminal from overwriting
    evidence an earlier terminal recorded with NULL.
    """
    for key in ("trace_id", "routed_model", "answering_backend"):
        value = getattr(event, key)
        if not _is_blank(value):
            row[key] = value
    # OMN-20162: the serving backend and host. The accepting attempt names them
    # on the typed ladder; explicit terminal fields fill what it leaves out.
    for key in ("backend_id", "host"):
        value = getattr(event, key)
        if not _is_blank(value):
            row[key] = str(value).strip()

    _stamp_terminal_timing_and_requested_model(
        row, event.requested_model, event.queue_wait_ms, event.execution_ms
    )
    _stamp_terminal_turn_count(row, event.turn_count)
    # OMN-26623 AC9: both typed writers (sync and asyncpg) stamp terminals here,
    # before their merge, so the derived attempt history rides the same step.
    _stamp_canonical_attempt_history(row, event)
    _stamp_caller_lane(row, event.caller_lane)


def _nonnegative_int_or_none(value: object) -> int | None:
    """Accept measured non-negative integers without coercing booleans."""
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def _failed_zero_to_none(duration_ms: int | None, failure_cause: object) -> int | None:
    """OMN-24615 AC8: a run that ended on a failure cause and timed nothing has no measured duration."""
    if duration_ms == 0 and failure_cause not in (None, ""):
        return None
    return duration_ms


def _stamp_terminal_timing_and_requested_model(
    row: dict[str, object],
    requested_model: str | None,
    queue_wait_ms: int | None,
    execution_ms: int | None,
) -> None:
    """Name only the terminal's requested model and measured timings (0058)."""
    if not _is_blank(requested_model):
        row["requested_model"] = requested_model
    # OMN-24615 AC8: the same rule as the canonical converter, on the skill-terminal path.
    execution_ms = _failed_zero_to_none(execution_ms, row.get("terminal_failure_cause"))
    for key, value in (
        ("queue_wait_ms", queue_wait_ms),
        ("execution_ms", execution_ms),
    ):
        if value is not None:
            row[key] = value


def _stamp_unmeasured_latency(
    row: dict[str, object], execution_duration_ms: int | None
) -> None:
    """Report a run's measured duration when no latency reached its row (OMN-19448).

    A budget-cancelled, shut-down or failed delegate-skill terminal states
    ``latency_ms`` 0 because no call was timed, and 1,397 of 1,630 failed rows
    on the dev lane in the week to 2026-10-22 read a 0 ms duration. The handler
    measured how long the run took (``execution_duration_ms``); that is the
    row's duration when no event, this one or an earlier one kept by the
    preserve step, supplied a latency. A measured latency is never replaced.
    """
    duration = _nonnegative_int_or_none(execution_duration_ms)
    if not duration:
        return
    for key in ("latency_ms", "delegation_latency_ms"):
        if _is_zero(row.get(key)):
            row[key] = duration


class _DeclaredDisposition(Protocol):
    """A terminal that may carry the declared operational outcome and verdict."""

    @property
    def operational_outcome(self) -> Enum | None: ...

    @property
    def content_verdict(self) -> Enum | None: ...


def _stamp_terminal_dispositions(
    row: dict[str, object], event: _DeclaredDisposition
) -> None:
    """Name the declared disposition pair; an omitted value leaves the column alone."""
    for column, terminal_disposition in (
        ("operational_outcome", event.operational_outcome),
        ("content_verdict", event.content_verdict),
    ):
        if terminal_disposition is not None:
            row[column] = terminal_disposition.value


def _stamp_terminal_turn_count(row: dict[str, object], turn_count: int | None) -> None:
    """Name the terminal's total inference calls; a reported zero is stored (0069)."""
    if turn_count is not None:
        row["turn_count"] = turn_count


def _stamp_skill_terminal_turn_count(
    row: dict[str, object], event: ModelDelegateSkillTerminalProjection
) -> None:
    """Store the delegate-skill terminal's count only when the payload carried one.

    The skill terminal model defaults an omitted count to 1 and derives one from
    the attempt list, and neither is a count the producer reported (the list
    omits compliance repairs). The column is stored only when the raw payload
    stated the count; otherwise it is left untouched.
    """
    if event.turn_count_reported:
        _stamp_terminal_turn_count(row, event.attempts_count)


def _blank_to_none(value: object) -> str | None:
    """Return a stripped string, or None for a missing or blank value."""
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _stamp_accepting_attempt(
    row: dict[str, object],
    attempts: Iterable[ModelDelegateSkillAttemptRecord],
) -> None:
    """Name the backend, host and model of the rung that served the run.

    OMN-20162: the accepting attempt is the first rung whose quality gate passed
    and that carries no failure class. It is also the routed model and answering
    backend the canonical terminal names as model_used and route (OMN-19448), so
    a delegate-skill-only row stores them too.

    OMN-19448: a run with no accepted rung was still routed, called and refused
    somewhere, and its row used to name no backend, host or routed model at all
    (1,629 of 1,630 failed rows on the dev lane in the week to 2026-10-22). Such
    a row now names them from its deciding rung, the last one the run reached,
    the rung :func:`_stamp_routing_tier` already reads for its tier.
    ``answering_backend`` stays the accepting rung's only: a refused rung did not
    deliver the run's answer. A terminal with no rungs names none of them, so the
    row stores NULL, never an empty backend.

    When the terminal names no model (``model_name`` blank, ``delegated_to`` the
    ``delegate-skill`` placeholder), the serving rung's model fills them, so a
    failed run reads the model that was called rather than an unknown one.
    """
    ladder = list(attempts)
    accepted = next(
        (
            attempt
            for attempt in ladder
            if attempt.quality_gate_passed and not (attempt.failure_class or "").strip()
        ),
        None,
    )
    serving = accepted if accepted is not None else (ladder[-1] if ladder else None)
    if serving is None:
        return
    for key, value in (("backend_id", serving.backend_id), ("host", serving.host)):
        text = _blank_to_none(value)
        if text is not None:
            row[key] = text
    routed_model = _blank_to_none(serving.model_id)
    if routed_model is not None:
        row["routed_model"] = routed_model
        if _is_blank(row.get("model_name")):
            row["model_name"] = routed_model
        if _is_blank(row.get("delegated_to")) or row.get("delegated_to") == (
            _DELEGATE_SKILL_PLACEHOLDER
        ):
            row["delegated_to"] = routed_model
    if accepted is not None:
        answering_backend = _blank_to_none(accepted.backend_id)
        if answering_backend is not None:
            row["answering_backend"] = answering_backend


def _stamp_routing_tier(
    row: dict[str, object],
    attempts: Iterable[ModelDelegateSkillAttemptRecord],
) -> None:
    """Name the routing tier the run was served on (OMN-20755).

    The tier the delegate's receipt reports as ``routing_tier``: the accepting
    attempt's ``tier`` (the first rung whose gate passed with no failure class,
    the same rung :func:`_stamp_accepting_attempt` reads), else the last rung
    the run reached, because a run that was refused everywhere was still routed
    there. A terminal with no attempts names no column, so a tier an earlier
    terminal recorded for the same correlation is not overwritten.

    Before this the delegate-skill terminal named no ``cost_tier_name`` at all,
    so a local install stored NULL on every run and the Tier mix showed every
    run as not tier-routed while each receipt named its tier.
    """
    ladder = list(attempts)
    accepted = next(
        (
            attempt
            for attempt in ladder
            if attempt.quality_gate_passed and not (attempt.failure_class or "").strip()
        ),
        None,
    )
    serving = accepted if accepted is not None else (ladder[-1] if ladder else None)
    tier = _blank_to_none(serving.tier) if serving is not None else None
    if tier is not None:
        row["cost_tier_name"] = tier


def _stamp_declared_failure_cause(
    row: dict[str, object],
    cause: EnumDelegationTerminalFailureCause | None,
) -> None:
    """Copy a canonical terminal's own failure cause onto its row (OMN-19448).

    Named only when the terminal declares one. A terminal without a cause
    leaves the key unnamed, so a cause an earlier terminal recorded for the
    same correlation is not overwritten with NULL (the sticky rule in
    ``_preserve_terminal_failure`` covers the named-as-blank case too).
    """
    if cause is not None:
        row["terminal_failure_cause"] = cause.value


def _preserve_terminal_failure(
    existing: dict[str, object],
    row: dict[str, object],
) -> None:
    """Make a typed terminal failure sticky across later terminals (OMN-15503).

    Exactly one durable terminal exists per accepted command (the
    correlation_id UPSERT key), so a command that emits several terminal
    events resolves by last-write-wins. That is the defect: in the
    2026-07-29 forced-429 capture the LAST terminal on the wire was an outer
    ``delegate-skill-completed`` claiming success, and it overwrote the two
    honest quota-refusal terminals that preceded it.

    A typed failure cause is therefore monotone: once recorded for a
    correlation it is not erased by a later terminal that carries no cause of
    its own, and the attempt ladder that proved it is retained. A later
    terminal carrying its OWN typed cause still wins — this preserves
    evidence, it does not freeze the row.

    OMN-19559: an evidenced success wins over an unevidenced handler-local
    failure in either delivery order. A failed terminal also reconciles a
    completed outcome and a usable/correct verdict with its typed cause.
    """
    _keep_stored_attempt_history(existing, row)
    if supersedes_handler_failure(existing, row):
        row["terminal_failure_cause"] = None
        row["terminal_ok"] = True
        row["operational_outcome"] = "completed"
        if row.get("content_verdict") != "undetermined":
            row["content_verdict"] = (
                "correct" if existing.get("content_verdict") == "correct" else "usable"
            )
        return
    existing_cause = existing.get("terminal_failure_cause")
    if not _is_blank(existing_cause) and _is_blank(row.get("terminal_failure_cause")):
        row["terminal_failure_cause"] = existing_cause
        row["terminal_ok"] = False
        row["quality_gate_passed"] = False
        incoming_history = row.get("attempt_history")
        existing_history = existing.get("attempt_history")
        if isinstance(existing_history, list) and len(existing_history) > len(
            incoming_history if isinstance(incoming_history, list) else []
        ):
            row["attempt_history"] = existing_history
    apply_terminal_precedence(existing, row)
    # OMN-24615 AC8: both writers' merges end here, so a failed run inherits no stored 0 ms as measured.
    duration = row.get("execution_ms")
    if isinstance(duration, int):
        cause = row.get("terminal_failure_cause")
        row["execution_ms"] = _failed_zero_to_none(duration, cause)


_ACCEPTANCE_DECISIONS = frozenset({"accept", "climb", "terminate"})


def _has_attempt_history(value: object) -> bool:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return False
    return isinstance(value, list) and len(value) > 0


def _log_dropped_history(correlation_id: object, index: int, why: str) -> None:
    logger.warning(
        "OMN-26623: no attempt history derived for run %s: rung %d, %s",
        correlation_id,
        index,
        why,
    )


def _canonical_attempt_history(
    correlation_id: object, rungs: Iterable[object]
) -> list[dict[str, object]]:
    """OMN-26623 AC9: a canonical terminal's escalation_history as attempt records.

    Rung 1 is the first try; each later rung is a whole escalation whose parent is
    the rung before it. A rung passed the gate only when it was accepted. A rung
    that is not a mapping, names no model or does not validate makes the whole
    history empty: a run with no trustworthy ladder stays uncounted, never a
    guessed pass.
    """
    history: list[dict[str, object]] = []
    parent: UUID | None = None
    for index, rung in enumerate(rungs):
        if not isinstance(rung, Mapping):
            _log_dropped_history(correlation_id, index, "the rung is not a mapping")
            return []
        model = rung.get("model_used")
        if not isinstance(model, str) or not model.strip():
            _log_dropped_history(correlation_id, index, "the rung names no model")
            return []
        decision = rung.get("acceptance_decision")
        decision = decision if decision in _ACCEPTANCE_DECISIONS else None
        score = rung.get("quality_score")
        cost = rung.get("cost_usd")
        if any(
            isinstance(value, float) and not math.isfinite(value)
            for value in (score, cost)
        ):
            # Postgres refuses NaN and Infinity in JSONB, so storing one would
            # drop the whole event; the run keeps no history instead.
            _log_dropped_history(correlation_id, index, "a non-finite number")
            return []
        failure_class = rung.get("failure_class")
        attempt_id = derived_attempt_id(correlation_id, index)
        try:
            record = ModelDelegateSkillAttemptRecord(
                tier=str(rung.get("tier_name") or ""),
                backend_id=str(rung.get("backend_ref") or ""),
                model_id=model,
                quality_gate_passed=decision == "accept",
                quality_score=(
                    float(score)
                    if isinstance(score, int | float) and not isinstance(score, bool)
                    else None
                ),
                cost_usd=max(float(cost), 0.0)
                if isinstance(cost, int | float)
                else 0.0,
                failure_class=failure_class if isinstance(failure_class, str) else None,
                acceptance_decision=decision,
                attempt_id=attempt_id,
                attempt_kind=(
                    EnumDelegationAttemptKind.FIRST_TRY
                    if index == 0
                    else EnumDelegationAttemptKind.WHOLE_ESCALATION
                ),
                parent_attempt_id=parent,
            )
        except ValueError as exc:
            # The event still projects; only this run's derived history is skipped.
            _log_dropped_history(correlation_id, index, f"invalid rung: {exc}")
            return []
        history.append(record.model_dump(mode="json"))
        parent = attempt_id
    return history


def _stamp_canonical_attempt_history(
    row: dict[str, object], event: ModelProjectionTaskDelegatedEvent
) -> None:
    """OMN-26623 AC9: a typed terminal's rungs become its attempt history.

    A cloud run's canonical terminal names its rungs only as escalation_history,
    and the weekly quality view counts only rows with an attempt history, so the
    hosted table read 0 runs. ``_keep_stored_attempt_history`` drops the derived
    list again in the merge when the run already stored one.
    """
    correlation_id = row.get(CONFLICT_KEY)
    if not correlation_id or _has_attempt_history(row.get("attempt_history")):
        return
    history = _canonical_attempt_history(correlation_id, event.escalation_history)
    if history:
        row["attempt_history"] = history


def _keep_stored_attempt_history(
    existing: dict[str, object], row: dict[str, object]
) -> None:
    """OMN-26623 AC9: a derived attempt history never replaces a stored one.

    The stored list may be the local delegate-skill terminal's own ladder or an
    earlier terminal's; without the column the upsert leaves it as it is. A
    derived list is known by its first attempt id. Two terminals of one run
    landing at the same moment can both find none stored; the ids are
    deterministic, so the worst case is the later rung list.
    """
    if is_derived_attempt_history(
        row.get("attempt_history"), row.get(CONFLICT_KEY)
    ) and _has_attempt_history(existing.get("attempt_history")):
        del row["attempt_history"]


def _is_blank(value: object) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _price_source_columns(
    db: DatabaseAdapter,
    row: Mapping[str, object],
    price: Mapping[str, object] | None,
) -> Mapping[str, object]:
    """The local file's two columns that name where the run's cost came from.

    A writer that names no source leaves the stored one beside the cost it priced, and
    clears it beside another cost, where it would name a wrong price. A cost that is
    another model's gives no saving, and the summary adds the stored savings up.
    """
    columns: Mapping[str, object] = {}
    if price is not None and price["price_source"]:
        columns, source = price, price["price_source"]
    else:
        cost = _as_decimal(row.get("cost_usd"))
        stored = db.query(TABLE, {CONFLICT_KEY: row[CONFLICT_KEY]})
        if cost and not (stored and _as_decimal(stored[0].get("cost_usd")) == cost):
            return {"price_source": None, "price_read_at": None}
        source = stored[0].get("price_source") if stored else None
    if source == OTHER_MODEL_ANSWERED:
        return {**columns, "cost_savings_usd": 0.0}
    return columns


def _stored_row(row: dict[str, object]) -> dict[str, object]:
    """The row as both writers store it: unpriced cost as NULL, secrets redacted."""
    return _redact_stored_text(_unpriced_cost_as_null(row))


def _unpriced_cost_as_null(row: dict[str, object]) -> dict[str, object]:
    """Store an unpriced call's cost as NULL, never as 0 (OMN-20717 AC2).

    A call is unpriced when its own measurement says so: cost_measurement_source
    is ``no_cost_model`` (no tier cost model priced it) and the cost it carries
    is zero. Every other row is returned unchanged, including a zero with any
    other source -- a free local model's measured zero stays zero. Applied at
    the one write to ``delegation_events``, after the preserve step, so a cost
    already stored as non-zero is never replaced by NULL. An unknown cost has no
    known saving either, so none is stored (OMN-26688 AC17). A harness
    run keeps its saving.
    """
    harness = _is_harness_tier(row.get("cost_tier_name"))
    if row.get("cost_measurement_source") == "no_cost_model" and _is_zero(
        row.get("cost_usd")
    ):
        row = {**row, "cost_usd": None}
        if not harness:
            row["cost_savings_usd"] = 0.0
            if priced_spend(row) is not None:
                # The readers take an empty cost in a free tier for $0. The unknown
                # call was one that a provider bills.
                row["cost_tier_type"] = EnumTierCostType.METERED.value
        return row
    return row if harness else _limited_saving(row)


def _is_harness_tier(tier: object) -> bool:
    """A run of the harness-delegate skill: it states its own cost of 0, and its cost and
    saving are stored as they were before OMN-26688 AC17 (OMN-21208)."""
    return tier == EnumDelegationBackendKind.HARNESS.value


def _limited_saving(row: dict[str, object]) -> dict[str, object]:
    """A saving is never larger than the comparison price minus the cost (OMN-26688 AC17).

    A row without a saving, a cost or a comparison price is returned unchanged: no
    column is added.
    """
    saving, limit = row.get("cost_savings_usd"), _price_minus_cost(row)
    if saving is None or limit is None or _as_decimal(saving) <= limit:
        return row
    return {**row, "cost_savings_usd": float(limit)}


def _price_minus_cost(row: Mapping[str, object]) -> Decimal | None:
    """The comparison price minus the cost, never below 0. None without one of them."""
    comparison, cost = row.get("premium_counterfactual"), row.get("cost_usd")
    if isinstance(comparison, str) and comparison:
        comparison = json.loads(comparison)
    if cost is None or not isinstance(comparison, Mapping):
        return None
    price = comparison.get("counterfactual_cost_usd")
    if price is None:
        return None
    return max(_as_decimal(price) - _as_decimal(cost), Decimal(0))


def _is_zero(value: object) -> bool:
    if value is None:
        return True
    if isinstance(value, bool):
        return not value
    if isinstance(value, int | float | Decimal):
        return value == 0
    if isinstance(value, str):
        try:
            return float(value) == 0.0
        except ValueError:
            return False
    return False
