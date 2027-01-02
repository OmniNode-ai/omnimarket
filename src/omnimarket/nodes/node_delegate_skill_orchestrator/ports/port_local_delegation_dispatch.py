# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""In-process local delegation dispatch (standalone CLI, no broker).

This is the default dispatch port used by ``HandlerDelegateSkill`` when no event
bus is wired — the ``onex delegate`` standalone CLI path on the local Mac. It is
NOT a transport port: it owns no HTTP/curl detail. Instead it composes the
canonical surfaces (OMN-13160):

  1. ROUTING AUTHORITY — ``resolve_delegation_backend`` resolves ``model_id`` +
     the COMPLETE ``endpoint_ref`` from the bifrost contract + installer overlay
     BEFORE the effect runs. No hand-rolled config loading lives here.
  2. CANONICAL EFFECT HANDLER — ``HandlerLlmDelegationCall`` executes exactly one
     LLM call. Its transport selects curl on ``local_macos_claude_hooks`` (the
     only LAN-safe transport on this Mac) and httpx elsewhere, and posts the
     resolved ``endpoint_ref`` VERBATIM (OMN-12815/OMN-13159).
  3. PROJECTION — the canonical ``HandlerProjectionDelegation`` materializes a
     ``delegation_events`` evidence row from the terminal event, run in-process
     against a projection target resolved from config (OMN-14015): the projection
     runtime binding overlay selects the backing store, defaulting to the local
     SQLite target when no overlay is configured (a truly bus-less CLI) and
     targeting the platform Postgres substrate when the overlay declares it. The
     deprecated DirectCurl port's bespoke sqlite write is replaced by the same
     canonical projection the bus runtime uses.

OMN-13849 — escalation loop on the bus-less path:
  * On a quality-gate FAIL the port re-dispatches to the next eligible tier,
    mirroring the bus orchestrator's proven loop
    (``handler_delegation_workflow.handle_gate_result`` :1343-1400 /
    ``_decide_escalation`` :748-811): resolve the current tier via
    ``tier_for_backend``, compute ``next_eligible_tier(current, excluded,
    task_type=...)`` off the closed-set task-class ``tier_order``, re-resolve the
    escalated backend, and retry — bounded by ``escalation_policy.max_escalations``
    from ``task_class_contracts.v1.yaml``. Cheapest-first initial tier and the
    closed-set ``tier_order`` semantics (no unlisted tiers) are preserved.
  * Every attempt's real metered cost (``result.actual_cost_usd``) is banked into
    the cumulative cost projected on the evidence row — a rejected metered tier's
    spend is never dropped (mirrors the bus ``_bank_attempt_spend``), and cost is
    never a hardcoded 0.0.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import multiprocessing
import queue
import sys
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from functools import partial
from pathlib import Path
from typing import Any, ClassVar, Literal, Protocol, TypedDict, cast
from uuid import UUID

from omnibase_core.enums.enum_delegation_content_verdict import (
    EnumDelegationContentVerdict,
)
from omnibase_core.enums.enum_delegation_operational_outcome import (
    EnumDelegationOperationalOutcome,
)
from omnibase_core.models.delegation.wire import (
    EnumDelegationOutputRefusalReason,
    EnumDelegationOutputShape,
    EnumDelegationTerminalFailureCause,
    EnumQualityContractMode,
    ModelDelegationContractEvidence,
    ModelDelegationDeliverableEvidence,
    ModelDelegationOutputRefusal,
    ModelDelegationProvenance,
    ModelDelegationRawResponse,
    ModelQualityGateInput,
)
from omnibase_infra.errors import ProtocolConfigurationError

from omnimarket.config import get_settings
from omnimarket.delegation.acceptance_directives import (
    acceptance_rule_names,
    compose_user_prompt_with_output_directives,
    render_acceptance_directives,
    state_prompt_for_task_class,
)
from omnimarket.delegation.deliverable_extraction import (
    EnumDeliverableExtractionRefusal,
    ModelDeliverableContract,
    canonical_deliverable_contract_sha256,
    extract_deliverable,
    final_answer_text,
    resolve_task_class_deliverable_contract,
)
from omnimarket.delegation.reasoning_preamble import (
    EnumReasoningBoundaryRule,
    has_leading_reasoning_trace,
    segment_reasoning_preamble,
    strip_leading_inline_reasoning,
)
from omnimarket.delegation.response_contract_conformance import (
    ResponseAmbiguityError,
    locate_schema_conforming_json,
    schema_violation_reasons,
)
from omnimarket.delegation.response_contract_instruction import (
    compose_system_prompt_with_response_contract,
    render_extraction_marker_instruction,
    render_response_contract_instruction,
)
from omnimarket.delegation.rubric.attempt_verdict import (
    apply_measured_rubric,
    record_attempt_rubric_verdict,
    rubric_check_error_verdict,
)
from omnimarket.delegation.structured_output import (
    provider_response_format_for_contract,
)
from omnimarket.enums.enum_chosen_model_failure import EnumChosenModelFailure
from omnimarket.enums.enum_delegation_acceptance import (
    EnumDelegationAcceptanceDecision,
    EnumDelegationAcceptanceReason,
)
from omnimarket.enums.enum_delegation_context_strategy import (
    EnumDelegationContextStrategy,
)
from omnimarket.enums.enum_delegation_end_of_ladder_reason import (
    EnumDelegationEndOfLadderReason,
)
from omnimarket.enums.enum_delegation_failure_class import EnumDelegationFailureClass
from omnimarket.enums.enum_probe_rung_credential import EnumProbeRungCredential
from omnimarket.enums.enum_requested_response_shape import EnumRequestedResponseShape
from omnimarket.enums.enum_usage_source import EnumUsageSource
from omnimarket.events.emit_effect_topic_publisher import EmitEffectTopicPublisher
from omnimarket.events.provider_quota import ModelProviderQuotaObserved
from omnimarket.handlers import (
    answer_parts,
    model_process,
    run_progress,
    task_context,
)
from omnimarket.handlers.delegation_first_choice import (
    first_choice_route,
    first_choice_routes,
    only_failed_local_models,
    selected_model_routes,
)
from omnimarket.handlers.delegation_model_scope import (
    ModelScopeRule,
    earlier_answers_skip_reason,
    is_free_model,
    model_scope_refusal,
    model_scope_skip_reason,
    read_model_scope,
)
from omnimarket.handlers.delegation_output_budget import (
    read_output_budget_setting,
    resolve_output_budget,
)
from omnimarket.handlers.delegation_paid_band import resolve_paid_from_size_band
from omnimarket.handlers.delegation_sampling_reader import (
    read_model_sampling_settings,
    read_sampling_settings,
)
from omnimarket.handlers.delegation_thinking_control import (
    SELF_SERVED_TIER,
    apply_class_sampling,
    thinking_is_off,
    thinking_spent_the_answer,
    with_thinking_off,
)
from omnimarket.handlers.handler_capability_start import (
    ProtocolCapabilityCellReader,
    read_capability_cells,
    resolve_capability_cell_reader,
)
from omnimarket.handlers.handler_size_band_measurement import measure_size_band
from omnimarket.handlers.judge_measured_counts import with_measured_counts
from omnimarket.handlers.local_snapshot_publisher import (
    LocalEvidenceNoRepublishPublisher as _LocalEvidenceNoRepublishPublisher,
)
from omnimarket.handlers.routing import routing_tiers_path as rtp
from omnimarket.handlers.routing.byok_model_discovery import (
    model_not_chosen_message,
)
from omnimarket.handlers.routing.byok_provider_backends import (
    ModelByokProviderBackend,
    byok_backend_max_retries,
    byok_backend_retry_wait_seconds,
    resolve_byok_backend_by_id,
)
from omnimarket.handlers.routing.customer_key_terminus import (
    CUSTOMER_PROVIDER_KEY_REJECTED_MESSAGE,
    EnumDelegationSurface,
    enforce_customer_key_terminus,
    is_customer_attributed,
)
from omnimarket.handlers.routing.delegation_backend_resolution import (
    ModelResolvedDelegationBackend,
    customer_may_run_backend,
    load_bifrost_backends,
    refuse_undeclared_local_model,
    resolve_declared_local_model,
    resolve_effective_max_tokens,
    resolve_timeout_seconds,
    with_backend_reasoning_effort,
)
from omnimarket.handlers.routing.delegation_backend_resolution import (
    resolve_delegation_backend as _resolve_delegation_backend_uncustomized,
)
from omnimarket.handlers.routing.hand_written_models import local_models_in_order
from omnimarket.handlers.routing.input_token_bound import (
    NoOutputRoomError,
    clamp_max_tokens,
)
from omnimarket.handlers.routing.local_byok_route import (
    LocalModelRecheck,
    has_no_chosen_model,
    is_registered_named_connection_route,
    local_model_tests_recorded,
    model_budget_backend,
    model_output_budget,
    next_chosen_model_byok_route,
    next_registered_byok_route,
    recheck_failed_local_models,
    registered_byok_routes,
    registered_byok_tier_name,
    registered_local_model_routes,
    resolve_pinned_byok_route,
    skipped_local_model_routes,
    substitute_any_registered_byok_route,
    substitute_local_byok_route,
    with_byok_model,
)
from omnimarket.handlers.routing.measured_correct_ceiling import (
    refuse_above_measured_correct_ceiling,
)
from omnimarket.handlers.routing.repeated_floor import (
    backend_refs_serving_model,
    second_model_confirms_floor,
)
from omnimarket.handlers.routing.spread_load_snapshot import (
    read_spread_load_snapshot,
)
from omnimarket.handlers.routing.vllm_input_token_meter import VllmTokenizeMeter
from omnimarket.handlers.tenant_mirror_requirement import require_tenant_mirrored
from omnimarket.inference import provider_quota_state
from omnimarket.inference.protocol_config import (
    apply_inference_protocol,
    resolve_inference_protocol_default_temperature,
)
from omnimarket.inference.provider_finish_reason import (
    EnumProviderFinishReason,
    is_truncated_by_output_budget,
)
from omnimarket.inference.provider_quota_observation import (
    EmitEffectQuotaObservationSink,
    ProtocolProviderQuotaObservationSink,
)
from omnimarket.inference.provider_quota_state import (
    HOST_UNREACHABLE_DISPOSITION,
    ModelProviderQuotaSnapshot,
    ProtocolProviderQuotaReader,
    quota_block_for_backend,
    quota_domain_for_endpoint,
    read_provider_quota_snapshot,
)
from omnimarket.inference.task_class_authority import (
    resolve_size_band_thresholds,
    resolve_task_class_execution_budget,
    resolve_task_class_execution_required,
    resolve_task_class_rung_floor_seconds,
    withheld_delegation_refusal,
)
from omnimarket.local_deployment.tenant_identity import (
    ensure_install_identity_mirrored,
    resolve_or_mint_local_deployment_tenant_id,
)
from omnimarket.models.delegation.delegation_attempt_lineage import (
    endpoint_host,
    stamp_attempt_lineage,
)

# The reducer (``delta``) returns the omnimarket wire result DTO (it carries the
# P1 deterministic-acceptance evidence fields not yet promoted to core), so the
# port annotates against that surface rather than the core re-export.
from omnimarket.models.delegation.delegation_caller_lane import (
    DELEGATION_CALLER_LANE_METADATA_KEY,
)
from omnimarket.models.delegation.delegation_failed_check_names import (
    failed_check_names,
)
from omnimarket.models.delegation.delegation_lineage import LINEAGE_KEYS
from omnimarket.models.delegation.delegation_ticket_id import (
    DELEGATION_TICKET_METADATA_KEY,
)
from omnimarket.models.delegation.local_credential_refusal import (
    EnumLocalCredentialRefusalReason,
)

# Import the canonical effect via its public package surface (not its internal
# models package) so this composition stays on the node boundary (OMN-13160).
from omnimarket.models.delegation.model_delegation_routing_overlay import (
    ModelDelegationRoutingOverlay,
)
from omnimarket.models.delegation.model_earlier_model_attempt import (
    ModelEarlierModelAttempt,
)
from omnimarket.models.delegation.model_escalation_transitions import (
    EnumEscalationCause,
    EnumMoveKind,
    EnumTransitionKind,
)
from omnimarket.models.delegation.model_handback_request import (
    load_handback_request,
)
from omnimarket.models.delegation.model_paid_rung_decision import (
    ModelPaidRungRequest,
)
from omnimarket.models.delegation.model_secret_request_refusal import (
    load_secret_request_refusal,
)
from omnimarket.models.delegation.model_shrink_retry import ModelShrinkRetryCaps
from omnimarket.models.delegation.model_shrink_retry_outcome import (
    EnumShrinkRetryResolution,
    ModelShrinkRetryOutcome,
    ModelShrinkUnitOutcome,
    ModelShrinkWholeCheck,
)
from omnimarket.models.delegation.model_size_band import EnumSizeBand
from omnimarket.models.delegation.model_transition_decision import (
    ModelTransitionDecision,
    ModelTransitionDecisionRequest,
)
from omnimarket.models.delegation.wire.model_answer_gate_request import (
    EnumAnswerGateKind,
    EnumIndependentJudgeVerdict,
    ModelAnswerGateRequest,
    ModelAnswerJudgeCall,
    ModelIndependentJudgeVerdict,
)
from omnimarket.models.delegation.wire.model_attempt_configuration import (
    ModelAttemptConfiguration,
)
from omnimarket.models.delegation.wire.model_attempt_rubric_verdict import (
    ModelAttemptRubricVerdict,
)
from omnimarket.models.delegation.wire.model_delegate_skill_response import (
    ladder_is_handed_back,
    resolve_end_of_ladder_reason,
)
from omnimarket.models.delegation.wire.model_named_test_run import ModelNamedTestRun
from omnimarket.models.delegation.wire.model_named_test_run_request import (
    ModelNamedTestRunRequest,
    ModelNamedTestRunResult,
    ModelNamedTestSpec,
)
from omnimarket.models.delegation.wire.model_probe_faults import ModelProbeFaults
from omnimarket.models.delegation.wire.model_probe_ladder import (
    PROBE_LADDER_SOURCE_SURFACES,
    ModelProbeLadder,
    probe_ladder_admitted,
)
from omnimarket.models.delegation.wire.model_probe_ladder_credentialed import (
    ModelProbeRungCredentialed,
)
from omnimarket.models.delegation.wire.model_quality_gate import (
    ModelQualityGateResult,
    ModelQualityRuleEvaluation,
)
from omnimarket.models.model_delegation_split_recombine import (
    EnumDelegationSizeBand,
    ModelDelegationSplitUnit,
)
from omnimarket.models.model_harness_backend_call import (
    ModelHarnessBackendCallRequest,
    ModelHarnessBackendCallResult,
)
from omnimarket.models.model_usage_call_event import ModelUsageCallEvent
from omnimarket.nodes.node_delegate_skill_orchestrator.container.container_chat_messages import (
    CHAT_MESSAGES,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.container.container_files_read import (
    FILES_READ,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.container.container_local_transport_cause import (
    LOCAL_TRANSPORT_CAUSE,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.container.container_terminal_evidence import (
    TERMINAL_EVIDENCE,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.container.container_terminal_topics import (
    TERMINAL_TOPICS,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.container.container_usage_projection_by_model_day import (
    USAGE_PROJECTION_BY_MODEL_DAY,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.dispatch_progress import (
    current_dispatch_progress,
    dispatch_stage,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_files_read import (
    file_tool_attempt_fields,
    file_tool_calls_summary,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_named_test_run import (
    HandlerNamedTestRun,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_shrink_retry import (
    HandlerShrinkRetry,
    unit_slice_text,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.thinking_budget import (
    bound_thinking_budget_to_answer_room,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.models.model_delegation_dispatch_progress import (
    ModelDelegationDispatchProgress,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.evidence_db_resolution import (
    resolve_local_delegation_evidence_db,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_harness_delegation_dispatch import (
    declares_harness,
    harness_call_request,
    terminal_from_result,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_routing_answer_judge import (
    routing_answer_judge,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_shrink_retry_caps import (
    resolve_task_class_shrink_caps,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.quality_gate_record_recorder import (
    build_quality_gate_record,
    publish_quality_gate_record,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.run_step_recorder import (
    ProtocolRunStepPublisher,
    RunStepRecorder,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.session_model import (
    current_session_model,
)

# OMN-13849: the SAME required-bar authority the bus orchestrator applies
# (``handler_delegation_workflow.handle_gate_result`` :1240-1253). The quality-gate
# reducer's ``result.passed`` is NOT the whole acceptance decision for a verifiable
# task class: the reducer returns ``passed=True`` for a code answer that clears the
# deterministic floor even at a graded score below the class ``required_bar`` (e.g.
# code_generation ~0.733 < 0.85). Acceptance = ``passed`` AND ``score >= required_bar``
# AND not a deterministic-floor rejection — resolved from the task-class contract.
# Canonical quality-gate reducer (OMN-13597): the SAME gate the bus path runs.
# ``delta`` is the pure reducer; ``resolve_task_class_dod_checks`` is the routing
# authority's public DoD resolver. Composing both here makes the local CLI path
# run the real gate instead of recording a hardcoded PASS — a refusal or empty
# answer now projects ``quality_gate_passed=false``.
from omnimarket.nodes.node_delegation_answer_gate_compute.handlers.handler_delegation_answer_gate import (
    HandlerDelegationAnswerGate,
    gate_as_quality_gate_result,
    resolve_answer_gate_kind,
)
from omnimarket.nodes.node_delegation_answer_gate_compute.handlers.judge_selection import (
    independent_judge_armed,
    render_judge_prompt,
    select_independent_judge,
)
from omnimarket.nodes.node_delegation_escalation_decision_compute.handlers.handler_escalation_decision import (
    HandlerEscalationDecision,
)
from omnimarket.nodes.node_delegation_orchestrator.container.container_customer_model_list import (
    CUSTOMER_MODEL_LIST,
)

# OMN-13849: the SAME required-bar authority the bus orchestrator applies
# (``handler_delegation_workflow.handle_gate_result`` :1240-1253). The quality-gate
# reducer's ``result.passed`` is NOT the whole acceptance decision for a verifiable
# task class: the reducer returns ``passed=True`` for a code answer that clears the
# deterministic floor even at a graded score below the class ``required_bar`` (e.g.
# code_generation ~0.733 < 0.85). Acceptance = ``passed`` AND ``score >= required_bar``
# AND not a deterministic-floor rejection — resolved from the task-class contract.
from omnimarket.nodes.node_delegation_orchestrator.quality_bar_authority import (
    RequiredBarAuthorityError,
    checks_in_force_under_response_contract,
    is_quality_accepted,
    resolve_required_bar_authority,
    with_executed_check_verdict,
    zero_refused_score_at_bar,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.handlers.acceptance_echo import (
    ECHO_ONLY_GATE_FAILURE_REASON,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.handlers.handler_quality_gate import (
    delta as evaluate_quality_gate,
)
from omnimarket.nodes.node_delegation_routing_reducer.handlers.handler_delegation_routing import (
    NO_HIGHER_TIER_REASON_TOKEN,
    backend_id_for_tier,
    credential_withheld_rung,
    describe_no_higher_tier_available,
    first_eligible_tier,
    is_free_tier,
    lead_backend_refs,
    measure_grounding_input_tokens,
    next_eligible_tier,
    quota_blocked_backend_refs,
    resolve_backend_grounding_budget,
    resolve_requested_shape_for_prompt,
    resolve_task_class_dod_checks,
    resolve_task_class_max_escalations,
    resolve_task_class_response_contract,
    resolve_task_class_tier_order,
    resolve_task_class_transitions,
    shipped_house_credential_refs,
    sibling_backend_available_in_tier,
    tier_for_backend,
    tier_max_retries,
)
from omnimarket.nodes.node_delegation_routing_reducer.handlers.handler_routing_intent import (
    member_for_named_rung,
)
from omnimarket.nodes.node_delegation_shrink_retry_compute.handlers.handler_shrink_retry_policy import (
    next_best_configuration,
)
from omnimarket.nodes.node_llm_delegation_call_effect import (
    HandlerLlmDelegationCall,
    ModelLlmDelegationCallObservation,
    ModelLlmDelegationCallRequest,
    ModelLlmDelegationCallResult,
    current_call_observer,
    current_local_model_entry,
    slot_receipt_fields,
)
from omnimarket.nodes.node_llm_delegation_call_effect.customer_reserved_slots import (
    is_self_hosted_endpoint,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_harness_delegation import (
    HandlerHarnessDelegation,
)
from omnimarket.nodes.node_projection_delegation.handlers.handler_projection_delegation import (
    HandlerProjectionDelegation,
)
from omnimarket.nodes.node_projection_delegation.handlers.handler_run_price_source import (
    HandlerRunPriceSource,
)
from omnimarket.nodes.node_projection_llm_cost.handlers.handler_projection_llm_cost import (
    HandlerProjectionLlmCost,
    ModelLlmCallCompletedEvent,
)
from omnimarket.nodes.node_projection_tenant_credentials.handlers.handler_tenant_credentials_store import (
    apply_credential_last_used,
)
from omnimarket.nodes.node_projection_usage_by_model_day.handlers.handler_usage_by_model_day_store import (
    apply_usage_call,
)
from omnimarket.pricing import (
    ModelBaselineSavings,
    compute_baseline_savings,
    resolve_baseline_model,
)
from omnimarket.projection.protocol_database import DatabaseAdapter
from omnimarket.projection.sqlite_database import SqliteDatabaseAdapter
from omnimarket.projection.sqlite_metering_summary import (
    InProcessMeteringRefreshPublisher,
    ProtocolMeteringRefreshPublisher,
    refresh_metering_after_terminal,
)
from omnimarket.projection.tenant_isolation import (
    TenantContextMissingError,
)
from omnimarket.protocols.protocol_input_token_meter import ProtocolInputTokenMeter
from omnimarket.routing.roi_overlay import (
    ModelRoutingRoiOverlay,
    resolve_roi_overlay,
)


class _HarnessHandler(Protocol):
    """The harness handler the in-process port hands a ``kind: harness`` pin to (OMN-27099)."""

    async def handle(
        self, request: ModelHarnessBackendCallRequest
    ) -> ModelHarnessBackendCallResult: ...


class _ByokRoutingKwargs(TypedDict, total=False):
    byok_backends: tuple[ModelResolvedDelegationBackend, ...]


logger = logging.getLogger(__name__)


_RESERVED_PROVIDER_REQUEST_KEYS = frozenset(
    # OMN-15482: ``response_format`` joins the reserved set. It is now a
    # first-class caller-supplied wire parameter threaded from
    # ``ModelDelegateSkillRequest.response_format``; letting an inference
    # profile also write it through ``provider_request_options`` would create a
    # second, silently-winning path to the same key. No shipped profile sets it
    # today, so this is a fail-loud ratchet, not a behavior change.
    {"model", "messages", "max_tokens", "temperature", "response_format"}
)

# OMN-15482: the effect model's OWN declared temperature default, read off the
# model rather than restated as a literal here. ``LocalDelegationDispatchPort``
# previously omitted ``temperature`` entirely and inherited this value; a
# caller that supplies no temperature must keep getting exactly it, and a change
# to the model's default must move both together rather than silently diverging.
_DEFAULT_CALL_TEMPERATURE: float = float(
    cast(float, ModelLlmDelegationCallRequest.model_fields["temperature"].default)
)

# Task-type system prompts carried forward from the deprecated DirectCurl port so
# the local CLI delegation keeps producing the same on-task system framing.
_TASK_TYPE_SYSTEM_PROMPTS: dict[str, str] = {
    "test": "You are an expert test engineer. Write comprehensive, well-structured tests.",
    "document": "You are a technical writer. Write clear, accurate documentation.",
    # OMN-21088: answer at the length the question needs; reasoning, sources
    # and tradeoffs are asked for by the class directives only when the prompt
    # asks for them.
    "research": "You are a senior software engineer. Answer the question directly, at the length the question needs.",
    "code_generation": "You are an expert software engineer. Write clean, production-quality code.",
    "code_review": "You are a code review assistant. Identify bugs, style violations, and architectural issues in the provided code. Be specific and actionable.",
    "refactor": "You are an expert software engineer specializing in refactoring. Improve code quality while preserving behavior.",
    "reasoning": "You are an expert analyst. Work the problem out and give the conclusion.",
    "review": "You are a senior code reviewer. Provide thorough, actionable feedback.",
}

_DELEGATION_EVENTS_TABLE = "delegation_events"

# OMN-13849: the escalation budget the local path uses when the task class declares
# no ``escalation_policy.max_escalations``. Mirrors the bus orchestrator's
# ``handle_gate_result`` default (``max_escalation_attempts=2``) so a task class
# without a contract-declared budget still escalates the same bounded number of
# times on both paths.
#: OMN-23413: how many unselected responders one lookup may pass over.
_MAX_UNSELECTED_SKIPS = 32
_DEFAULT_MAX_ESCALATIONS = 2

# OMN-20844: the ``terminal_failure_reason`` values a quality-refused ladder
# stops with, spelled as the bus orchestrator spells them
# (``handler_escalation_decision`` and ``handler_delegation_workflow``), so a
# receipt from either path keys the same way.
_MAX_ESCALATION_ATTEMPTS_REACHED_REASON = "max_escalation_attempts_reached"
_NO_RUNG_CAN_SATISFY_REASON = "quality_veto_no_rung_can_satisfy"
_ESCALATION_DECIDER = HandlerEscalationDecision()
_RUN_PRICE_SOURCE = HandlerRunPriceSource()

# OMN-13943: failure classes that must NOT trigger an up-tier escalation retry.
# Mirrors the bus orchestrator's ``_should_escalate_inference_error`` posture
# (retry unless PROVEN non-retryable) but classifies on the effect result's typed
# ``failure_class`` instead of raw error text, since the bus-less local port has
# that structured field available. PROVIDER_AUTH_FAILED is excluded because
# re-issuing the same prompt will not turn a bad credential into a good one on
# the SAME backend, and silently escalating past an auth failure would mask a
# real credential-config bug as a transient one. INVALID_JSON is excluded
# because a structurally malformed response is a provider/contract defect, not a
# transient condition a retry on a different tier is likely to fix. Every other
# class — RATE_LIMITED, TIMEOUT, MODEL_UNAVAILABLE, CONTEXT_TOO_LARGE,
# PRICING_UNKNOWN, UNKNOWN — is retryable, matching the bus's default-retry
# posture. This is exactly the classification OMN-13943 requires: a GLM 429
# (RATE_LIMITED) must fall through to the next tier instead of terminating.
_NON_RETRYABLE_TRANSPORT_FAILURE_CLASSES: frozenset[EnumDelegationFailureClass] = (
    frozenset(
        {
            EnumDelegationFailureClass.PROVIDER_AUTH_FAILED,
            # OMN-18696: a declared credential with no resolvable value. Excluded
            # on the same reasoning as PROVIDER_AUTH_FAILED and one step
            # stronger: no call was made at all, so there is not even a
            # transient provider condition for a retry to outlast. Escalating
            # past it would climb the whole ladder and then report a generic
            # failure, hiding a one-line configuration fix behind an apparent
            # capacity problem.
            EnumDelegationFailureClass.PROVIDER_CREDENTIAL_MISSING,
            EnumDelegationFailureClass.INVALID_JSON,
            # OMN-26620 Amendment 23 (AC117): a 403 that names no bad key is now
            # PROVIDER_ACCOUNT_REFUSED rather than PROVIDER_AUTH_FAILED. It keeps
            # the stop a 403 always had: asking another rung cannot change what
            # the provider said about this account, and climbing past it would
            # run a customer's task on a credential that is not theirs.
            EnumDelegationFailureClass.PROVIDER_ACCOUNT_REFUSED,
        }
    )
)


def _declared_required_bar(task_type: str) -> float | None:
    """The task class's declared bar, or ``None`` when it declares none.

    ``_is_quality_accepted`` already treats an unresolvable bar as "the reducer
    verdict is the authority"; this reports the same fact on the receipt rather
    than printing a number the contract never declared (OMN-18379).
    """
    try:
        return resolve_required_bar_authority(task_type=task_type).required_bar
    except RequiredBarAuthorityError:
        return None


def _with_executed_check_verdict(
    task_type: str,
    gate_result: ModelQualityGateResult,
    declared_deterministic: tuple[str, ...],
) -> ModelQualityGateResult:
    """Refuse an untested code pass as the bus path does (OMN-21077)."""
    try:
        authority = resolve_required_bar_authority(task_type=task_type)
    except RequiredBarAuthorityError:
        return gate_result
    return with_executed_check_verdict(
        gate_result, authority, declared_deterministic=declared_deterministic
    )


def _with_refused_score_zeroed(
    task_type: str,
    gate_result: ModelQualityGateResult,
    *,
    accepted: bool,
) -> ModelQualityGateResult:
    """Keep a refused score below the bar, as the bus path does (OMN-19016)."""
    try:
        authority = resolve_required_bar_authority(task_type=task_type)
    except RequiredBarAuthorityError:
        return gate_result
    return zero_refused_score_at_bar(gate_result, authority, accepted=accepted)


def _acceptance_by_executed_tests(task_type: str) -> bool:
    """Whether ``task_type`` is a code class judged by executed tests (OMN-21077)."""
    try:
        authority = resolve_required_bar_authority(task_type=task_type)
    except RequiredBarAuthorityError:
        return False
    return authority.acceptance_by_executed_tests


def _declared_checks_in_force(
    task_type: str, prompt: str, *, response_contract_governed: bool
) -> tuple[str, ...]:
    """The class's deterministic checks a decision is judged against (OMN-26656)."""
    class_checks = resolve_task_class_dod_checks(task_type, prompt=prompt)[0]
    try:
        authority = resolve_required_bar_authority(task_type=task_type)
    except RequiredBarAuthorityError:
        return () if response_contract_governed else class_checks
    return checks_in_force_under_response_contract(
        class_checks, authority, response_contract_governed=response_contract_governed
    )


def _named_blocking_vetoes(
    rule_evaluations: tuple[ModelQualityRuleEvaluation, ...],
) -> str:
    """Render every blocking rule that failed, with its own failure text.

    Empty when no rule evaluation can be pointed at — a caller must then report
    the refusal without naming a decider rather than inventing one.
    """
    return "; ".join(
        f"{evaluation.rule}: {evaluation.detail}"
        if evaluation.detail
        else evaluation.rule
        for evaluation in rule_evaluations
        if not evaluation.passed and evaluation.enforcement == "blocking"
    )


def derive_attempt_acceptance(
    *,
    quality_passed: bool,
    pre_filter_rejected: bool,
    gate_passed: bool,
    judge_unavailable_floor: bool = False,
    quality_score: float,
    required_bar: float | None,
    rule_evaluations: tuple[ModelQualityRuleEvaluation, ...],
    no_rung_can_satisfy: bool = False,
    rubric_verdict: ModelAttemptRubricVerdict | None = None,
) -> tuple[EnumDelegationAcceptanceDecision, EnumDelegationAcceptanceReason, str]:
    """Derive the typed accept/climb verdict and a reason that names the decider.

    OMN-18379. This path recorded a BINARY reason — ``quality_bar_met`` when the
    attempt was accepted and ``score_below_required_bar`` for every refusal,
    whatever the score. Run ``43d269f5`` (``document`` class, 2026-09-14) was
    therefore refused three times with ``score_below_required_bar`` at
    ``quality_score: 0.9`` against a declared bar of ``0.8`` — a label that
    contradicts its own printed numbers, and one that sent the operator looking
    for a weak model when the real decider was the blocking rule ``accurate``
    firing on a word inside a leaked reasoning scratchpad.

    The bus orchestrator already had the three-way split (OMN-15464, typed in
    OMN-16932). This brings the bus-less local path to parity and goes one step
    further: when the refusal is attributable to named blocking rules, the
    reason IS ``heuristic_veto`` and the detail names each rule with its own
    failure text, which for a phrase-scanning rule carries the matched phrase
    and its offset.

    Precedence matches the acceptance expression the bus path evaluates: the
    deterministic floor short-circuits, then the acceptance criteria, then the
    numeric bar.

    Args:
        required_bar: The task class's declared bar, or ``None`` when the class
            declares none. ``None`` is reported as ``required_bar=undeclared``
            rather than substituted with a number, because a bar nobody
            declared cannot be the thing that decided.
        no_rung_can_satisfy: The gate's own verdict that the veto is a
            deterministic function of the response's shape (OMN-19016). The
            decision is then ``TERMINATE`` rather than ``CLIMB``: the ladder
            stops here, and the record says it stopped instead of leaving the
            reader to infer it from the absence of a further attempt.

    Returns:
        ``(decision, reason, detail)``. ``detail`` is human-readable and always
        states the score and the bar, so no consumer has to infer the
        comparison from the label.
    """
    if required_bar is None:
        detail = (
            f"actual_score={quality_score:.3f} required_bar=undeclared "
            f"score_vs_bar=no_bar_declared"
        )
    else:
        detail = (
            f"actual_score={quality_score:.3f} required_bar={required_bar:.3f} "
            f"score_vs_bar="
            f"{'below_bar' if quality_score < required_bar else 'at_or_above_bar'}"
        )
    if rubric_verdict is not None and rubric_verdict.outcome == "UNDETERMINED":
        # OMN-26705: an undetermined rubric is said, never folded into a pass.
        undetermined = ",".join(rubric_verdict.undetermined_criteria) or "none_named"
        detail = f"{detail} rubric=UNDETERMINED undetermined_criteria={undetermined}"
    if quality_passed:
        # OMN-26705: accepted with a score under its declared bar (a code class
        # decided by executed checks) is not "the bar was met".
        below_bar = required_bar is not None and quality_score < required_bar
        return (
            EnumDelegationAcceptanceDecision.ACCEPT,
            EnumDelegationAcceptanceReason.EXECUTED_CHECKS_PASSED
            if below_bar
            else EnumDelegationAcceptanceReason.QUALITY_BAR_MET,
            detail,
        )
    named_vetoes = _named_blocking_vetoes(rule_evaluations)
    if pre_filter_rejected:
        # OMN-18278: name the decider here too. The reason CLASS was already
        # honest, but the detail was score-shaped and nothing else -- a
        # truncation refusal printed `actual_score=0.000 required_bar=0.800
        # score_vs_bar=below_bar`, which reads as "the model was weak" when the
        # real fact is that the provider cut the response off mid-generation.
        # That is the same misdirection OMN-18379 removed from the branch below;
        # it survived on this one because the floor short-circuits ahead of it.
        return (
            EnumDelegationAcceptanceDecision.CLIMB,
            EnumDelegationAcceptanceReason.DETERMINISTIC_FLOOR_FAILED,
            f"{detail} vetoed_by={named_vetoes}" if named_vetoes else detail,
        )
    if not gate_passed:
        if named_vetoes:
            # OMN-19016: the same veto, and the decision the ladder can act on.
            # A shape veto is satisfied by no rung, so the honest decision is
            # TERMINATE and the detail says which rule made further climbing
            # futile — the ladder is not abandoning a rung that might have
            # answered, it is declining to buy the same answer again.
            decision = (
                EnumDelegationAcceptanceDecision.TERMINATE
                if no_rung_can_satisfy
                else EnumDelegationAcceptanceDecision.CLIMB
            )
            futility = (
                " no_rung_can_satisfy=true (shape veto: a costlier rung returns "
                "the same shape)"
                if no_rung_can_satisfy
                else ""
            )
            return (
                decision,
                EnumDelegationAcceptanceReason.HEURISTIC_VETO,
                f"{detail} vetoed_by={named_vetoes}{futility}",
            )
        # The gate refused and named no blocking rule. That is a real answer,
        # not a reason to invent one: say the criteria failed and leave the
        # veto label for the case where a rule can actually be pointed at.
        return (
            EnumDelegationAcceptanceDecision.CLIMB,
            EnumDelegationAcceptanceReason.ACCEPTANCE_CRITERIA_FAILED,
            detail,
        )
    if judge_unavailable_floor:
        # Unreachable while ``quality_passed`` is the caller's own verdict over
        # the same booleans, but stated so precedence is readable here.
        return (
            EnumDelegationAcceptanceDecision.ACCEPT,
            EnumDelegationAcceptanceReason.JUDGE_UNAVAILABLE_DETERMINISTIC_FLOOR,
            detail,
        )
    return (
        EnumDelegationAcceptanceDecision.CLIMB,
        EnumDelegationAcceptanceReason.SCORE_BELOW_REQUIRED_BAR,
        detail,
    )


PINNED_BACKEND_FAILED_REASON = "pinned_backend_failed"


def _pinned_failure_fields(
    pinned_backend_id: str | None, message: str
) -> dict[str, object]:
    """Typed terminal fields for a pinned run that failed on its pin (OMN-20844).

    Empty for an unpinned run. For a pinned one the terminal names
    ``pinned_backend_failed`` and the pin, so a caller reads why the run ended
    on the pinned backend instead of moving to another.
    """
    if pinned_backend_id is None:
        return {}
    return {
        "terminal_failure_reason": PINNED_BACKEND_FAILED_REASON,
        "error_message": (
            f"{PINNED_BACKEND_FAILED_REASON}: the run is pinned to backend "
            f"'{pinned_backend_id}' and does not move to another backend: {message}"
        ),
    }


def _settle_final_rung_as_terminate(attempts: list[dict[str, object]]) -> None:
    """Record the rung the ladder ended on as TERMINATE, not CLIMB (OMN-18978).

    Every rung is recorded when it is judged, before anyone knows whether a
    higher tier exists to climb to. A rung refused at the top of the ladder, or
    after the escalation budget is spent, then reads ``climb`` on a run that
    ended on it: a decision to move on that no rung carried out. Called only on
    the paths that return a terminal, so the last recorded rung is the one the
    run ended on. The reason is left as recorded; only the decision changes.
    """
    if (
        attempts
        and attempts[-1].get("acceptance_decision")
        == EnumDelegationAcceptanceDecision.CLIMB.value
    ):
        attempts[-1]["acceptance_decision"] = (
            EnumDelegationAcceptanceDecision.TERMINATE.value
        )


def _terminal_artifact(
    best_content: str, last_result: ModelLlmDelegationCallResult
) -> str:
    """The artifact a FAILED terminal hands back, never a truncated fragment.

    ``best_content`` is the highest-scoring non-empty draft across every attempt
    (OMN-14220), so a false-rejected but correct earlier authorship survives
    escalation. When no attempt produced one, the last attempt's own text is the
    only candidate left — unless the provider said it cut that text off at the
    output-token budget (OMN-18278), in which case there is no artifact and the
    honest answer is the empty one. A caller can tell the difference from the
    failure reasons, which name the truncation.
    """
    if best_content:
        return best_content
    if is_truncated_by_output_budget(last_result.finish_reason):
        return ""
    return last_result.content or ""


def _response_contract_evidence_for_attempt(
    *,
    response_contract: dict[str, object] | None,
    deliverable_contract: ModelDeliverableContract,
    outbound_system_prompt: str | None,
    validated: bool,
    raw_response: ModelDelegationRawResponse | None,
) -> ModelDelegationContractEvidence | None:
    """Record the response contract this attempt conveyed and graded (OMN-19201).

    The bus path builds this in ``handler_inference_intent`` from the payload
    it sent and stamps ``validated`` from the gate. The local port never did,
    so a customer-local ``onex delegate --response-contract`` run that the gate
    ACCEPTED at 1.0 reached the CLI without it, the CLI correctly refused a
    completed terminal missing evidence its request demanded, and the run
    exited 1 with none of its three files written.

    Same predicate as ``compose_system_prompt_with_response_contract``: an
    instruction exists for a caller schema or for a text output shape, and the
    evidence exists exactly when an instruction does. ``conveyed`` is observed
    against the system prompt handed to the effect, which it sends verbatim as
    ``messages[0].content`` -- after inference-protocol shaping, so a shaping
    step that dropped the instruction reads as not conveyed. ``validated`` is
    this attempt's gate verdict, never a constant.
    """
    output_shape = deliverable_contract.output_shape
    if response_contract is None and output_shape not in {
        EnumDelegationOutputShape.MARKDOWN,
        EnumDelegationOutputShape.PLAIN_TEXT,
    }:
        return None
    instruction = render_response_contract_instruction(
        response_contract,
        output_shape=output_shape.value,
        render_start_marker=deliverable_contract.render_start_marker,
    )
    return ModelDelegationContractEvidence(
        conveyed=instruction in (outbound_system_prompt or ""),
        validated=validated,
        output_shape=output_shape,
        contract_sha256=canonical_deliverable_contract_sha256(deliverable_contract),
        channel="messages[0].content",
        raw_response=raw_response,
    )


def _attempt_provider_id(endpoint_ref: str) -> str | None:
    """The quota domain an attempt's endpoint belongs to (OMN-20154); never raises."""
    try:
        return quota_domain_for_endpoint(endpoint_ref)
    except Exception:
        return None


def _route_candidates(task_type: str, excluded_tiers: set[str]) -> tuple[str, ...]:
    """The tiers still open to this run, in the task class's declared order.

    Shown on the routing step (OMN-19987). It never decides anything, so a
    ladder that cannot be read is reported as no candidates, not as an error.
    """
    try:
        ladder = resolve_task_class_tier_order(task_type)
    except Exception:
        logger.warning("tier order unreadable for task_type=%s", task_type)
        return ()
    return tuple(tier for tier in ladder if tier not in excluded_tiers)


def _record_run_step_calls(
    recorder: RunStepRecorder | None,
    backend: ModelResolvedDelegationBackend,
    result: ModelLlmDelegationCallResult,
    started_at: datetime,
    duration_ms: int,
    *,
    record_final_call: bool = True,
) -> None:
    """Keep every completed provider call before entering the quality gate."""
    if recorder is None:
        return
    for earlier in result.earlier_model_attempts:
        recorder.provider_call(
            started_at=started_at,
            duration_ms=earlier.duration_ms,
            backend_id=backend.backend_id,
            model_id=earlier.model_id,
            failure_cause=earlier.failure_class.value,
            reason=earlier.error_message,
        )
    if not record_final_call:
        return
    progress = current_dispatch_progress.get()
    model_id = result.served_model_id
    if model_id is None and progress is not None and progress.in_flight_calls:
        model_id = progress.in_flight_calls[-1].model_id
    if model_id is None and not result.earlier_model_attempts:
        model_id = backend.model_id
    recorder.provider_call(
        started_at=started_at,
        duration_ms=duration_ms,
        backend_id=backend.backend_id,
        model_id=model_id,
        failure_cause=(
            None
            if result.success
            else (
                result.failure_class.value
                if result.failure_class is not None
                else "provider_call_failed"
            )
        ),
        reason=result.error_message or file_tool_calls_summary(result),
    )


def _is_local_ladder_rung(backend_id: str) -> bool:
    """Whether ``backend_id`` is a rung of the routing ladder's local tier."""
    return tier_for_backend(backend_id) == "local"


def _may_not_get(
    route: ModelResolvedDelegationBackend, rule: ModelScopeRule | None
) -> str | None:
    """Why ``route`` gets nothing of this task: the person's rule, or the answers before
    it (OMN-26620). ``None`` when it may get it.
    """
    return model_scope_skip_reason(
        route, rule, is_local_rung=_is_local_ladder_rung
    ) or earlier_answers_skip_reason(
        route, task_context.given(), is_local_rung=_is_local_ladder_rung
    )


def _routing_tier_name(backend: ModelResolvedDelegationBackend) -> str:
    """Return the routing-authority tier name for ``backend`` (OMN-15803).

    ``ModelResolvedDelegationBackend.tier`` is populated from the bifrost
    contract's own descriptive ``tier:`` field (e.g. ``cloud-gemini-2-5-flash``
    declares ``tier: frontier_api`` in ``bifrost_delegation.yaml``) — a
    DIFFERENT vocabulary than the routing_tiers.yaml ``tier_order`` names
    (``local``/``cheap_cloud``/``claude``) the task-class contract declares.
    Every attempts[]/log/wire-metadata surface must report the ROUTING tier —
    the tier_order member actually walked — never the raw bifrost label, which
    is not even guaranteed to be a member of the task class's declared
    ``tier_order``. Reading ``backend.tier`` directly produced a receipt
    showing ``tier="frontier_api"`` even though the resolver had correctly
    walked ``cheap_cloud -> claude``, and fed the same wrong label into
    ``ModelLlmDelegationCallRequest.model_tier``, which
    ``handler_llm_delegation_call._get_tier_price_per_1m`` /
    ``_FALLBACK_PRICE_PER_1M`` key on routing_tiers.yaml vocabulary — silently
    mispricing the call. ``tier_for_backend`` is the single parsing path
    (``handler_delegation_routing``); the bifrost field is the fallback ONLY
    for a backend not declared in routing_tiers.yaml at all (should not occur
    for a resolved backend).
    """
    # A probe ladder's rung names its own tier and no routing config declares it, so the
    # lookup would only load the host's composed config for a backend it cannot hold.
    if _ACTIVE_PROBE_LADDER.get() is not None:
        return backend.tier
    return tier_for_backend(backend.backend_id) or backend.tier


def local_quality_cause(
    *,
    no_rung_can_satisfy: bool,
    fail_category: str | None,
    policy_refusal: bool = False,
) -> EnumEscalationCause:
    """Classify a refused answer on the local port (OMN-21213).

    ``no_rung_can_satisfy`` includes the repeated deterministic-floor failure,
    which the lists declare as the terminal ``quality_veto``. A rung's refusal
    of a secret or exfiltration request on policy grounds is its own cause,
    ``policy_refusal`` (OMN-23216), which the lists declare terminal.
    """
    if policy_refusal:
        return EnumEscalationCause.POLICY_REFUSAL
    if no_rung_can_satisfy:
        return EnumEscalationCause.QUALITY_VETO
    if fail_category == "rubric_failed":
        return EnumEscalationCause.RUBRIC_FAILED
    return EnumEscalationCause.QUALITY_GATE_REFUSED


def _moved(
    decision: ModelTransitionDecision, move_kind: EnumMoveKind
) -> ModelTransitionDecision:
    """``decision`` with the kind of move the port actually took."""
    return decision.model_copy(update={"move_kind": move_kind})


def _record_transition(
    attempt: dict[str, object], decision: ModelTransitionDecision
) -> None:
    """Record what the run did after ``attempt``, and the cause that decided it.

    ``transition`` is the typed form for the in-process result. The wire
    attempt record a released consumer reads has no such field yet, so the same
    fact is appended to ``acceptance_detail`` as
    ``transition=<kind>:<cause>[:<move_kind>]``, which reaches the evidence row.
    """
    attempt["transition"] = {
        "kind": decision.kind.value,
        "cause": decision.cause.value,
        "move_kind": (
            decision.move_kind.value if decision.move_kind is not None else None
        ),
    }
    stamp = f"transition={decision.kind.value}:{decision.cause.value}"
    if decision.move_kind is not None:
        stamp = f"{stamp}:{decision.move_kind.value}"
    detail = str(attempt.get("acceptance_detail") or "")
    attempt["acceptance_detail"] = f"{detail} {stamp}".strip()


def _record_endpoint_source(
    attempt: dict[str, object], backend: ModelResolvedDelegationBackend
) -> None:
    """Name on ``attempt`` which declaration supplied the endpoint it called.

    Stamped into ``acceptance_detail`` as ``endpoint_source=<name>``, as
    :func:`_record_transition` does: the released consumer refuses a key it
    does not know, and accepts ``endpoint_source`` only once its pin moves.
    """
    if backend.endpoint_source:
        detail = str(attempt.get("acceptance_detail") or "")
        stamp = f"endpoint_source={backend.endpoint_source}"
        attempt["acceptance_detail"] = f"{detail} {stamp}".strip()


def _local_rung_attempt(
    backend: ModelResolvedDelegationBackend,
    result: ModelLlmDelegationCallResult,
    failure_class: EnumDelegationFailureClass | None,
    failure_message: str,
    *,
    configuration: object,
    size_band: object,
) -> dict[str, object]:
    """The attempt record of a local model whose call failed (OMN-21211)."""
    record: dict[str, object] = {
        "tier": _routing_tier_name(backend),
        "backend_id": backend.backend_id,
        "model_id": backend.model_id,
        "substituted_from_backend_id": backend.substituted_from_backend_id,
        "quality_gate_passed": False,
        "quality_score": None,
        "cost_usd": float(result.actual_cost_usd),
        "usage_source": result.cost_usage_source.value,
        "failure_class": failure_class.value if failure_class is not None else None,
        "provider_id": _attempt_provider_id(backend.endpoint_ref),
        "host": endpoint_host(backend.endpoint_ref),
        "configuration": configuration,
        "size_band": size_band,
        "duration_ms": result.latency_ms,
        "http_status": result.http_status,
        "provider_code": result.provider_code,
        "error_message": failure_message,
        "acceptance_decision": EnumDelegationAcceptanceDecision.CLIMB.value,
        "acceptance_reason": EnumDelegationAcceptanceReason.PROVIDER_CALL_FAILED.value,
        # OMN-22474: the key this call ran on; the handler keeps a customer key only.
        "secret_ref": result.secret_ref,
        # OMN-27099: the key slots tried, by name (never a value).
        **slot_receipt_fields(backend.credential_refs, result),
    }
    _record_endpoint_source(record, backend)
    return record


def _is_retryable_transport_failure(
    failure_class: EnumDelegationFailureClass | None,
) -> bool:
    """Return whether a transport/timeout failure should trigger up-tier escalation.

    ``None`` (a failure result carrying no typed classification) is treated as
    retryable, matching the bus's default-retry posture of escalating unless the
    failure is PROVEN non-retryable.
    """
    return failure_class not in _NON_RETRYABLE_TRANSPORT_FAILURE_CLASSES


# OMN-20157: typed provider refusals about the ACCOUNT or the MODEL. The
# provider answered, so re-asking the same backend cannot change the answer, and
# none of them is ever retried there. On a customer's own BYOK route there is no
# house fallback (INV-068, OMN-17082), so each one terminalises at once with the
# provider's message. On a house route it may still move to the next responder
# (INV-063), which is what MODEL_UNAVAILABLE, the class both used to fall into,
# already did.
_TYPED_ACCOUNT_OR_MODEL_REFUSALS: frozenset[EnumDelegationFailureClass] = frozenset(
    {
        EnumDelegationFailureClass.PROVIDER_BILLING,
        EnumDelegationFailureClass.PROVIDER_ACCOUNT_REFUSED,
        EnumDelegationFailureClass.PROVIDER_MODEL_NOT_FOUND,
    }
)


def _is_customer_byok_route(backend: ModelResolvedDelegationBackend) -> bool:
    """Whether ``backend`` is a customer's own BYOK route (OMN-20157).

    Keyed on the catalogue ``backend_id`` the local substitution stamps
    (``byok-gemini``, ``byok-openrouter``, ...), the same key the bus path's
    retry budget is read by.
    """
    return resolve_byok_backend_by_id(
        backend.backend_id
    ) is not None or is_registered_named_connection_route(backend)


# OMN-13597: hard ceiling buffer (seconds) added to the contract-resolved
# per-backend transport timeout when bounding the blocking effect call. Covers
# the synchronous health probe that precedes the LLM POST so a stalled connect
# can never hang the local CLI past ``transport_timeout + buffer``.
_DISPATCH_TIMEOUT_BUFFER_SECONDS = 10.0
# OMN-17427: the clock the ladder spends its run budget against. A module
# attribute so a test can drive a 300 s timeout without waiting 300 s.
_ladder_clock = time.monotonic
# OMN-17427: a rung budget under this many seconds is not used to bound the call.
_MIN_RUNG_SECONDS = 1.0
_EFFECT_PROCESS_POLL_INTERVAL_SECONDS = 0.05
_EFFECT_PROCESS_TERMINATE_GRACE_SECONDS = 1.0
# OMN-21214: an attempt with less usable time than this before its rung's
# cutoff is not sent. OMN-21310: the ladder checks this before the attempt and
# names the rung under ``skipped_rungs`` rather than recording an attempt.
_MIN_ATTEMPT_SECONDS = 1.0

# OMN-14883: the effect child's INTERPRETER BOOT is bounded separately from the
# endpoint's transport budget above.
#
# A ``spawn`` child (OMN-13842 — mandatory on macOS, where ``fork`` after the
# objc runtime is live aborts the child) is a fresh interpreter: before it can
# call the pickled effect handler it must re-import that handler's module and the
# whole transitive package tree behind it. Measured cost of that import alone:
# ~18s on macOS and ~80s on the .201 gate-runner container (user CPU ~7.9s on
# both — the delta is pure I/O off the container's ``/data`` mount). None of it
# touches the endpoint.
#
# Charging that boot to ``timeout_seconds + _DISPATCH_TIMEOUT_BUFFER_SECONDS``
# (as small as 10.5s for a backend declaring ``timeout_ms: 500``) killed healthy
# children mid-import and projected a canonical TIMEOUT with
# ``endpoint_healthy=False`` — a verdict on an endpoint that was never contacted.
# The boot budget below therefore exists ONLY to bound a wedged interpreter; it
# is never an endpoint verdict, and a boot overrun raises an infrastructure
# RuntimeError rather than the TimeoutError the caller projects as a transport
# failure.
#
# The budget is derived from a MEASURED in-run calibration rather than a constant
# sized for one host: every child that reaches readiness reports how long its own
# boot took, and subsequent children on the same host scale their budget off that
# observation. The ceiling applies only until the first observation lands (and as
# an absolute hang guard thereafter); the floor keeps one fast, warm-cache sample
# from arming a budget the next cold boot blows.
_EFFECT_CHILD_BOOT_CEILING_SECONDS = 300.0
_EFFECT_CHILD_BOOT_FLOOR_SECONDS = 30.0
_EFFECT_CHILD_BOOT_SAFETY_FACTOR = 4.0

# Slowest child boot observed in THIS process, in seconds. ``None`` until the
# first child reports readiness.
_observed_child_boot_seconds: float | None = None

type _NamedTestRunner = Callable[[ModelNamedTestRunRequest], ModelNamedTestRunResult]
type _AnswerJudge = Callable[[ModelAnswerJudgeCall], ModelIndependentJudgeVerdict]
type _AsyncAnswerJudge = Callable[
    [ModelAnswerJudgeCall], Awaitable[ModelIndependentJudgeVerdict]
]
type _EffectHandler = Callable[
    [ModelLlmDelegationCallRequest], ModelLlmDelegationCallResult
]
type _EffectWorkerMessage = (
    tuple[Literal["ready"]]
    | tuple[Literal["observed"], ModelLlmDelegationCallObservation]
    | tuple[Literal["part"], answer_parts.AnswerSoFar]
    | tuple[Literal["ok"], ModelLlmDelegationCallResult]
    | tuple[Literal["error"], str, str]
)


def _call_with_model_budget(
    handler: _EffectHandler,
    row: ModelByokProviderBackend,
    requested: int | None,
    request: ModelLlmDelegationCallRequest,
) -> ModelLlmDelegationCallResult:
    """Read the output ceiling and price entry inside the supervised effect.

    The entry comes from the models.dev copy kept under the ONEX home, else the
    price list shipped in the install; nothing here reads the network.
    """
    ceiling, entry = model_output_budget(row, request.model_id)
    limit = resolve_effective_max_tokens(
        requested=requested, backend_max_tokens=ceiling
    )
    request = request.model_copy(update={"max_tokens": limit})
    entry_token = current_local_model_entry.set(entry)
    try:
        result = handler(request)
    finally:
        current_local_model_entry.reset(entry_token)
    result.record_local_output_ceiling(ceiling)
    return result


def _resolve_child_boot_budget_seconds(*, observed_boot_seconds: float | None) -> float:
    """Bound the effect child's interpreter boot from a measured observation.

    ``observed_boot_seconds`` is the slowest boot this process has actually seen
    on this host. ``None`` (nothing measured yet) falls back to the hang-guard
    ceiling, which is the only un-calibrated value in the path.
    """
    if observed_boot_seconds is None:
        return _EFFECT_CHILD_BOOT_CEILING_SECONDS
    scaled = observed_boot_seconds * _EFFECT_CHILD_BOOT_SAFETY_FACTOR
    return min(
        _EFFECT_CHILD_BOOT_CEILING_SECONDS,
        max(_EFFECT_CHILD_BOOT_FLOOR_SECONDS, scaled),
    )


def _record_child_boot_observation(boot_seconds: float) -> None:
    """Feed a measured boot forward as the calibration for the next child."""
    global _observed_child_boot_seconds
    if (
        _observed_child_boot_seconds is None
        or boot_seconds > _observed_child_boot_seconds
    ):
        _observed_child_boot_seconds = boot_seconds


def _resolve_effect_process_context() -> Any:
    """Resolve the multiprocessing start method for the effect child process.

    OMN-13842: the delegation effect runs a real LLM call (health probe + curl /
    httpx POST) that touches macOS system frameworks (Foundation / CoreFoundation
    proxy resolution, TLS). Those initialize the Objective-C runtime in the parent
    process. Starting the child with ``fork`` then executing any objc call in the
    child aborts the child with SIGABRT (``objc[...]: +[... initialize] may have
    been in progress in another thread when fork() was called ... Crashing
    instead``) — exit code ``-6``, zero LLM output, and the local ``onex delegate``
    CLI reports ``delegation effect process exited without returning a result``.

    ``fork`` is only unsafe *after* the objc runtime is live, which is exactly the
    delegation effect's steady state on ``local_macos_claude_hooks``. ``spawn``
    starts a clean interpreter with no inherited objc state, so the child is
    fork-safe. It requires the worker target + args to be picklable (they are:
    a module-level worker function, a pickleable effect handler, and a spawn-
    context ``Queue``). Use ``spawn`` on macOS; keep the cheaper ``fork`` (with a
    ``spawn`` fallback for platforms that lack it) elsewhere, where objc
    fork-safety does not apply.

    OMN-26620 AC198: ``onex delegate`` has the effect's code loaded in a second
    process that runs none of those frameworks. When a copy of it was seen to
    survive them, the child is such a copy instead of a clean interpreter.
    """
    if sys.platform == "darwin":
        return model_process.loaded_context() or multiprocessing.get_context("spawn")
    try:
        return multiprocessing.get_context("fork")
    except ValueError:
        return multiprocessing.get_context("spawn")


def _effect_handler_worker(
    effect_handler: _EffectHandler,
    request: ModelLlmDelegationCallRequest,
    result_queue: Any,
) -> None:
    """Signal readiness, then run the sync effect and return exactly one result.

    OMN-14883: the ``ready`` message is the child's FIRST act. Reaching this
    function already proves the ``spawn`` round-trip completed — the interpreter
    booted, the target module and the pickled handler's module imported, and the
    handler unpickled. Everything after it is the effect call itself, so the
    parent can bound the two phases on their own budgets instead of charging a
    slow package import to the endpoint's transport timeout.
    """
    result_queue.put(("ready",))
    # Each provider call is reported as it starts and ends, so a parent that
    # kills this child at its budget still knows the calls already made.
    current_call_observer.set(
        lambda observation: result_queue.put(("observed", observation))
    )
    try:
        result = effect_handler(request)
        result_queue.put(("ok", result))
    except Exception as exc:
        result_queue.put(("error", type(exc).__name__, str(exc)))


def _effect_handler_worker_in_parts(
    effect_handler: _EffectHandler,
    request: ModelLlmDelegationCallRequest,
    result_queue: Any,
) -> None:
    """``_effect_handler_worker``, with the answer sent on while the model writes it
    (OMN-26620 AC196)."""
    answer_parts.listener.set(lambda so_far: result_queue.put(("part", so_far)))
    _effect_handler_worker(effect_handler, request, result_queue)


def _read_effect_worker_message(result_queue: Any) -> _EffectWorkerMessage | None:
    try:
        return cast(_EffectWorkerMessage, result_queue.get_nowait())
    except queue.Empty:
        return None


def _terminate_effect_process(process: Any) -> None:
    if not process.is_alive():
        process.join(timeout=0)
        return
    process.terminate()
    process.join(timeout=_EFFECT_PROCESS_TERMINATE_GRACE_SECONDS)
    if process.is_alive():
        process.kill()
        process.join(timeout=_EFFECT_PROCESS_TERMINATE_GRACE_SECONDS)


def _offered_rung_count(task_type: str, prompt: str) -> int:
    """How many rungs of the class's ladder the router would offer ``prompt``.

    Walked from the first tier of the class's order that has a backend for the
    prompt, then with ``next_eligible_tier``, so a tier with no backend for the
    class, with no credential (OMN-23170), already named by an earlier tier's
    backend, or with no server that takes the prompt is not counted and no time
    is kept for it. The run's own tier selection is left to the dispatch.
    """
    tier = next(
        (
            name
            for name in resolve_task_class_tier_order(task_type)
            if backend_id_for_tier(name, task_type, prompt=prompt) is not None
        ),
        None,
    )
    offered: set[str] = set()
    refs: set[str] = set()
    while tier is not None and tier not in offered:
        offered.add(tier)
        ref = backend_id_for_tier(tier, task_type, prompt=prompt)
        if ref is not None:
            refs.add(ref)
        tier = next_eligible_tier(
            tier,
            frozenset(offered),
            task_type=task_type,
            excluded_backend_refs=frozenset(refs),
            prompt=prompt,
        )
    return max(1, len(offered))


def _next_rung_reserve_seconds(task_type: str) -> float:
    """The seconds a rung that may be followed by another leaves for it (OMN-17427).

    Read from the task class's ``execution_budgets`` entry. The handler has
    already resolved the same entry before dispatching, so an unknown class
    never reaches here from it; a direct caller with one keeps no reserve.
    """
    try:
        budget = resolve_task_class_execution_budget(task_type)
    except ValueError:
        return 0.0
    return float(budget.next_rung_reserve_seconds)


def _short_run_rung_floor_seconds(
    task_type: str, *, rung_floor_seconds: int, execution_timeout_seconds: int
) -> int | None:
    """The floor kept for one later rung when the run is too short for two (OMN-27203).

    A run under two of the class's floors used to keep no reserve, so a rung that
    accepted and never answered, or answered after the limit, took the whole run
    and no other rung was asked. The floor is cut to the share of this run that
    the contract's floor is of its ceiling. ``None`` when the run is long enough
    for two full floors, or too short to leave the first rung an attempt.
    """
    if execution_timeout_seconds >= 2 * rung_floor_seconds:
        return None
    ceiling = resolve_task_class_execution_budget(
        task_type
    ).task_class_timeout_ceiling_seconds
    floor = rung_floor_seconds * execution_timeout_seconds // ceiling
    first_rung_seconds = (
        execution_timeout_seconds
        - floor
        - _DISPATCH_TIMEOUT_BUFFER_SECONDS
        - _EFFECT_PROCESS_TERMINATE_GRACE_SECONDS
    )
    if floor < 1 or first_rung_seconds < _MIN_ATTEMPT_SECONDS:
        return None
    return floor


def _can_come_in_parts(request: ModelLlmDelegationCallRequest) -> bool:
    """Whether this answer can be read while the model writes it (OMN-26620 AC196).

    Not one whose request is pinned to the letter, nor one in another format than the
    chat format.
    """
    return (
        request.expected_payload_sha256 is None
        and request.inference_protocol != "anthropic_messages"
    )


def _answer_so_far(
    written: str,
    *,
    contract: ModelDeliverableContract,
    shape: EnumRequestedResponseShape,
    terminator: str | None,
) -> str | None:
    """The answer in what a model has written so far, as the result will give it.

    ``None`` while it still thinks aloud (OMN-26620 AC196).
    """
    if terminator is not None and terminator not in written:
        return None
    text, _ = strip_leading_inline_reasoning(written, terminator)
    if has_leading_reasoning_trace(segment_reasoning_preamble(text)):
        return None
    if contract.output_shape is EnumDelegationOutputShape.JSON:
        return ""  # JSON is an answer only when it is complete
    found = extract_deliverable(text, contract, requested_shape=shape)
    return final_answer_text(found.deliverable)[0]


async def _run_effect_handler_with_killable_timeout(
    effect_handler: _EffectHandler,
    request: ModelLlmDelegationCallRequest,
    *,
    timeout_seconds: float,
) -> ModelLlmDelegationCallResult:
    """Run the blocking sync effect behind a process boundary with a hard kill.

    OMN-14883: the child runs in two phases on two separate budgets.

    * BOOT — from ``process.start()` until the child's ``ready`` message. This is
      interpreter startup plus the ``spawn`` re-import of the handler's module
      tree; it never touches the endpoint. Bounded by
      ``_resolve_child_boot_budget_seconds`` (calibrated from the slowest boot
      measured in this process), and an overrun raises an infrastructure
      ``RuntimeError`` — never the ``TimeoutError`` the caller projects as a
      transport failure against the endpoint.
    * CALL — from ``ready`` onward, bounded by ``timeout_seconds``: the
      contract-resolved transport budget the caller passed in. Unchanged
      semantics, now measuring only what it claims to measure.
    """
    progress = current_dispatch_progress.get()
    if progress is not None:
        progress.stage = "effect_boot"
    boot_started = time.monotonic()
    await model_process.settled()
    in_parts = run_progress.heard() and _can_come_in_parts(request)
    process, result_queue = model_process.start(
        _resolve_effect_process_context(),
        _effect_handler_worker_in_parts if in_parts else _effect_handler_worker,
        (effect_handler, request),
    )

    boot_budget_seconds = _resolve_child_boot_budget_seconds(
        observed_boot_seconds=_observed_child_boot_seconds
    )
    child_ready = False
    so_far: answer_parts.AnswerSoFar | None = None
    deadline = boot_started + boot_budget_seconds
    try:
        while True:
            message = _read_effect_worker_message(result_queue)
            if message is not None:
                if message[0] == "observed":
                    if progress is not None:
                        progress.in_flight_calls.append(message[1])
                    continue
                if message[0] == "part":
                    so_far = message[1]  # only the newest one is told
                    continue
                if message[0] == "ready":
                    boot_seconds = time.monotonic() - boot_started
                    _record_child_boot_observation(boot_seconds)
                    logger.debug(
                        "LocalDelegationDispatch: effect child booted in %.2fs "
                        "(boot budget %.0fs); starting the %.1fs endpoint budget",
                        boot_seconds,
                        boot_budget_seconds,
                        timeout_seconds,
                    )
                    child_ready = True
                    if progress is not None:
                        progress.stage = "inference"
                    deadline = time.monotonic() + timeout_seconds
                    continue

                process.join(timeout=_EFFECT_PROCESS_TERMINATE_GRACE_SECONDS)
                if message[0] == "ok":
                    return message[1]
                raise RuntimeError(f"{message[1]}: {message[2]}")

            if so_far is not None:
                run_progress.wrote(so_far.text, so_far.tokens, about=so_far.about)
                so_far = None

            if not process.is_alive():
                process.join(timeout=_EFFECT_PROCESS_TERMINATE_GRACE_SECONDS)
                while (
                    message := _read_effect_worker_message(result_queue)
                ) is not None:
                    if message[0] == "observed":
                        if progress is not None:
                            progress.in_flight_calls.append(message[1])
                        continue
                    if message[0] == "ready" or message[0] == "part":
                        continue
                    if message[0] == "ok":
                        return message[1]
                    raise RuntimeError(f"{message[1]}: {message[2]}")
                raise RuntimeError(
                    "delegation effect process exited without returning a result "
                    f"(exitcode={process.exitcode})"
                )

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                _terminate_effect_process(process)
                if child_ready:
                    raise TimeoutError
                # Boot overrun: the child never became ready, so no request ever
                # left this host. Fail as infrastructure, never as an endpoint
                # verdict — projecting TIMEOUT here would blame an endpoint that
                # was never contacted.
                raise RuntimeError(
                    "delegation effect process did not become ready within "
                    f"{boot_budget_seconds:.0f}s (interpreter boot / module "
                    "import, not an endpoint failure)"
                )
            await asyncio.sleep(min(_EFFECT_PROCESS_POLL_INTERVAL_SECONDS, remaining))
    finally:
        if process.is_alive():
            _terminate_effect_process(process)
        result_queue.close()
        result_queue.join_thread()


def _start_in_flight_attempt(
    progress: ModelDelegationDispatchProgress | None,
    backend: ModelResolvedDelegationBackend,
) -> None:
    """Record the rung whose attempt starts now, as its settled record would name it.

    OMN-17427: a run the handler's budget cancels mid-attempt reports this rung
    from here, since the attempt never returns to the ladder below.
    """
    if progress is None:
        return
    progress.in_flight_attempt = {
        "tier": _routing_tier_name(backend),
        "backend_id": backend.backend_id,
        "model_id": backend.model_id,
        "substituted_from_backend_id": backend.substituted_from_backend_id,
        "provider_id": _attempt_provider_id(backend.endpoint_ref),
        "host": endpoint_host(backend.endpoint_ref),
    }
    _record_endpoint_source(progress.in_flight_attempt, backend)
    progress.in_flight_endpoint_ref = backend.endpoint_ref
    progress.in_flight_secret_ref = backend.secret_ref
    progress.in_flight_calls = []


# OMN-20168: the measured band's letters, as the attempt record names them.
_ATTEMPT_SIZE_BANDS: dict[str, str] = {"S": "small", "M": "medium", "L": "large"}


def _measured_size_band(
    *, task_type: str, prompt: str, acceptance_criteria: tuple[str, ...]
) -> EnumSizeBand | None:
    """The request's measured size band, or None when the class declares no thresholds."""
    resolved = resolve_size_band_thresholds(task_type)
    if resolved is None:
        return None
    thresholds, reference = resolved
    return measure_size_band(
        task_class=task_type,
        prompt=prompt,
        context_pack="",
        sources=(),
        acceptance_criteria=acceptance_criteria,
        thresholds=thresholds,
        thresholds_reference=reference,
    ).band


def _request_size_band(
    *, task_type: str, prompt: str, acceptance_criteria: tuple[str, ...]
) -> str | None:
    """The request's size band, or None when the class declares no thresholds."""
    band = _measured_size_band(
        task_type=task_type, prompt=prompt, acceptance_criteria=acceptance_criteria
    )
    return None if band is None else _ATTEMPT_SIZE_BANDS.get(band.value)


def _resolve_class_sampling_call_values(
    task_type: str, max_tokens: int | None, temperature: float | None
) -> tuple[int | None, float | None]:
    """The caller's token cap and temperature, each filled from the overlay when the caller sent none (OMN-24061).

    A task class the code budget overlay names no sampling for, and an install with no
    overlay, leave both values as the caller sent them. A value the caller sent wins.
    """
    if not task_type:
        return max_tokens, temperature
    sampling = read_sampling_settings(task_type, files=False)
    if sampling is None:
        return max_tokens, temperature
    return (
        max_tokens if max_tokens is not None else sampling.max_tokens,
        temperature if temperature is not None else sampling.temperature,
    )


def _attempt_configuration(
    backend: ModelResolvedDelegationBackend,
    *,
    max_tokens: int | None,
    temperature: float | None,
) -> dict[str, object]:
    """The call parameters one rung is dispatched with (OMN-20168)."""
    return ModelAttemptConfiguration(
        max_tokens=resolve_effective_max_tokens(
            requested=max_tokens, backend_max_tokens=backend.max_tokens
        ),
        temperature=temperature,
    ).model_dump(mode="json")


def _settle_in_flight_attempt(
    progress: ModelDelegationDispatchProgress | None,
    outcome: _AttemptOutcome,
) -> None:
    """The attempt returned; the ladder records it from here, so drop the in-flight copy.

    Keeps the key provenance the attempt observed, which the ladder's records do
    not carry, so a later cancelled rung can still name the key.
    """
    if progress is None:
        return
    progress.in_flight_attempt = None
    progress.in_flight_calls = []
    result = outcome.result
    if result is not None and result.secret_source is not None:
        progress.secret_source = result.secret_source
        progress.secret_ref = result.secret_ref


class _ProbeLadderWalk:
    """The rungs of an admitted probe ladder, handed out first to last (OMN-21212).

    While a walk is active the port's three resolution seams read it instead of
    the routing contract: the first rung is the initial backend, a rung has no
    siblings, and the next backend is the next rung, until there is none.
    """

    def __init__(self, ladder: ModelProbeLadder) -> None:
        self._rungs = tuple(
            ModelResolvedDelegationBackend(
                backend_id=rung.backend_id,
                model_id=rung.model_id,
                endpoint_ref=rung.endpoint_ref,
                tier=rung.tier,
                max_tokens=rung.max_tokens,
                timeout_ms=rung.timeout_ms,
                model_id_source="the probe ladder of this synthetic run",
            )
            for rung in ladder.rungs
        )
        # OMN-23511: the rungs that declare their credential absent. The port
        # never attempts them -- no provider call, the same skip production
        # takes for a rung whose credential has no value (OMN-23170).
        self._credential_absent = frozenset(
            rung.backend_id
            for rung in ladder.rungs
            if isinstance(rung, ModelProbeRungCredentialed)
            and rung.credential is EnumProbeRungCredential.DECLARED_ABSENT
        )
        self._cursor = 0

    @property
    def length(self) -> int:
        return len(self._rungs)

    def credential_absent(self, backend_id: str) -> bool:
        """Whether this rung of the walk declares its credential absent."""
        return backend_id in self._credential_absent

    def first(self) -> ModelResolvedDelegationBackend:
        self._cursor = 0
        return self._rungs[0]

    def next(self) -> ModelResolvedDelegationBackend | None:
        if self._cursor + 1 >= len(self._rungs):
            return None
        self._cursor += 1
        return self._rungs[self._cursor]


# OMN-21212: the probe ladder of the dispatch running in this context, if any.
_ACTIVE_PROBE_LADDER: ContextVar[_ProbeLadderWalk | None] = ContextVar(
    "active_probe_ladder", default=None
)

# The prompt of the dispatch running in this context. Every tier and backend
# resolution of the run (first tier, sibling, escalation) reads it, so a local
# member whose input bound is below the prompt's is not picked on any hop.
# No default: a resolution that runs outside a dispatch raises ``LookupError``
# instead of routing on an empty prompt every local member would admit.
_ACTIVE_PROMPT: ContextVar[str] = ContextVar("active_routing_prompt")


def _required_prompt(kwargs: Mapping[str, object]) -> str:
    """The dispatch's ``prompt``: a ``str``, or a ``ValueError`` naming the fault."""
    if "prompt" not in kwargs:
        raise ValueError("a delegation dispatch needs a prompt; none was given")
    prompt = kwargs["prompt"]
    if not isinstance(prompt, str):
        raise ValueError(
            f"a delegation dispatch prompt must be a str, got {type(prompt).__name__}"
        )
    return prompt


# OMN-23162: the transport faults of the faults-mode probe running in this
# context, if any. Unlike a probe ladder they replace no rung: the production
# ladder is resolved as usual and a call to a faulted model id answers its
# fault instead of reaching the provider.
_ACTIVE_PROBE_FAULTS: ContextVar[ModelProbeFaults | None] = ContextVar(
    "active_probe_faults", default=None
)


def _injected_probe_fault_result(
    request: ModelLlmDelegationCallRequest,
) -> ModelLlmDelegationCallResult | None:
    """The failed result a faults-mode probe forces for this call, or ``None``.

    ``None`` for every call of a run with no faults and for a model id the
    faults do not name, which then reaches its provider as in production.
    """
    faults = _ACTIVE_PROBE_FAULTS.get()
    fault = None if faults is None else faults.fault_for(request.model_id)
    if fault is None:
        return None
    return ModelLlmDelegationCallResult(
        request_id=request.request_id,
        success=False,
        failure_class=fault.failure_class,
        http_status=fault.status_code,
        error_message=(
            f"probe fault: model {request.model_id} answered {fault.status_code}"
        ),
        latency_ms=0,
    )


# OMN-21310: the rungs the dispatch running in this context skipped because
# they were reached with less than their floor left. They are named on the
# result as ``skipped_rungs``, never listed as attempts of their models.
#: OMN-26620 AC97: what the run found about local models that failed a test.
_LOCAL_NOTES: ContextVar[list[str] | None] = ContextVar(
    "delegation_local_model_notes", default=None
)
_RUNG_SKIPS: ContextVar[list[dict[str, object]] | None] = ContextVar(
    "rung_skips", default=None
)


def _rung_call_cap_seconds(*, deadline_left_seconds: float | None) -> float | None:
    """The wall-clock seconds one attempt's effect child may run, boot included.

    OMN-21310: the effect child's endpoint timeout starts when the child
    reports ready, so its boot (interpreter start, the ``spawn`` re-import) was
    spent on top of the rung's cut, and a slow first rung outlasted the time
    kept for the rungs after it. This bound is wall-clock from the attempt's
    start: the time left to the rung's deadline less five kill graces. Two are
    the longest a kill can take (a terminate, then a kill), so the killed child
    is gone by the deadline. Three are for the ladder's own work between rungs
    (evidence writes, route reads), so the next rung is still reached with its
    whole floor left (OMN-28167). ``None`` for a rung with no deadline of its own
    (the last rung, a pinned run, a class with no floor): the chain deadline
    is the handler's, as before.
    """
    if deadline_left_seconds is None:
        return None
    return max(0.0, deadline_left_seconds - 5 * _EFFECT_PROCESS_TERMINATE_GRACE_SECONDS)


def resolve_delegation_backend(
    task_type: str, *, backend_id: str | None = None
) -> ModelResolvedDelegationBackend:
    """Resolve a backend for the LOCAL path, honouring a locally registered BYOK key.

    OMN-18694. Every backend resolution in this module goes through here rather
    than calling the routing authority directly, so the BYOK substitution cannot
    be missed by a call site added later — there are five today and the
    guarantee must not depend on remembering all of them.

    The wrapper is deliberately thin and total: it resolves exactly as before,
    then applies :func:`substitute_local_byok_route`, which is a no-op unless
    the resolved rung carries a HOUSE ``secret_ref`` AND the customer has
    registered their own key for that provider. A free local rung (no
    ``secret_ref``) is returned untouched, so cheapest-first is unchanged.

    Errors propagate verbatim: ``resolve_delegation_backend``'s fail-closed
    ``RuntimeError`` is what the pin/tier branches above are written against.
    """
    # OMN-17427: a withheld class is refused before every backend or overlay override.
    refusal = withheld_delegation_refusal(task_type)
    if refusal is not None:
        raise RuntimeError(refusal)

    # OMN-17373: a pinned ``byok-<provider>`` id names a catalogue backend, which
    # the bifrost config never declares. Resolve it from the catalogue and the
    # customer's own registered key; any other id resolves as before.
    if backend_id is not None:
        pinned = resolve_pinned_byok_route(backend_id)
        if pinned is not None:
            return pinned
    resolved = _resolve_delegation_backend_uncustomized(
        task_type, backend_id=backend_id
    )
    return substitute_local_byok_route(resolved)


class LocalDelegationDispatchPort:
    """Resolve routing, run the canonical effect, and project evidence in-process.

    Default port when no event_bus is provided (local ``onex delegate``). Owns no
    transport detail — the effect handler selects curl/httpx by runtime profile.

    OMN-13849: dispatch runs an in-process escalation loop. On a quality-gate FAIL
    it re-dispatches to the next eligible tier (bounded by the task-class
    ``max_escalations``). Acceptance uses the deterministic gate on both paths.

    OMN-21752: this port reads the caller's session model from
    ``current_session_model``, which the handler sets around the dispatch, and
    says so with ``reads_session_model``. It is not a keyword of ``dispatch()``,
    because omnibase_infra's keyword-parity check holds every keyword the
    handler's call site can send to the runtime port's signature.
    """

    reads_session_model: ClassVar[bool] = True

    def __init__(
        self,
        *,
        effect_handler: _EffectHandler | None = None,
        projection_handler: HandlerProjectionDelegation | None = None,
        evidence_db: DatabaseAdapter | None = None,
        evidence_db_path: Path | None = None,
        effect_process_boundary: bool = True,
        file_tools_root: Path | None = None,
        roi_db: DatabaseAdapter | None = None,
        roi_overlay_reader: Callable[[str], ModelRoutingRoiOverlay | None]
        | None = None,
        quota_reader: ProtocolProviderQuotaReader | None = None,
        quota_observation_sink: ProtocolProviderQuotaObservationSink | None = None,
        terminal_publisher: EmitEffectTopicPublisher | None = None,
        metering_refresh_publisher: ProtocolMeteringRefreshPublisher | None = None,
        run_step_publisher: ProtocolRunStepPublisher | None = None,
        named_test_runner: _NamedTestRunner | None = None,
        answer_judge: _AnswerJudge | None = None,
        clock: Callable[[], float] | None = None,
        capability_cell_reader: ProtocolCapabilityCellReader | None = None,
        sleep: Callable[[float], Awaitable[None]] | None = None,
        input_token_meter: ProtocolInputTokenMeter | None = None,
        harness_overlay: ModelDelegationRoutingOverlay | None = None,
        harness_handler: _HarnessHandler | None = None,
    ) -> None:
        # OMN-27099: a pin the routing overlay declares ``kind: harness`` runs through the harness handler in this
        # process (an in-memory bus has no harness consumer); both are injected by tests, else read per call.
        self._harness_overlay = harness_overlay
        self._harness_handler = harness_handler
        # OMN-26640: counts a request's input in the served model's own tokens, so a backend the code budget
        # overlay names in ``output_budgets`` is sent the window less that count less the declared margin.
        self._input_token_meter: ProtocolInputTokenMeter = (
            input_token_meter if input_token_meter is not None else VllmTokenizeMeter()
        )
        # OMN-23176: waits between same-route re-issues of a customer route. Tests inject one so a wait costs no wall time.
        self._sleep = sleep or asyncio.sleep
        self._terminal_publisher = terminal_publisher or EmitEffectTopicPublisher()
        # OMN-20172: the capability map's cells, read to find the second MET
        # configuration a rubric-failed model may be retried with. None resolves
        # the live reader on first use (None again when no projection DSN is set),
        # and no reader means the swap rung is skipped.
        self._capability_cell_reader = capability_cell_reader
        # OMN-21214: the monotonic clock the rung deadlines are kept on. Tests
        # inject one so a slow rung costs no wall time. Without one, the port
        # reads ``_ladder_clock`` when it is called, so the OMN-17427 run budget
        # and the rung deadlines are always kept on the same clock.
        self._injected_clock = clock
        # OMN-20489: calls the independent judge the answer gate needs. When
        # one is wired, an answer the contract checks passed is accepted only
        # after node_delegation_answer_gate_compute: a text answer on an
        # independent judge's accept, a code answer on its named tests passing.
        # None leaves the contract verdict as it was.
        self._answer_judge = answer_judge
        # OMN-21077: runs the tests a code-class request names against each
        # answer, so the gate judges the code by whether it works.
        # OMN-17427: None takes HandlerNamedTestRun, this node's sandboxed
        # runner, so a request that names tests has them run wherever this port
        # is built. Before, nothing passed a runner anywhere, and every code
        # answer was refused as INSUFFICIENT whatever its tests said.
        self._named_test_runner: _NamedTestRunner = HandlerNamedTestRun().counted(
            named_test_runner
        )
        # OMN-19987: where each numbered step of a run is published. By default
        # the same emit effect the terminal uses (spool, then the bus).
        self._run_step_publisher: ProtocolRunStepPublisher = (
            run_step_publisher or self._terminal_publisher
        )
        # OMN-19977: where the end-of-delegate metering refresh is delivered.
        # None is mode 1: in-process, to the metering node, on the local store.
        self._metering_refresh_publisher = metering_refresh_publisher
        # OMN-20154: this path reads provider quota state from the SAME durable
        # projection the runtime reads, and delivers each call's observation to
        # it (through node_event_emit_effect: spool, then the bus). A laptop
        # delegation is one more tenant call, never a separate quota path.
        # Both resolve lazily so construction does no I/O.
        self._quota_reader = quota_reader
        self._quota_observation_sink = quota_observation_sink
        self._effect_handler = effect_handler or HandlerLlmDelegationCall()
        self._projection_handler = projection_handler or HandlerProjectionDelegation(
            publisher=_LocalEvidenceNoRepublishPublisher()
        )
        # OMN-14015: the evidence DB target is no longer a hardcoded SQLite default.
        # Precedence: an explicitly injected adapter (composition root / tests) wins;
        # then an explicit sqlite path override (kept for the many tests that pin a
        # tmp_path DB); otherwise resolve the target from config
        # (``resolve_local_delegation_evidence_db`` reads the projection runtime
        # binding overlay, defaulting to the canonical local SQLite target when no
        # overlay is configured — byte-identical to the prior hardcoded default, so
        # golden replays are unaffected).
        self._evidence_db: DatabaseAdapter = (
            evidence_db
            if evidence_db is not None
            else SqliteDatabaseAdapter(evidence_db_path)
            if evidence_db_path is not None
            else resolve_local_delegation_evidence_db()
        )
        self._effect_process_boundary = effect_process_boundary
        # OMN-19998: the folder the model may read, read-only; None offers no tools.
        self._file_tools_root = file_tools_root
        # OMN-14001 — the first closed platform learning loop. The ROI overlay is
        # read from the ``context_roi_scores`` projection and threaded (as a pure
        # input) into the routing authority so a proven-failing tier is demoted
        # from the routing decision. ``roi_db`` is the projection adapter that
        # carries ``context_roi_scores`` — DISTINCT from ``_evidence_db`` (the local
        # SQLite ``delegation_events`` sink, which does NOT hold that table). When
        # neither ``roi_db`` nor a custom ``roi_overlay_reader`` is provided the
        # reader is a no-op returning None, so the loop is fail-OPEN: the local CLI
        # degrades to the static tier order off-network or when the projection is
        # unreachable, and never blocks on a telemetry read.
        self._roi_db = roi_db
        self._roi_overlay_reader = (
            roi_overlay_reader or self._default_roi_overlay_reader
        )

    def _quota_snapshot(
        self, observed: Sequence[ModelProviderQuotaObserved]
    ) -> ModelProviderQuotaSnapshot:
        """The lane tenant's quota state plus this dispatch's own refusals."""
        if self._quota_reader is None:
            self._quota_reader = (
                provider_quota_state.resolve_provider_quota_reader_for_local_store(
                    self._evidence_db.db_path
                    if isinstance(self._evidence_db, SqliteDatabaseAdapter)
                    else None
                )
            )
        snapshot = read_provider_quota_snapshot(self._quota_reader, tenant_id=None)
        for observation in observed:
            snapshot = snapshot.with_observation(observation)
        return snapshot

    def _deliver_quota_observation(
        self,
        result: ModelLlmDelegationCallResult,
        observed: list[ModelProviderQuotaObserved],
    ) -> None:
        """Deliver the effect's observation of one call and remember it."""
        observation = result.quota_observation
        if observation is None:
            return
        observed.append(observation)
        if self._quota_observation_sink is None:
            self._quota_observation_sink = EmitEffectQuotaObservationSink()
        self._quota_observation_sink.emit(observation)

    def _default_roi_overlay_reader(
        self, task_type: str
    ) -> ModelRoutingRoiOverlay | None:
        """Resolve the ROI overlay from ``roi_db`` — fail-OPEN on outage (OMN-14001).

        Returns None when no ROI projection adapter was injected (the local
        default), or on a read error, so a captured-outcome read never breaks a
        live delegation. When a ``roi_db`` carrying ``context_roi_scores`` IS
        provided (the runtime / live-proof wiring), the real per-tier success rates
        drive tier suppression. ``tier_for_backend`` maps each row's
        ``endpoint_ref`` to its routing tier.

        OMN-16092 — ``TenantContextMissingError`` PROPAGATES instead of degrading.
        ``context_roi_scores`` is RLS-covered: a read with no ``app.tenant_id``
        tenant context comes back EMPTY rather than erroring, so absorbing that
        refusal here would silently route on a blinded read and be
        indistinguishable from "no ROI data yet". This handler's fail-open remit
        is telemetry OUTAGES; a missing tenant seam is a correctness defect and
        must surface.
        """
        if self._roi_db is None:
            return None
        try:
            return resolve_roi_overlay(
                self._roi_db,
                task_type=task_type,
                tier_of_endpoint=tier_for_backend,
            )
        except TenantContextMissingError:
            logger.error(
                "ROI overlay refused for task_type=%s: no tenant context for the "
                "RLS-covered projection read; failing the delegation closed rather "
                "than degrading to static tiers on a blinded read (OMN-16092)",
                task_type,
            )
            raise
        except Exception:
            logger.warning(
                "ROI overlay resolution failed for task_type=%s; static tiers",
                task_type,
                exc_info=True,
            )
            return None

    def _clock(self) -> float:
        """Now, on the clock both the run budget and the rung deadlines use."""
        if self._injected_clock is not None:
            return self._injected_clock()
        return _ladder_clock()

    async def _harness_pin(
        self,
        *,
        prompt: str,
        task_type: str,
        correlation_id: UUID,
        execution_timeout_seconds: int,
        tenant_id: str | None,
        backend_id: str,
        attribution: Mapping[str, str] | None,
    ) -> dict[str, object] | None:
        """The terminal of a ``kind: harness`` pin run in this process, or ``None`` for any other pin (OMN-27099).

        Measured 2026-12-16T02:45Z: the pin went down the generic path and was refused for a missing endpoint_url,
        since an in-memory bus has no harness handler consuming the harness command. The harness handler runs here.
        """
        overlay = (
            self._harness_overlay
            if self._harness_overlay is not None
            else rtp.load_delegation_routing_overlay()
        )
        if not declares_harness(overlay, backend_id):
            return None
        handler = self._harness_handler or HandlerHarnessDelegation(in_process=True)
        result = await handler.handle(
            harness_call_request(
                prompt=prompt,
                task_type=task_type,
                correlation_id=correlation_id,
                execution_timeout_seconds=execution_timeout_seconds,
                tenant_id=tenant_id,
                backend_id=backend_id,
                attribution=attribution,
            )
        )
        return terminal_from_result(result)

    async def dispatch(
        self,
        *,
        prompt: str,
        task_type: str,
        correlation_id: UUID,
        max_tokens: int | None,
        source_file_path: str | None,
        source_session_id: str | None,
        wait: bool,
        execution_timeout_seconds: int,
        terminal_delivery_margin_seconds: int,
        quality_contract_mode: str,
        acceptance_criteria: tuple[str, ...],
        tenant_id: str | None,
        provenance: ModelDelegationProvenance | None = None,
        backend_id: str | None = None,
        response_contract: dict[str, object] | None = None,
        system_prompt: str | None = None,
        temperature: float | None = None,
        response_format: dict[str, object] | None = None,
        no_escalation: bool = False,
        attribution: Mapping[str, str] | None = None,
        model: str | None = None,
        named_tests: ModelNamedTestSpec | None = None,
        trace_id: UUID | None = None,
        queue_wait_ms: int | None = None,
        probe_ladder: ModelProbeLadder | ModelProbeFaults | None = None,
    ) -> dict[str, object]:
        """Run one delegation, on the routing contract's ladder or a probe ladder.

        OMN-21212: ``probe_ladder`` names the rungs this run walks instead of
        the routing contract. It is accepted only from synthetic traffic whose
        provenance names the doctor's escalation check or the readiness suite's
        probes (OMN-23162). Any other request carrying one is refused before
        dispatch, with zero provider calls: the run's one row is a
        ``refused_before_dispatch`` failure, and the refusal is raised. A probe
        run takes no pin and no model choice.

        OMN-23162: a ``ModelProbeFaults`` ladder replaces no rung. The
        production ladder is resolved as usual and each call to a model id the
        faults name answers its transport fault, so the order the run walks is
        the one production resolves.
        """
        if probe_ladder is None and backend_id is not None:
            pinned_harness = await self._harness_pin(
                prompt=prompt,
                task_type=task_type,
                correlation_id=correlation_id,
                execution_timeout_seconds=execution_timeout_seconds,
                tenant_id=tenant_id,
                backend_id=backend_id,
                attribution=attribution,
            )
            if pinned_harness is not None:
                return pinned_harness
        if probe_ladder is None:
            return await self._dispatch_rungs_naming_skips(
                prompt=prompt,
                task_type=task_type,
                correlation_id=correlation_id,
                max_tokens=max_tokens,
                source_file_path=source_file_path,
                source_session_id=source_session_id,
                wait=wait,
                execution_timeout_seconds=execution_timeout_seconds,
                terminal_delivery_margin_seconds=terminal_delivery_margin_seconds,
                quality_contract_mode=quality_contract_mode,
                acceptance_criteria=acceptance_criteria,
                tenant_id=tenant_id,
                provenance=provenance,
                backend_id=backend_id,
                response_contract=response_contract,
                system_prompt=system_prompt,
                temperature=temperature,
                response_format=response_format,
                no_escalation=no_escalation,
                attribution=attribution,
                model=model,
                named_tests=named_tests,
                trace_id=trace_id,
                queue_wait_ms=queue_wait_ms,
            )
        refusal: str | None = None
        if not probe_ladder_admitted(provenance):
            refusal = (
                "a probe ladder is accepted only from synthetic delegation "
                f"traffic with source_surface in {sorted(PROBE_LADDER_SOURCE_SURFACES)!r}; "
                "this request's provenance is "
                f"{provenance.model_dump(mode='json') if provenance else None}"
            )
        elif backend_id is not None or model is not None:
            refusal = (
                "a probe ladder names its own rungs; it takes no backend pin or model"
            )
        if refusal is not None:
            if isinstance(probe_ladder, ModelProbeFaults):
                refused_endpoint_ref = "probe-faults:refused-before-dispatch"
                refused_model_id = probe_ladder.faults[0].model_id
            else:
                refused_endpoint_ref = probe_ladder.rungs[0].endpoint_ref
                refused_model_id = probe_ladder.rungs[0].model_id
            self._project_refusal(
                correlation_id=correlation_id,
                task_type=task_type,
                endpoint_ref=refused_endpoint_ref,
                model_id=refused_model_id,
                prompt=prompt,
                source_session_id=source_session_id,
                tenant_id=resolve_or_mint_local_deployment_tenant_id(
                    tenant_id or (get_settings().onex_tenant_id or None)
                ),
                failure_message=refusal,
                attribution=attribution,
                trace_id=trace_id,
                queue_wait_ms=queue_wait_ms,
            )
            raise ProtocolConfigurationError(refusal)
        # OMN-23162: a faults-mode ladder replaces no rung, so only a rungs-mode
        # ladder installs a walk; the faults are read at each provider call.
        faults_token = None
        walk_token = None
        if isinstance(probe_ladder, ModelProbeFaults):
            faults_token = _ACTIVE_PROBE_FAULTS.set(probe_ladder)
        else:
            walk_token = _ACTIVE_PROBE_LADDER.set(_ProbeLadderWalk(probe_ladder))
        try:
            return await self._dispatch_rungs_naming_skips(
                prompt=prompt,
                task_type=task_type,
                correlation_id=correlation_id,
                max_tokens=max_tokens,
                source_file_path=source_file_path,
                source_session_id=source_session_id,
                wait=wait,
                execution_timeout_seconds=execution_timeout_seconds,
                terminal_delivery_margin_seconds=terminal_delivery_margin_seconds,
                quality_contract_mode=quality_contract_mode,
                acceptance_criteria=acceptance_criteria,
                tenant_id=tenant_id,
                provenance=provenance,
                backend_id=backend_id,
                response_contract=response_contract,
                system_prompt=system_prompt,
                temperature=temperature,
                response_format=response_format,
                no_escalation=no_escalation,
                attribution=attribution,
                model=model,
                named_tests=named_tests,
                trace_id=trace_id,
                queue_wait_ms=queue_wait_ms,
            )
        finally:
            if faults_token is not None:
                _ACTIVE_PROBE_FAULTS.reset(faults_token)
            if walk_token is not None:
                _ACTIVE_PROBE_LADDER.reset(walk_token)

    async def _dispatch_rungs_naming_skips(self, **kwargs: Any) -> dict[str, object]:
        """Run the ladder; name each rung it skipped on the result (OMN-21310)."""
        skipped_rungs: list[dict[str, object]] = []
        # Every tier and backend resolution of the run reads the prompt from here,
        # on the production path (no probe ladder) as on the probe path. It is
        # read before the rung-skip record is set, so a call with no prompt
        # raises without leaving that record set, and a prompt that is not a
        # string is refused instead of routed as its ``str()``.
        prompt = _required_prompt(kwargs)
        prompt_token = _ACTIVE_PROMPT.set(prompt)
        attempt_usage: list[_AttemptUsage] = []
        try:
            token = _RUNG_SKIPS.set(skipped_rungs)
            local_notes: list[str] = []
            notes_token = _LOCAL_NOTES.set(local_notes)
            try:
                result = await _RUN_PRICE_SOURCE.receipt_of(
                    self._dispatch_rungs(attempt_usage=attempt_usage, **kwargs),
                    attempt_usage,
                    current_dispatch_progress.get(),
                )
            finally:
                _RUNG_SKIPS.reset(token)
                _LOCAL_NOTES.reset(notes_token)
        finally:
            _ACTIVE_PROMPT.reset(prompt_token)
        if skipped_rungs and "skipped_rungs" not in result:
            result = {**result, "skipped_rungs": skipped_rungs}
        if local_notes:
            result = {**result, "local_model_notes": local_notes}
        return result

    async def _dispatch_rungs(
        self,
        *,
        prompt: str,
        task_type: str,
        correlation_id: UUID,
        max_tokens: int | None,
        source_file_path: str | None,
        source_session_id: str | None,
        wait: bool,
        execution_timeout_seconds: int,
        terminal_delivery_margin_seconds: int,
        quality_contract_mode: str,
        acceptance_criteria: tuple[str, ...],
        tenant_id: str | None,
        provenance: ModelDelegationProvenance | None = None,
        backend_id: str | None = None,
        response_contract: dict[str, object] | None = None,
        system_prompt: str | None = None,
        temperature: float | None = None,
        response_format: dict[str, object] | None = None,
        no_escalation: bool = False,
        attribution: Mapping[str, str] | None = None,
        model: str | None = None,
        named_tests: ModelNamedTestSpec | None = None,
        trace_id: UUID | None = None,
        queue_wait_ms: int | None = None,
        attempt_usage: list[_AttemptUsage],
    ) -> dict[str, object]:
        dispatch_started = time.monotonic()
        # OMN-24061: the overlay's sampling values for this task class stand in for a
        # token cap and temperature the caller sent none of; the attempt configuration
        # recorded in the receipt then shows them.
        max_tokens, temperature = _resolve_class_sampling_call_values(
            task_type, max_tokens, temperature
        )
        attempt_size_band = _request_size_band(
            task_type=task_type,
            prompt=prompt,
            acceptance_criteria=acceptance_criteria,
        )
        # OMN-18931: the no-escalation fault route is admitted only by the
        # trusted runtime consumer for a declared dogfood fault backend. The
        # in-process port has no such guard, so it refuses rather than running
        # the request as an ordinary escalating delegation.
        if no_escalation:
            raise ValueError(
                "no_escalation requires the trusted dogfood runtime consumer; "
                "the in-process dispatch port does not admit it"
            )
        if execution_timeout_seconds < 1:
            raise ValueError("execution_timeout_seconds must be positive")
        if terminal_delivery_margin_seconds < 1:
            raise ValueError("terminal_delivery_margin_seconds must be positive")
        # OMN-15156: an optional caller-supplied backend PIN. ``None`` (the
        # default) preserves the exact pre-existing cheapest-first task_type +
        # tier_order resolution — see ``_resolve_initial_backend``. A non-None
        # value bypasses tier_order selection entirely for the INITIAL attempt
        # only. OMN-20844: a pinned run never moves off the pin afterwards: a
        # failure on it takes no sibling hop and no escalation, and the run
        # ends with ``pinned_backend_failed`` (``_pinned_failure_fields``).
        #
        # OMN-14001 — read the captured-outcome ROI overlay ONCE per delegation
        # (fail-open None when no ROI projection is wired). Threaded as a pure input
        # into the routing authority so a tier proven to fail in ``context_roi_scores``
        # is demoted from BOTH the initial resolution and every escalation hop, with
        # the same overlay across the whole dispatch for a deterministic decision.
        roi_overlay = self._roi_overlay_reader(task_type)
        pinned_backend_id = backend_id
        # OMN-14058 (OPERATOR-ACCEPTED INTERIM), refined by OMN-14349: prefer a
        # caller-supplied verified tenant_id (would only be non-None if something
        # upstream of this genuinely bus-less path stamped one -- structurally
        # rare, but never override a real value with the local env-var interim).
        #
        # OMN-18699 closes the bottom of that chain. It used to end in `or None`,
        # and the evidence writer then substituted HOUSE_TENANT_SLUG -- so every
        # local row on an un-initialised install was recorded as OmniNode's. On a
        # local path the customer's machine IS the deployment, so the fallback is
        # now this install's OWN minted identity. OMN-19966: an install that has
        # never minted one mints it here on its first delegation and says so
        # once on stderr, instead of refusing until `onex local init` is run. It
        # is still never a run under the house tenant, and the mint happens
        # before any provider is called.
        resolved_tenant_id = resolve_or_mint_local_deployment_tenant_id(
            tenant_id or (get_settings().onex_tenant_id or None)
        )
        # OMN-22221: a tenant the evidence target's mirror cannot resolve used to
        # run to completion and leave no delegation_events row, with only a
        # WARNING from the best-effort write below. Refused here, before any
        # provider call or row, naming the tenant.
        require_tenant_mirrored(self._evidence_db, resolved_tenant_id)
        # OMN-19987: this run's step counter. Every step below takes its number
        # here, in the order this method reaches it; the Workflow page shows the
        # run in that order and no other.
        run_steps = RunStepRecorder(
            tenant_id=resolved_tenant_id,
            correlation_id=correlation_id,
            publisher=self._run_step_publisher,
            store=self._evidence_db,
        )
        progress = current_dispatch_progress.get()
        if progress is not None:

            def finalize_trace(cause: str, reason: str) -> None:
                observations = [] if progress is None else progress.in_flight_calls
                run_steps.interrupt(
                    cause,
                    reason,
                    prior_calls=[
                        (
                            call.model_id,
                            call.failure_class.value
                            if call.failure_class is not None
                            else "unknown",
                            call.error_message,
                        )
                        for call in observations
                        if call.phase == "finished" and call.success is False
                    ],
                    interrupted_model=None
                    if not observations
                    else observations[-1].model_id,
                    # A finished call followed by model discovery has no
                    # provider in flight. Preserve its failure without making
                    # the handler's interruption into an invented second call.
                    provider_call_in_flight=(
                        observations[-1].phase == "started"
                        if observations
                        else progress is None
                        or (
                            progress.cancelled_stage
                            or progress.failed_stage
                            or progress.stage
                        )
                        != "effect_boot"
                    ),
                )

            progress.bind_run_step_finalizer(finalize_trace)
        run_steps.request(task_type=task_type)
        run_progress.tell("choosing")

        # 1. ROUTING AUTHORITY — resolve the INITIAL (cheapest-first) backend.
        #    Cheapest-first among tiers NOT ROI-suppressed; escalation only advances
        #    UP the closed-set task-class tier_order (OMN-13140/OMN-13849/OMN-14001).
        #    OMN-15156: a caller-supplied backend_id pin bypasses this cheapest-first
        #    selection for the INITIAL attempt only — see _resolve_initial_backend.
        # OMN-19432: the run's correlation id is the spread key, as it is on the
        # bus path, so a spread-placed peer shares first-choice traffic here too.
        quota_observations: list[ModelProviderQuotaObserved] = []
        backend = self._resolve_initial_backend(
            task_type,
            roi_overlay=roi_overlay,
            backend_id=backend_id,
            spread_key=str(correlation_id),
            quota_state=self._quota_snapshot(quota_observations),
        )
        # OMN-16200: a customer who has declared no model lands on a cloud rung
        # carrying OmniNode's key, which the terminus below refuses without
        # saying what the customer should do. Name the missing declaration
        # instead. An explicit pin is the caller's own choice and is left to
        # the terminus. OMN-21212: so is a probe ladder's rung.
        probe_walk = _ACTIVE_PROBE_LADDER.get()
        chosen_first: ModelResolvedDelegationBackend | None = None
        ladder_fallback: ModelResolvedDelegationBackend | None = None
        # OMN-26620 AC97 point 7: before any local model is read as failed, ask
        # again about those that failed over five minutes ago. Off the event
        # loop: a server that does not answer holds the question for 3 seconds.
        rechecked: tuple[LocalModelRecheck, ...] = ()
        # Amended 2026-12-07 (OMN-26620, Tests Split 7/20 on #7450): only when a
        # test was recorded. The thread hop yields the event loop, which let a
        # second run's preparation interleave with this one's and spend both
        # runs' budgets before either reached its model.
        if (
            backend_id is None
            and model is None
            and probe_walk is None
            and local_model_tests_recorded()
        ):
            # OMN-26620 AC211: when nothing else may answer for this person, the
            # five minutes would only refuse tasks after the server is back.
            rule = read_model_scope()
            rechecked = await asyncio.to_thread(
                recheck_failed_local_models,
                at_once=is_customer_attributed(resolved_tenant_id)
                and only_failed_local_models(
                    task_type, lambda route: _may_not_get(route, rule) is None
                ),
            )
        if backend_id is None and probe_walk is None:
            # OMN-19442: a customer's one declared local model answers a class
            # whose own local rung they did not declare, where the terminus
            # below would otherwise refuse the platform rung the fallback chose.
            backend = resolve_declared_local_model(
                task_type,
                tenant_id=resolved_tenant_id,
                backend=backend,
                house_refs=shipped_house_credential_refs(),
                local_models=local_models_in_order,
            )
            # OMN-17373: a customer key for a provider the platform has no rung
            # on (OpenAI) is not reached by the house-rung substitution. When
            # the rung is still a platform credential and the customer holds a
            # key for any catalogue provider, that provider answers.
            if is_customer_attributed(resolved_tenant_id):
                backend = substitute_any_registered_byok_route(backend)
            # A configured first choice is the candidate the customer guard
            # must inspect. A clean install may have no legacy local/house rung
            # even though its named endpoint is fully configured.
            if model is None:
                chosen_first = first_choice_route(task_type)
                if chosen_first is not None:
                    ladder_fallback = backend
                    backend = chosen_first
            try:
                refuse_undeclared_local_model(
                    tenant_id=resolved_tenant_id,
                    backend=backend,
                    house_refs=shipped_house_credential_refs(),
                )
            except ProtocolConfigurationError as exc:
                # OMN-21305: the refusal reached the caller but left no row, so
                # the Runs page could not show the run. It is recorded first, as
                # the run's one failed terminal, then raised unchanged.
                self._project_refusal(
                    correlation_id=correlation_id,
                    task_type=task_type,
                    endpoint_ref=backend.endpoint_ref,
                    model_id=backend.model_id,
                    prompt=prompt,
                    source_session_id=source_session_id,
                    tenant_id=resolved_tenant_id,
                    failure_message=str(exc),
                    attribution=attribution,
                    trace_id=trace_id,
                    queue_wait_ms=queue_wait_ms,
                    started_monotonic=dispatch_started,
                )
                raise

        # OMN-20844: ``onex delegate --model`` names the model the customer's
        # own key runs for this call. It applies only to their BYOK route, on
        # every attempt that lands on it; a model named for a house or local
        # rung is refused rather than sent somewhere the customer did not mean.
        chosen_route_id: str | None = None
        if model is not None:
            if not _is_customer_byok_route(backend):
                raise ValueError(
                    f"--model {model!r} names a model on your own provider key, "
                    f"but this delegation resolved to {backend.backend_id!r}, "
                    "which is not a customer key route. Pin your key's route "
                    "with --backend-id byok-<provider>."
                )
            chosen_route_id = backend.backend_id

        def _with_model_choice(
            candidate: ModelResolvedDelegationBackend,
        ) -> ModelResolvedDelegationBackend:
            if model is None or candidate.backend_id != chosen_route_id:
                return candidate
            return with_byok_model(candidate, model).model_copy(
                update={
                    "model_id_source": "the caller's --model for this delegation",
                }
            )

        backend = _with_model_choice(backend)

        # OMN-21211: the customer's own local models answer first, in the order
        # they set, then the run takes its ladder, where any key is reached. A
        # pin, a named model and a probe ladder each decide the rung themselves.
        ladder_entry = ladder_fallback or backend
        local_rungs: tuple[ModelResolvedDelegationBackend, ...] = ()
        if backend_id is None and model is None and probe_walk is None:
            local_rungs = registered_local_model_routes(task_type)
            # OMN-21346: the model the developer chose with ``onex models
            # first`` answers before everything else; a failure carries on in
            # the order the run would have taken without a choice.
            if chosen_first is not None:
                local_rungs = (
                    chosen_first,
                    *(
                        rung
                        for rung in (*first_choice_routes(task_type), *local_rungs)
                        if (rung.backend_id, rung.model_id)
                        != (chosen_first.backend_id, chosen_first.model_id)
                    ),
                )
            if local_rungs:
                backend = local_rungs[0]

        # OMN-23413 AC22: the models selected in onex (``onex models``, the TUI's
        # /config) are the only responders. Every way the run moves on stays as
        # it was (local models in order, each key's models, the keys in
        # registration order, retries and known caps), but a responder that is
        # not selected (a built-in tier, a platform key, a rung another tool
        # wrote into the overlay) is passed over as if it were not declared.
        # With nothing selected, the run takes its ladder as before.
        selection: tuple[ModelResolvedDelegationBackend, ...] = ()
        if backend_id is None and model is None and probe_walk is None:
            selection = selected_model_routes(task_type)
        selected_ids = frozenset(route.backend_id for route in selection)
        # OMN-26620 AC97: a local model that failed its last test answers no
        # unpinned run, whichever way the run would have reached it.
        local_skips: tuple[ModelResolvedDelegationBackend, ...] = ()
        if backend_id is None and model is None and probe_walk is None:
            local_skips = skipped_local_model_routes(task_type)
        local_skip_ids = frozenset(route.backend_id for route in local_skips)
        # A selected key may answer on another rung's id (OMN-17373 credential
        # substitution); it is still the developer's own selected key.
        selected_refs = frozenset(
            route.secret_ref for route in selection if route.secret_ref
        )

        def is_selected(candidate: ModelResolvedDelegationBackend) -> bool:
            if candidate.backend_id in local_skip_ids:
                return False
            return not selected_ids or (
                candidate.backend_id in selected_ids
                or (
                    candidate.secret_ref is not None
                    and candidate.secret_ref in selected_refs
                )
            )

        if selection:
            if not is_selected(backend):
                backend = selection[0]
            if not is_selected(ladder_entry):
                rung_ids = {rung.backend_id for rung in local_rungs}
                ladder_entry = next(
                    (r for r in selection if r.backend_id not in rung_ids),
                    backend,
                )

        # OMN-21365: the ladder never sends a request to a rung with no chosen
        # model. A pin, a probe ladder and a caller's --model decide the rung.
        unchosen_skips: list[dict[str, object]] = []

        def not_chosen_reason(
            candidate: ModelResolvedDelegationBackend,
        ) -> str | None:
            if (
                pinned_backend_id is not None
                or probe_walk is not None
                or candidate.backend_id == chosen_route_id
                or not has_no_chosen_model(candidate)
            ):
                return None
            row = resolve_byok_backend_by_id(candidate.backend_id)
            assert row is not None  # has_no_chosen_model matched a catalogue row
            return model_not_chosen_message(row.provider)

        def name_unchosen(
            candidate: ModelResolvedDelegationBackend, reason: str
        ) -> None:
            unchosen_skips.append(
                {
                    "tier": _routing_tier_name(candidate),
                    "backend_id": candidate.backend_id,
                    "model_id": candidate.model_id,
                    "rule": "model_not_chosen",
                    "reason": reason,
                }
            )
            record = _RUNG_SKIPS.get()
            if record is not None:
                record.append(unchosen_skips[-1])

        def resolve_next_backend(
            **kwargs: Any,
        ) -> ModelResolvedDelegationBackend | None:
            tiers_out = set(kwargs.get("excluded_tiers", frozenset()))
            refs_out = set(kwargs.get("excluded_backend_refs", frozenset()))
            for _ in range(_MAX_UNSELECTED_SKIPS):
                found = _resolve_next_selected(
                    **{
                        **kwargs,
                        "excluded_tiers": frozenset(tiers_out),
                        "excluded_backend_refs": frozenset(refs_out),
                    }
                )
                reason = None if found is None else not_chosen_reason(found)
                if found is None or reason is None:
                    return found
                name_unchosen(found, reason)
                tiers_out.add(_routing_tier_name(found))
                refs_out.add(found.backend_id)
            return None

        def _resolve_next_selected(
            **kwargs: Any,
        ) -> ModelResolvedDelegationBackend | None:
            if not selected_ids:
                return self._resolve_next_backend(**kwargs)
            tiers = set(kwargs.pop("excluded_tiers", frozenset()))
            refs = set(kwargs.pop("excluded_backend_refs", frozenset()))
            for _ in range(_MAX_UNSELECTED_SKIPS):
                found = self._resolve_next_backend(
                    excluded_tiers=frozenset(tiers),
                    excluded_backend_refs=frozenset(refs),
                    **kwargs,
                )
                if found is None or is_selected(found):
                    return found
                tiers.add(_routing_tier_name(found))
                refs.add(found.backend_id)
            return None

        def resolve_sibling_backend(
            **kwargs: Any,
        ) -> ModelResolvedDelegationBackend | None:
            refs_out = set(kwargs.get("excluded_backend_refs", frozenset()))
            for _ in range(_MAX_UNSELECTED_SKIPS):
                found = _resolve_sibling_selected(
                    **{**kwargs, "excluded_backend_refs": frozenset(refs_out)}
                )
                reason = None if found is None else not_chosen_reason(found)
                if found is None or reason is None:
                    return found
                name_unchosen(found, reason)
                refs_out.add(found.backend_id)
            return None

        def _resolve_sibling_selected(
            **kwargs: Any,
        ) -> ModelResolvedDelegationBackend | None:
            if not selected_ids:
                return self._resolve_sibling_backend(**kwargs)
            refs = set(kwargs.pop("excluded_backend_refs", frozenset()))
            for _ in range(_MAX_UNSELECTED_SKIPS):
                found = self._resolve_sibling_backend(
                    excluded_backend_refs=frozenset(refs), **kwargs
                )
                if found is None or is_selected(found):
                    return found
                refs.add(found.backend_id)
            return None

        def next_customer_key_route(
            *args: Any, **kwargs: Any
        ) -> ModelResolvedDelegationBackend | None:
            found = next_registered_byok_route(*args, **kwargs)
            return found if found is None or is_selected(found) else None

        def next_chosen_model_route(
            *args: Any, **kwargs: Any
        ) -> ModelResolvedDelegationBackend | None:
            found = next_chosen_model_byok_route(*args, **kwargs)
            return found if found is None or is_selected(found) else None

        def next_local_rung(
            failed: ModelResolvedDelegationBackend,
        ) -> ModelResolvedDelegationBackend | None:
            """The local model after ``failed``, or the ladder after the last one."""
            ids = [rung.backend_id for rung in local_rungs]
            if failed.backend_id not in ids:
                return None
            later = local_rungs[ids.index(failed.backend_id) + 1 :]
            if later:
                return later[0]
            # OMN-22179: the ladder's entry rung is the customer's to run only
            # if it is not a platform-owned key. Falling through to one raised
            # the customer-key refusal over the declared local model's own
            # failure; the run ends on that failure instead.
            if ladder_entry.backend_id in ids or not customer_may_run_backend(
                tenant_id=resolved_tenant_id,
                backend=ladder_entry,
                house_refs=shipped_house_credential_refs(),
            ):
                return None
            return ladder_entry

        # Escalation budget from the task-class contract escalation_policy
        # (OMN-13849). None -> the class declares no budget; fall back to the bus
        # orchestrator's default so both paths escalate the same bounded count.
        # OMN-21212: a probe ladder may climb every rung it names, and no more. It
        # never reads the budget from the routing config, which a host's own bifrost
        # overlay shapes: an overlay the packaged tiers refuse would end the run
        # before its first rung and turn a synthetic probe red on that host alone.
        if probe_walk is not None:
            max_escalations = probe_walk.length - 1
        else:
            declared_escalations = resolve_task_class_max_escalations(task_type)
            max_escalations = (
                _DEFAULT_MAX_ESCALATIONS
                if declared_escalations is None
                else declared_escalations
            )

        # OMN-21267: the developer's local-only or free-only rule. A pin, and a
        # probe ladder, decide the rung themselves and are not narrowed by it.
        scope_rule = (
            read_model_scope()
            if pinned_backend_id is None and probe_walk is None
            else None
        )

        # OMN-26620 AC209: once models are selected in onex, only another one of them
        # can take over. Time is kept back for those alone, not for the ladder's tiers:
        # the only model gets the whole time, and the last of several what is left.
        def identity(route: ModelResolvedDelegationBackend) -> tuple[str, str]:
            # A key may answer on another rung's id (OMN-17373); it is still that key.
            return (route.secret_ref or route.backend_id, route.model_id)

        may_answer = {
            identity(route)
            for route in selection
            if _may_not_get(route, scope_rule) is None
        }
        reached: set[tuple[str, str]] = set()

        # OMN-21214: rung deadlines with a reserve. The chain has the class's
        # execution budget from now. Each rung's attempts (its retries and
        # siblings included) must end by the chain deadline less
        # ``rung_floor_seconds`` for every rung that can still follow, so a slow
        # rung can never eat the time the last rung needs. The rungs that can
        # follow are counted on the ladder this class can reach: its tier_order,
        # cut to ``max_escalations + 1`` and to as many rungs as the budget holds
        # at one floor each, less any rung whose credential is absent (it is
        # never attempted); a pinned run has one rung. The last rung counted
        # gets no cut of its own: the chain deadline is the handler's. A class
        # that declares no floor keeps no reserve. A budget too short for two
        # floors keeps one later rung a floor cut in proportion (OMN-27203).
        rung_floor_seconds = resolve_task_class_rung_floor_seconds(task_type)
        chain_deadline = self._clock() + execution_timeout_seconds
        if pinned_backend_id is not None:
            reachable_rungs = 1
        elif probe_walk is not None:
            reachable_rungs = probe_walk.length
        else:
            try:
                # OMN-23885: only a rung the router would offer this prompt
                # holds any part of the run's time in reserve.
                ladder_length = (
                    len(may_answer)
                    if selection
                    else _offered_rung_count(task_type, prompt)
                )
            except Exception:
                ladder_length = 1
            # Moving on to the next selected model is not an escalation.
            reachable_rungs = max(
                1,
                ladder_length if selection else min(max_escalations + 1, ladder_length),
            )
        if rung_floor_seconds is not None:
            short_floor = (
                _short_run_rung_floor_seconds(
                    task_type,
                    rung_floor_seconds=rung_floor_seconds,
                    execution_timeout_seconds=execution_timeout_seconds,
                )
                if reachable_rungs > 1
                else None
            )
            if short_floor is not None:
                rung_floor_seconds, reachable_rungs = short_floor, 2
            else:
                reachable_rungs = min(
                    reachable_rungs,
                    max(1, execution_timeout_seconds // rung_floor_seconds),
                )

        # Tiers already attempted (excluded from re-selection), mirroring the bus
        # ``excluded_tiers`` set threaded into ``next_eligible_tier``.
        excluded_tiers: set[str] = set()
        # OMN-15803: every backend_id already attempted anywhere in THIS
        # dispatch (transport failure OR quality-gate FAIL), threaded into
        # every escalation hop's ``next_eligible_tier`` call — see
        # ``_resolve_next_backend``'s docstring. Without this, two routing
        # tiers that declare the same concrete backend for a task type made
        # escalation a functional no-op (identical backend+model re-attempted).
        excluded_backend_refs: set[str] = set(local_skip_ids)
        # OMN-21059: every (backend_id, model_id) of a customer key already
        # attempted in THIS dispatch, so the walk through a key's chosen models
        # ends with the list. ``excluded_backend_refs`` cannot say this: it names
        # the key, not the model.
        tried_byok_models: set[tuple[str, str]] = set()
        # OMN-28736: why each model on the customer's own key last gave no answer.
        customer_model_failures: dict[str, EnumChosenModelFailure] = {}
        # OMN-19215: a sibling hop must remember every exhausted quality
        # rejection, including when the intervening sibling fails transport.
        quality_rejected_model_ids: set[str] = set()
        # Cumulative metered spend banked across every attempted tier (OMN-13849):
        # a rejected metered tier's real cost is never dropped (bus
        # ``_bank_attempt_spend`` parity). Projected as the row's cost_usd.
        cumulative_cost_usd = Decimal("0")
        # OMN-20006: ``attempt_usage`` takes what each banked call consumed, on the
        # model that served it, so the usage rows split the run's cost per model.
        # Appended wherever cumulative_cost_usd is, so the two always agree.
        # OMN-17427: the ladder is kept on the request's dispatch progress, so
        # a run the handler's budget cancels still reports every rung settled
        # so far. The list is the port's own, appended in place.
        progress = current_dispatch_progress.get()
        attempts: list[dict[str, object]] = (
            progress.attempts if progress is not None else []
        )
        escalation_count = 0
        # OMN-14220: best authored artifact seen across attempts (highest gate score,
        # non-empty). On a terminal FAILURE the loop below used to return only the
        # LAST attempt's ``result.content`` — which is empty when the final hop is a
        # transport failure (e.g. a 429), so a caller received NOTHING even though an
        # earlier tier authored a correct artifact that merely lost the (false-)
        # rejecting gate. The rejected content was logged (OMN-14004) but never
        # surfaced on the terminal payload. Track the best artifact and return it on
        # failure so a successful authorship is never silently discarded.
        best_content: str = ""
        best_content_score: float = -1.0
        # OMN-28794: the draft's own contract evidence, and the latest reply's.
        best_evidence: ModelDelegationContractEvidence | None = None
        response_contract_evidence: ModelDelegationContractEvidence | None = None
        # OMN-14234 (retry-local / best-of-N): per-free-tier count of $0 re-draft
        # retries already issued. The local coder is non-deterministic (a trivial
        # refactor scored 0.8/0.64/1.0 at the 0.85 bar), so ~2/3 of first drafts
        # escalated to a PAID tier despite local inference being $0. Before
        # escalating off a FREE tier we retry the SAME backend up to its
        # contract-declared ``max_retries`` budget (routing_tiers.yaml; local=2 ->
        # 3 total $0 drafts), lifting the $0 pass-rate before paying. Keyed per tier
        # so each free tier on the ladder gets its own best-of-N budget.
        local_retry_counts: dict[str, int] = {}
        # OMN-20157: same-backend re-issues already spent per customer BYOK
        # route, bounded by the catalogue's ``max_retries`` for that route. A
        # customer's chain has one responder, so a TRANSIENT failure (a 5xx, a
        # timeout, a throttle) is retried on that responder and nowhere else.
        # Before this, the retry was accidental: every house sibling in the tier
        # was re-substituted to the SAME BYOK backend, so one route was asked
        # again once per house rung, for minutes, whatever the failure was.
        byok_retry_counts: dict[str, int] = {}
        # OMN-21213: the distinct deterministic floors this run's answers failed.
        floor_rules_seen: set[tuple[str, ...]] = set()
        # OMN-17427: the handler's budget covers the whole run, not one rung,
        # and each backend's own timeout_ms (300 s for the local rungs) is
        # longer than all of it. One unanswered local try, or a few slow
        # rejected local drafts, used to spend the run before any later rung
        # was tried. The run's deadline is kept here, a rung that may be
        # followed by another leaves the task class's declared reserve for it,
        # and a same-tier re-draft is issued only when it would too.
        run_deadline = self._clock() + execution_timeout_seconds
        next_rung_reserve = _next_rung_reserve_seconds(task_type)
        last_attempt_seconds = 0.0
        # OMN-21310: the escalation level of the last attempt sent, so a rung
        # is checked against its floor when the ladder first reaches it.
        attempted_escalation: int | None = None
        skipped_rungs = _RUNG_SKIPS.get()
        if skipped_rungs is None:
            skipped_rungs = []

        route_skips: list[dict[str, object]] = []

        def end_of_turn(floor: float) -> float | None:
            """When a selected model has to be done; ``None`` when all that is left is its own.

            Each one that waits has a floor of its own, but together they get no more than
            half of the time that is left, and less than half a floor is no turn.
            """
            left = chain_deadline - self._clock()
            kept = min(floor * len(may_answer - reached), left / 2)
            return chain_deadline - kept if kept > floor / 2 else None

        def kept_for_the_next() -> float:
            if selection and may_answer <= reached:
                return 0.0
            return next_rung_reserve

        def redraft_leaves_reserve(wait_seconds: float = 0.0) -> bool:
            remaining = run_deadline - self._clock() - kept_for_the_next()
            return remaining - wait_seconds >= last_attempt_seconds

        # OMN-26620 AC97: the result names each local model left out, and why.
        local_skip_rows: list[dict[str, object]] = [
            {
                "tier": _routing_tier_name(route),
                "backend_id": route.backend_id,
                "model_id": route.model_id,
                "rule": "last_test_failed",
                "reason": (
                    f"local model {route.model_id} skipped: still not answering"
                    if any(
                        not check.back
                        and check.model_id == route.model_id
                        and route.endpoint_ref.startswith(check.base_url + "/")
                        for check in rechecked
                    )
                    else f"local model {route.model_id} skipped: it failed its "
                    "last test; it is used again when a test passes"
                ),
            }
            for route in local_skips
        ]
        skipped_rungs.extend(local_skip_rows)
        local_notes = _LOCAL_NOTES.get()
        if local_notes is not None:
            local_notes.extend(
                f"{check.model_id} is back online" for check in rechecked if check.back
            )
            local_notes.extend(str(row["reason"]) for row in local_skip_rows)
        # OMN-23180: the contract's smallest size band that may reach a paid
        # rung. A pin and a probe ladder decide the rung themselves, as above.
        band_rule_applies = pinned_backend_id is None and probe_walk is None
        request_band = _measured_size_band(
            task_type=task_type,
            prompt=prompt,
            acceptance_criteria=acceptance_criteria,
        )

        def size_band_skip_reason(
            backend: ModelResolvedDelegationBackend,
        ) -> str | None:
            """Why the contract's size-band rule skips ``backend``, or ``None``."""
            if not band_rule_applies or _is_customer_byok_route(backend):
                return None
            rung_is_paid = not (
                is_free_tier(_routing_tier_name(backend))
                or is_free_model(backend, is_local_rung=_is_local_ladder_rung)
            )
            verdict = _ESCALATION_DECIDER.decide_paid_rung(
                ModelPaidRungRequest(
                    rung_is_paid=rung_is_paid,
                    size_band=request_band,
                    paid_from_size_band=resolve_paid_from_size_band(task_type),
                    transitions=resolve_task_class_transitions(task_type),
                )
            )
            return None if verdict.allowed else verdict.reason

        def next_available(
            skipped: ModelResolvedDelegationBackend,
            *,
            quota_skip: bool = False,
        ) -> ModelResolvedDelegationBackend | None:
            """The model the run would have tried after ``skipped``, had it failed."""
            local_next = next_local_rung(skipped)
            if local_next is not None:
                return local_next
            if _is_customer_byok_route(skipped) and model is None:
                chosen_next = next_chosen_model_route(
                    skipped,
                    tried_models=frozenset(tried_byok_models),
                    quota_state=self._quota_snapshot(quota_observations),
                )
                if chosen_next is not None:
                    return chosen_next
            skipped_tier = _routing_tier_name(skipped)
            quota = self._quota_snapshot(quota_observations)
            sibling = resolve_sibling_backend(
                current_tier=skipped_tier,
                task_type=task_type,
                excluded_backend_refs=frozenset(excluded_backend_refs),
                excluded_model_ids=frozenset(quality_rejected_model_ids),
                quota_state=quota,
            )
            if sibling is not None:
                return sibling
            excluded_tiers.add(skipped_tier)
            next_backend = resolve_next_backend(
                current_tier=skipped_tier,
                task_type=task_type,
                excluded_tiers=frozenset(excluded_tiers),
                roi_overlay=roi_overlay,
                excluded_backend_refs=frozenset(excluded_backend_refs),
                spread_key=str(correlation_id),
                quota_state=quota,
            )
            if (
                next_backend is None
                and quota_skip
                and _is_customer_byok_route(skipped)
                and skipped_tier != registered_byok_tier_name()
            ):
                # The same next-key fallback a failed attempt takes when no
                # declared house rung can offer the customer's next provider.
                return next_customer_key_route(
                    skipped,
                    tried_backend_ids=frozenset(excluded_backend_refs),
                    quota_state=quota,
                )
            return next_backend

        # OMN-20172: the one configuration swap per model per request. The swapped
        # configuration applies to the next attempt on that backend and model only.
        config_swap_counts: dict[tuple[str, str], int] = {}
        swapped_configuration: ModelAttemptConfiguration | None = None
        swapped_key: tuple[str, str] | None = None
        # With every selected model skipped there is nothing left to ask: an
        # unselected rung does not stand in (OMN-23413 AC22).
        if local_skips and not selection:
            message = "; ".join(str(row["reason"]) for row in local_skip_rows)
            self._project_refusal(
                correlation_id=correlation_id,
                task_type=task_type,
                endpoint_ref=local_skips[0].endpoint_ref,
                model_id=local_skips[0].model_id,
                prompt=prompt,
                source_session_id=source_session_id,
                tenant_id=resolved_tenant_id,
                failure_message=message,
                attribution=attribution,
                trace_id=trace_id,
                queue_wait_ms=queue_wait_ms,
                started_monotonic=dispatch_started,
                returned_reason=EnumDelegationEndOfLadderReason.NO_RUNG_REACHABLE,
            )
            run_steps.terminal(
                succeeded=False,
                backend_id=local_skips[0].backend_id,
                model_id=local_skips[0].model_id,
            )
            return {
                "status": "failed",
                "content": "",
                "delegated_to": local_skips[0].endpoint_ref,
                "model_name": local_skips[0].model_id,
                "quality_gate_passed": False,
                "quality_score": 0.0,
                "quality_gates_failed": [message],
                "error_message": message,
                "delegation_latency_ms": 0,
                "input_tokens": 0,
                "output_tokens": 0,
                "total_tokens": 0,
                "correlation_id": str(correlation_id),
                "escalation_count": 0,
                "cost_usd": 0.0,
                "attempts": attempts,
                # OMN-23165: no model could be called, so the caller does the
                # task; these two facts are how the handler knows it.
                "attempts_count": 0,
                "terminal_failure_reason": (
                    EnumDelegationEndOfLadderReason.NO_RUNG_REACHABLE.value
                ),
                "skipped_rungs": list(skipped_rungs),
                "provenance": None,
            }

        # OMN-26044: once a reply held nothing but the request's own rules
        # repeated, every later attempt is sent without them, so the retry or
        # the next rung answers the prompt instead of the rules.
        state_acceptance_directives = True
        # OMN-28277: set once, when the last rung spent its budget thinking.
        thinking_off = False
        # OMN-15808: the checks the latest attempt the gate refused had failed.
        refused_checks: tuple[str, ...] = ()
        while True:
            reached.add(identity(backend))
            attempt_temperature, attempt_max_tokens = temperature, max_tokens
            if swapped_configuration is not None and swapped_key == (
                backend.backend_id,
                backend.model_id,
            ):
                if swapped_configuration.temperature is not None:
                    attempt_temperature = swapped_configuration.temperature
                if swapped_configuration.max_tokens is not None:
                    attempt_max_tokens = swapped_configuration.max_tokens
            # OMN-19987: a backend chosen for this pass is a routing decision;
            # a retry on the backend already chosen is not a new one.
            run_steps.routing(
                backend_id=backend.backend_id,
                model_id=backend.model_id,
                tier=_routing_tier_name(backend),
                candidates=_route_candidates(task_type, excluded_tiers),
            )
            # OMN-21267: a model outside the developer's rule is not sent and is
            # not an attempt. It is named under ``skipped_rungs`` with its
            # reason and the run moves on; a rule that leaves no model refuses
            # the run before any provider call.
            scope_reason = model_scope_skip_reason(
                backend, scope_rule, is_local_rung=_is_local_ladder_rung
            )
            quota_block = quota_block_for_backend(
                self._quota_snapshot(quota_observations),
                endpoint_url=backend.endpoint_ref,
                api_key_ref=backend.secret_ref,
                model_name=backend.model_id,
            )
            # A pin may probe an unreachable host, as before, but never spend
            # a provider quota known to be exhausted. Check the resolved key:
            # house-rung selection can precede local credential substitution.
            if (
                quota_block is not None
                and quota_block.disposition == HOST_UNREACHABLE_DISPOSITION
                and (pinned_backend_id is not None or probe_walk is not None)
            ):
                quota_block = None
            skip_rule: str = (
                scope_rule
                if scope_rule is not None and scope_reason is not None
                else "provider_quota"
            )
            route_skip_reason = scope_reason
            if route_skip_reason is None:
                route_skip_reason = not_chosen_reason(backend)
                if route_skip_reason is not None:
                    skip_rule = "model_not_chosen"
            # OMN-26620 AC201: a follow-up is not sent to a provider that did not
            # give the answers before it.
            if route_skip_reason is None:
                route_skip_reason = earlier_answers_skip_reason(
                    backend,
                    task_context.given(),
                    is_local_rung=_is_local_ladder_rung,
                )
                if route_skip_reason is not None:
                    skip_rule = "earlier_answers"
            # OMN-23511: a probe rung that declares its credential absent is
            # never attempted -- no provider call, the same skip production
            # takes for a rung whose credential has no value (OMN-23170).
            if (
                route_skip_reason is None
                and probe_walk is not None
                and probe_walk.credential_absent(backend.backend_id)
            ):
                route_skip_reason = (
                    f"credential absent: probe rung {backend.backend_id} "
                    "declares no credential"
                )
                skip_rule = EnumEscalationCause.CREDENTIAL_MISSING.value
            if route_skip_reason is None:
                route_skip_reason = size_band_skip_reason(backend)
                if route_skip_reason is not None:
                    skip_rule = EnumEscalationCause.SIZE_BAND_BELOW_PAID.value
            if route_skip_reason is None and quota_block is not None:
                route_skip_reason = (
                    f"provider quota exhausted: {quota_block.provider_id}; "
                    f"blocked_until={quota_block.blocked_until}; {quota_block.reason}"
                )
            if skip_rule is not None and route_skip_reason is not None:
                route_skip: dict[str, object] = {
                    "tier": _routing_tier_name(backend),
                    "backend_id": backend.backend_id,
                    "model_id": backend.model_id,
                    "rule": skip_rule,
                    "reason": route_skip_reason,
                }
                route_skips.append(route_skip)
                skipped_rungs.append(route_skip)
                logger.info(
                    "LocalDelegationDispatch: %s task_type=%s correlation=%s",
                    route_skip_reason,
                    task_type,
                    correlation_id,
                )
                excluded_backend_refs.add(backend.backend_id)
                tried_byok_models.add((backend.backend_id, backend.model_id))
                may_skip = len(route_skips) < 64 and (
                    skip_rule != "provider_quota"
                    or (pinned_backend_id is None and not no_escalation)
                )
                next_route = (
                    next_available(
                        backend,
                        quota_skip=skip_rule
                        in ("provider_quota", "model_not_chosen", "earlier_answers"),
                    )
                    if may_skip
                    else None
                )
                if next_route is not None:
                    backend = _with_model_choice(next_route)
                    continue
                if skip_rule == "model_not_chosen" and not attempts:
                    # Nothing could be called: the run ends naming the missing
                    # choice, with no attempt recorded and no request sent.
                    self._project_refusal(
                        correlation_id=correlation_id,
                        task_type=task_type,
                        endpoint_ref=backend.endpoint_ref,
                        model_id=backend.model_id,
                        prompt=prompt,
                        source_session_id=source_session_id,
                        tenant_id=resolved_tenant_id,
                        failure_message=route_skip_reason,
                        attribution=attribution,
                        trace_id=trace_id,
                        queue_wait_ms=queue_wait_ms,
                        started_monotonic=dispatch_started,
                        returned_reason=EnumDelegationEndOfLadderReason.NO_RUNG_REACHABLE,
                    )
                    run_steps.terminal(
                        succeeded=False,
                        backend_id=backend.backend_id,
                        model_id=backend.model_id,
                    )
                    return {
                        "status": "failed",
                        "content": "",
                        "delegated_to": backend.endpoint_ref,
                        "model_name": backend.model_id,
                        "quality_gate_passed": False,
                        "quality_score": 0.0,
                        "quality_gates_failed": [route_skip_reason],
                        "error_message": route_skip_reason,
                        "delegation_latency_ms": 0,
                        "input_tokens": 0,
                        "output_tokens": 0,
                        "total_tokens": 0,
                        "correlation_id": str(correlation_id),
                        "escalation_count": 0,
                        "cost_usd": 0.0,
                        "attempts": attempts,
                        "attempts_count": 0,
                        "terminal_failure_reason": (
                            EnumDelegationEndOfLadderReason.NO_RUNG_REACHABLE.value
                        ),
                        "skipped_rungs": list(skipped_rungs),
                        "provenance": None,
                    }
                stays = [s for s in route_skips if s["rule"] == "earlier_answers"]
                if stays:  # so it can be said that without its + others may be asked
                    skip_rule = "earlier_answers"
                    route_skip_reason = str(stays[-1]["reason"])
                route_refused = (
                    model_scope_refusal(scope_rule, route_skips)
                    if scope_rule is not None and skip_rule == scope_rule
                    else ProtocolConfigurationError(route_skip_reason)
                )
                if not attempts:
                    self._project_refusal(
                        correlation_id=correlation_id,
                        task_type=task_type,
                        endpoint_ref=backend.endpoint_ref,
                        model_id=backend.model_id,
                        prompt=prompt,
                        source_session_id=source_session_id,
                        tenant_id=resolved_tenant_id,
                        failure_message=str(route_refused),
                        attribution=attribution,
                        trace_id=trace_id,
                        queue_wait_ms=queue_wait_ms,
                        started_monotonic=dispatch_started,
                    )
                    raise route_refused
                # A follow-up that a model did get, and that failed there, ends with
                # that failure: the ones passed over after it did not cause it. One
                # that was over a model's input budget was not sent there.
                why = str(route_refused)
                if skip_rule == "earlier_answers":
                    sent = [a for a in attempts if "input_token_budget" not in a]
                    why = str(sent[-1]["error_message"] or why) if sent else why
                if refused_checks:
                    why = f"{why}; failed_checks={','.join(refused_checks)}"
                _settle_final_rung_as_terminate(attempts)
                run_steps.terminal(
                    succeeded=False,
                    backend_id=backend.backend_id,
                    model_id=backend.model_id,
                )
                return {
                    "status": "failed",
                    "content": best_content,
                    **TERMINAL_EVIDENCE.handle(
                        draft=best_content,
                        draft_evidence=best_evidence,
                        latest_evidence=response_contract_evidence,
                    ),
                    "delegated_to": backend.endpoint_ref,
                    "model_name": backend.model_id,
                    "quality_gate_passed": False,
                    "quality_score": 0.0,
                    "quality_gates_failed": [why],
                    "error_message": why,
                    "delegation_latency_ms": 0,
                    "input_tokens": 0,
                    "output_tokens": 0,
                    "total_tokens": 0,
                    "correlation_id": str(correlation_id),
                    "escalation_count": escalation_count,
                    "cost_usd": float(cumulative_cost_usd),
                    "attempts": attempts,
                    "skipped_rungs": list(skipped_rungs),
                    "provenance": (
                        provenance.model_dump(mode="json")
                        if provenance is not None
                        else None
                    ),
                }
            # OMN-17434: the single point on this bus-less port where a
            # backend becomes EXECUTABLE — the initial resolution (pinned or
            # tier-derived), every escalation hop, and every same-tier retry
            # all pass through here before the effect is handed a credential.
            # This port never calls ``delta()``, so the OMN-17082 terminus
            # inside the routing authority does not cover it; the same guard
            # is applied here, on the CUSTOMER_LOCAL surface: a customer's
            # uncredentialed local rung is the honest terminus (nothing of
            # OmniNode's is involved on their own machine), a house-credentialed
            # backend is a typed refusal, and house/untenanted work is untouched.
            enforce_customer_key_terminus(
                tenant_id=resolved_tenant_id,
                task_type=task_type,
                correlation_id=correlation_id,
                surface=EnumDelegationSurface.CUSTOMER_LOCAL,
                api_key_ref=backend.secret_ref,
                api_key_env=backend.api_key_env,
                backend_ref=backend.backend_id,
                house_refs=shipped_house_credential_refs(),
            )

            # OMN-18297: input budget, checked BEFORE the call. A prompt above
            # this backend's contract-declared ``max_grounded_input_tokens`` is
            # not sent to it and is NOT truncated to fit -- truncating would
            # silently answer a different question, which is how a summary comes
            # back confidently citing pull requests the trimmed input never
            # contained. The ladder escalates instead; the receipt carries both
            # the budget and the measured input so the hop is attributable.
            measured_input_tokens = measure_grounding_input_tokens(
                task_context.with_context(prompt, task_context.given())
            )
            grounding_budget = resolve_backend_grounding_budget(
                backend.backend_id, task_type
            )
            if (
                grounding_budget is not None
                and measured_input_tokens > grounding_budget
            ):
                current_tier = _routing_tier_name(backend)
                over_budget_message = (
                    f"input {measured_input_tokens} tokens exceeds backend "
                    f"{backend.backend_id}'s declared grounding budget of "
                    f"{grounding_budget} tokens; escalating rather than "
                    f"truncating. This is a GROUNDING budget, not the model's "
                    f"context window -- the prompt fits the window and would "
                    f"have been answered, ungrounded."
                )
                run_steps.provider_call(
                    started_at=datetime.now(UTC),
                    duration_ms=None,
                    backend_id=backend.backend_id,
                    model_id=backend.model_id,
                    failure_cause=EnumDelegationFailureClass.CONTEXT_TOO_LARGE.value,
                    reason=f"not sent: {over_budget_message}",
                )
                attempts.append(
                    {
                        "tier": current_tier,
                        "backend_id": backend.backend_id,
                        "model_id": backend.model_id,
                        "substituted_from_backend_id": (
                            backend.substituted_from_backend_id
                        ),
                        "quality_gate_passed": False,
                        "quality_score": None,
                        "cost_usd": 0.0,
                        # OMN-22224: never sent, so it took no provider time.
                        "duration_ms": 0,
                        "failure_class": (
                            EnumDelegationFailureClass.CONTEXT_TOO_LARGE.value
                        ),
                        "error_message": over_budget_message,
                        "host": endpoint_host(backend.endpoint_ref),
                        # OMN-20168: what this rung was sent with, and the request's band.
                        "configuration": _attempt_configuration(
                            backend,
                            max_tokens=attempt_max_tokens,
                            temperature=attempt_temperature,
                        ),
                        "size_band": attempt_size_band,
                        "acceptance_decision": (
                            EnumDelegationAcceptanceDecision.CLIMB.value
                        ),
                        "acceptance_reason": (
                            EnumDelegationAcceptanceReason.PROVIDER_CALL_FAILED.value
                        ),
                        "input_tokens_measured": measured_input_tokens,
                        "input_token_budget": grounding_budget,
                    }
                )
                logger.info(
                    "LocalDelegationDispatch: over-grounding-budget task_type=%s "
                    "tier=%s backend=%s measured=%d budget=%d correlation=%s",
                    task_type,
                    current_tier,
                    backend.backend_id,
                    measured_input_tokens,
                    grounding_budget,
                    correlation_id,
                )
                excluded_tiers.add(current_tier)
                excluded_backend_refs.add(backend.backend_id)
                over_budget_next: ModelResolvedDelegationBackend | None = None
                if pinned_backend_id is None and escalation_count < max_escalations:
                    over_budget_next = resolve_next_backend(
                        current_tier=current_tier,
                        task_type=task_type,
                        excluded_tiers=frozenset(excluded_tiers),
                        roi_overlay=roi_overlay,
                        excluded_backend_refs=frozenset(excluded_backend_refs),
                        spread_key=str(correlation_id),
                        quota_state=self._quota_snapshot(quota_observations),
                    )
                if over_budget_next is None:
                    _settle_final_rung_as_terminate(attempts)
                    # No rung can hold this input. Terminal FAILED naming the
                    # budget and the measurement -- never a silent truncation.
                    #
                    # OMN-18696 (second pass): deliberately does NOT attach a
                    # withheld-credential refusal, unlike the two terminals
                    # below. ``credential_withheld_rung`` probes selection with
                    # a 0-token estimate, so it cannot tell whether the rung it
                    # names would have held THIS input -- and a run that failed
                    # on a context ceiling must not be told its problem is a
                    # missing key. Widening it here means giving the query the
                    # real token estimate first, not adding the call.
                    run_steps.terminal(
                        succeeded=False,
                        backend_id=backend.backend_id,
                        model_id=backend.model_id,
                    )
                    return {
                        "status": "failed",
                        "content": best_content,
                        **TERMINAL_EVIDENCE.handle(
                            draft=best_content,
                            draft_evidence=best_evidence,
                            latest_evidence=response_contract_evidence,
                        ),
                        "delegated_to": backend.endpoint_ref,
                        "model_name": backend.model_id,
                        "quality_gate_passed": False,
                        "quality_score": 0.0,
                        "quality_gates_failed": [over_budget_message],
                        "delegation_latency_ms": 0,
                        "input_tokens": 0,
                        "output_tokens": 0,
                        "total_tokens": 0,
                        "correlation_id": str(correlation_id),
                        "escalation_count": escalation_count,
                        "cost_usd": float(cumulative_cost_usd),
                        "attempts": attempts,
                        "provenance": (
                            provenance.model_dump(mode="json")
                            if provenance is not None
                            else None
                        ),
                        **_pinned_failure_fields(
                            pinned_backend_id, over_budget_message
                        ),
                    }
                escalation_count += 1
                backend = _with_model_choice(over_budget_next)
                continue
            if progress is not None:
                progress.escalation_count = escalation_count
                progress.cost_usd = float(cumulative_cost_usd)
            rung_deadline_at: float | None = None
            rungs_after = max(0, reachable_rungs - 1 - escalation_count)
            least_turn: float | None = rung_floor_seconds
            if selection and rung_floor_seconds is not None:
                least_turn = rung_floor_seconds / 2
                rung_deadline_at = end_of_turn(rung_floor_seconds)
            elif rung_floor_seconds is not None and rungs_after > 0:
                rung_deadline_at = chain_deadline - rung_floor_seconds * rungs_after
            # OMN-21310: a rung reached with less than its floor left, or an
            # attempt with less usable time than one needs, is not sent and is
            # not recorded as an attempt of its model. It is named under
            # ``skipped_rungs`` and the ladder moves on; the rung after it
            # keeps one more floor of the chain. The first attempt of a run
            # is never skipped for the floor: it is what the budget is for.
            skip_now = self._clock()
            skip_reason: str | None = None
            if least_turn is not None:
                rung_left = (
                    rung_deadline_at if rung_deadline_at is not None else chain_deadline
                ) - skip_now
                if (
                    attempted_escalation is not None
                    and attempted_escalation != escalation_count
                    and rung_left < least_turn
                ):
                    skip_reason = (
                        f"rung skipped before dispatch: {rung_left:.1f}s left "
                        f"for {backend.backend_id}, under the "
                        f"{least_turn:g}s rung floor"
                    )
                elif (
                    rung_deadline_at is not None
                    or (selection and attempted_escalation is not None)
                ) and (
                    rung_left
                    - _DISPATCH_TIMEOUT_BUFFER_SECONDS
                    - _EFFECT_PROCESS_TERMINATE_GRACE_SECONDS
                    < _MIN_ATTEMPT_SECONDS
                ):
                    skip_reason = (
                        f"rung skipped before dispatch: {rung_left:.1f}s left "
                        f"for {backend.backend_id}, too little for one attempt "
                        "before its rung deadline"
                    )
                if skip_reason is not None:
                    current_tier = _routing_tier_name(backend)
                    skipped_rungs.append(
                        {
                            "tier": current_tier,
                            "backend_id": backend.backend_id,
                            "model_id": backend.model_id,
                            "seconds_left": round(max(0.0, rung_left), 1),
                            "rung_floor_seconds": rung_floor_seconds,
                            "reason": skip_reason,
                        }
                    )
                    logger.info(
                        "LocalDelegationDispatch: %s task_type=%s tier=%s "
                        "correlation=%s",
                        skip_reason,
                        task_type,
                        current_tier,
                        correlation_id,
                    )
                    excluded_tiers.add(current_tier)
                    excluded_backend_refs.add(backend.backend_id)
                    skip_next: ModelResolvedDelegationBackend | None = None
                    if pinned_backend_id is None and escalation_count < max_escalations:
                        skip_next = resolve_next_backend(
                            current_tier=current_tier,
                            task_type=task_type,
                            excluded_tiers=frozenset(excluded_tiers),
                            roi_overlay=roi_overlay,
                            excluded_backend_refs=frozenset(excluded_backend_refs),
                            spread_key=str(correlation_id),
                            quota_state=self._quota_snapshot(quota_observations),
                        )
                    if skip_next is None:
                        # Every rung left was reached too late. The run ends
                        # with the typed cause ``timeout``: the chain's budget
                        # is what decided it, not any provider.
                        _settle_final_rung_as_terminate(attempts)
                        skipped_message = "delegation chain budget spent: " + "; ".join(
                            str(skip["reason"]) for skip in skipped_rungs
                        )
                        run_steps.terminal(
                            succeeded=False,
                            backend_id=backend.backend_id,
                            model_id=backend.model_id,
                        )
                        return {
                            "status": "failed",
                            "content": best_content,
                            **TERMINAL_EVIDENCE.handle(
                                draft=best_content,
                                draft_evidence=best_evidence,
                                latest_evidence=response_contract_evidence,
                            ),
                            "delegated_to": backend.endpoint_ref,
                            "model_name": backend.model_id,
                            "quality_gate_passed": False,
                            "quality_score": 0.0,
                            "quality_gates_failed": [skipped_message],
                            "error_message": skipped_message,
                            "terminal_failure_cause": (
                                EnumDelegationTerminalFailureCause.TIMEOUT.value
                            ),
                            "delegation_latency_ms": 0,
                            "input_tokens": 0,
                            "output_tokens": 0,
                            "total_tokens": 0,
                            "correlation_id": str(correlation_id),
                            "escalation_count": escalation_count,
                            "cost_usd": float(cumulative_cost_usd),
                            "attempts": attempts,
                            "skipped_rungs": list(skipped_rungs),
                            "provenance": (
                                provenance.model_dump(mode="json")
                                if provenance is not None
                                else None
                            ),
                        }
                    escalation_count += 1
                    backend = _with_model_choice(skip_next)
                    continue
            attempted_escalation = escalation_count
            attempt_started = self._clock()
            attempt_budget = run_deadline - attempt_started
            if pinned_backend_id is None and escalation_count < max_escalations:
                with_reserve = attempt_budget - kept_for_the_next()
                # A rung left less than the reserve is the last one the run
                # can afford, so it gets what is left rather than nothing.
                # A selected model gives up nothing of its own floor for the reserve.
                floor = rung_floor_seconds if selection else None
                if with_reserve >= (floor or _MIN_RUNG_SECONDS):
                    attempt_budget = with_reserve
            attempt_outcome = await self._run_single_attempt(
                attempt_budget_seconds=attempt_budget,
                backend=backend,
                deadline_at=rung_deadline_at,
                prompt=prompt,
                task_type=task_type,
                correlation_id=correlation_id,
                max_tokens=attempt_max_tokens,
                quality_contract_mode=quality_contract_mode,
                acceptance_criteria=acceptance_criteria,
                response_contract=response_contract,
                # OMN-15482: the caller's completion-shaping parameters apply to
                # EVERY attempt, including escalation hops -- a temperature or a
                # system role that silently reverted to the default after the
                # first retry would be the same fidelity defect, just harder to
                # observe.
                system_prompt=system_prompt,
                temperature=attempt_temperature,
                response_format=response_format,
                run_steps=run_steps,
                # OMN-21077: every rung's answer is tested, not only the first.
                named_tests=named_tests,
                state_acceptance_directives=state_acceptance_directives,
                thinking_off=thinking_off,
            )
            if (
                attempt_outcome.gate_result is not None
                and ECHO_ONLY_GATE_FAILURE_REASON
                in attempt_outcome.gate_result.failure_reasons
            ):
                state_acceptance_directives = False
            _settle_in_flight_attempt(progress, attempt_outcome)
            backend = attempt_outcome.recorded_backend(backend)
            last_attempt_seconds = self._clock() - attempt_started

            # A hard transport/timeout failure: classify retryable vs terminal and,
            # when retryable, route through the SAME up-tier escalation the
            # quality-gate FAIL branch uses below (OMN-13943) — mirroring the bus
            # orchestrator's ``_should_escalate_inference_error`` posture (retry
            # unless PROVEN non-retryable). Only a non-retryable failure_class, or
            # an exhausted/unreachable escalation ladder, terminates FAILED without
            # trying a higher tier. This is what makes a GLM RATE_LIMITED (429)
            # transparently fall through to the next tier instead of terminating
            # the whole ``onex delegate`` call.
            transport_result: ModelLlmDelegationCallResult
            transport_failure_class: EnumDelegationFailureClass | None
            transport_failure_message: str
            transport_is_failure: bool
            if (
                attempt_outcome.failure_message is not None
                and attempt_outcome.result is None
            ):
                assert attempt_outcome.timeout_result is not None
                transport_result = attempt_outcome.timeout_result
                transport_failure_class = EnumDelegationFailureClass.TIMEOUT
                transport_failure_message = attempt_outcome.failure_message
                transport_is_failure = True
            else:
                assert attempt_outcome.result is not None
                transport_result = attempt_outcome.result
                if not transport_result.success:
                    transport_failure_class = transport_result.failure_class
                    transport_failure_message = (
                        transport_result.error_message or "delegation call failed"
                    )
                    transport_is_failure = True
                else:
                    transport_failure_class = None
                    transport_failure_message = ""
                    transport_is_failure = False
            self._deliver_quota_observation(transport_result, quota_observations)

            if transport_is_failure:
                current_tier = _routing_tier_name(backend)
                excluded_backend_refs.add(backend.backend_id)

                # OMN-20157: a customer's own route is retried only on itself and
                # only for a transient failure, within its declared budget. A
                # typed refusal about the account terminalises it, and so does
                # one about the last model on their list (OMN-28736): there is
                # no house fallback for a customer (INV-068).
                customer_route = _is_customer_byok_route(backend)
                # OMN-25506: a customer's own key the provider refused states
                # the typed reason, never the provider's sentence.
                if (
                    customer_route
                    and transport_failure_class
                    is EnumDelegationFailureClass.PROVIDER_AUTH_FAILED
                ):
                    transport_failure_message = CUSTOMER_PROVIDER_KEY_REJECTED_MESSAGE
                typed_refusal = (
                    transport_failure_class in _TYPED_ACCOUNT_OR_MODEL_REFUSALS
                )
                # OMN-21059: the customer chose more than one model for this
                # key. The next one in their order answers before any other
                # responder; it stays on the same key, so it is not an
                # escalation. A model the caller named is never swapped.
                tried_byok_models.add((backend.backend_id, backend.model_id))
                untried_chosen_model: ModelResolvedDelegationBackend | None = None
                if customer_route:
                    customer_model_failures[backend.model_id] = CUSTOMER_MODEL_LIST.why(
                        transport_failure_class, transport_failure_message
                    )
                    if model is None:
                        untried_chosen_model = next_chosen_model_route(
                            backend,
                            tried_models=frozenset(tried_byok_models),
                            quota_state=self._quota_snapshot(quota_observations),
                        )
                # OMN-21213: the class's declared lists decide the transition.
                transport_cause = LOCAL_TRANSPORT_CAUSE.handle(
                    transport_failure_class,
                    retryable=_is_retryable_transport_failure(transport_failure_class),
                    customer_route=customer_route,
                    typed_refusal=typed_refusal,
                    error_message=transport_failure_message,
                    next_chosen_model_untried=untried_chosen_model is not None,
                    chosen_model_failure=customer_model_failures.get(backend.model_id),
                )
                spent = byok_retry_counts.get(backend.backend_id, 0)
                rung_retry_budget = 0
                retry_wait = 0.0
                if customer_route:
                    budget = byok_backend_max_retries(backend.backend_id) or 0
                    retry_wait = byok_backend_retry_wait_seconds(backend.backend_id)
                    quota_block = quota_block_for_backend(
                        self._quota_snapshot(quota_observations),
                        endpoint_url=backend.endpoint_ref,
                        api_key_ref=backend.secret_ref,
                        model_name=backend.model_id,
                    )
                    # A declared retry budget does not create capacity before
                    # the provider's reset. Spend no retry on a blocked route.
                    if (
                        quota_block is None
                        and spent < budget
                        and redraft_leaves_reserve(retry_wait)
                    ):
                        rung_retry_budget = budget
                transport_transition = self._decide_transition(
                    transport_cause,
                    task_type=task_type,
                    pinned=pinned_backend_id is not None,
                    retries_on_rung=spent,
                    rung_retry_budget=rung_retry_budget,
                )
                byok_same_backend_retry = (
                    transport_transition.kind is EnumTransitionKind.RETRY
                )
                if byok_same_backend_retry:
                    byok_retry_counts[backend.backend_id] = spent + 1
                may_move_on = transport_transition.kind is EnumTransitionKind.MOVE

                # OMN-21211: a local model the customer declared is followed by
                # their next one, and the last by the run's ladder. Not an
                # escalation: the run has not left the customer's own order.
                local_next = next_local_rung(backend) if may_move_on else None
                if local_next is not None:
                    cumulative_cost_usd += transport_result.actual_cost_usd
                    attempt_usage.append(
                        _AttemptUsage.of(transport_result, backend=backend)
                    )
                    attempts.append(
                        _local_rung_attempt(
                            backend,
                            transport_result,
                            transport_failure_class,
                            transport_failure_message,
                            configuration=_attempt_configuration(
                                backend,
                                max_tokens=attempt_max_tokens,
                                temperature=attempt_temperature,
                            ),
                            size_band=attempt_size_band,
                        )
                    )
                    _record_transition(
                        attempts[-1],
                        _moved(transport_transition, EnumMoveKind.MODEL_MOVE),
                    )
                    logger.info(
                        "LocalDelegationDispatch: local model fall-through "
                        "task_type=%s backend=%s -> backend=%s on transport "
                        "failure_class=%s correlation=%s",
                        task_type,
                        backend.backend_id,
                        local_next.backend_id,
                        transport_failure_class,
                        correlation_id,
                    )
                    backend = local_next
                    continue

                next_chosen_model = untried_chosen_model if may_move_on else None

                # OMN-13640: exclude the BACKEND first, and only give up on the
                # TIER once the routing authority reports it has no untried
                # backend left for this task class. Excluding the tier on the
                # first backend failure — what this did before — made every
                # healthy sibling in it unreachable, which is how a Gemini
                # free-tier 429 terminated the whole delegation while the same
                # tier's GLM rung sat untried.
                transport_sibling: ModelResolvedDelegationBackend | None = None
                if may_move_on and next_chosen_model is None:
                    transport_sibling = resolve_sibling_backend(
                        current_tier=current_tier,
                        task_type=task_type,
                        excluded_backend_refs=frozenset(excluded_backend_refs),
                        excluded_model_ids=frozenset(quality_rejected_model_ids),
                        quota_state=self._quota_snapshot(quota_observations),
                    )
                if (
                    transport_sibling is None
                    and not byok_same_backend_retry
                    and next_chosen_model is None
                ):
                    excluded_tiers.add(current_tier)

                escalated_backend: ModelResolvedDelegationBackend | None = None
                if (
                    transport_sibling is None
                    and next_chosen_model is None
                    and may_move_on
                    and self._decide_transition(
                        transport_cause,
                        task_type=task_type,
                        escalation_count=escalation_count,
                        max_escalations=max_escalations,
                    ).kind
                    is EnumTransitionKind.MOVE
                ):
                    escalated_backend = resolve_next_backend(
                        current_tier=current_tier,
                        task_type=task_type,
                        excluded_tiers=frozenset(excluded_tiers),
                        roi_overlay=roi_overlay,
                        excluded_backend_refs=frozenset(excluded_backend_refs),
                        spread_key=str(correlation_id),
                        quota_state=self._quota_snapshot(quota_observations),
                    )

                # OMN-20844: the ladder offers no new responder, and the
                # customer holds another key. That key answers next; it is a
                # sideways hop like a sibling, never a house fallback.
                next_customer_key: ModelResolvedDelegationBackend | None = None
                if (
                    customer_route
                    and current_tier != registered_byok_tier_name()
                    and may_move_on
                    and transport_sibling is None
                    and escalated_backend is None
                    and next_chosen_model is None
                ):
                    next_customer_key = next_customer_key_route(
                        backend,
                        tried_backend_ids=frozenset(excluded_backend_refs),
                        quota_state=self._quota_snapshot(quota_observations),
                    )

                # A transport failure never runs the quality gate, so bank its
                # (typically zero) metered cost directly — mirrors the
                # post-success banking below without requiring a gate verdict.
                cumulative_cost_usd += transport_result.actual_cost_usd
                attempt_usage.append(
                    _AttemptUsage.of(transport_result, backend=backend)
                )
                attempts.append(
                    {
                        "tier": current_tier,
                        "backend_id": backend.backend_id,
                        "model_id": backend.model_id,
                        "substituted_from_backend_id": (
                            backend.substituted_from_backend_id
                        ),
                        "quality_gate_passed": False,
                        "quality_score": None,
                        "cost_usd": float(transport_result.actual_cost_usd),
                        # OMN-22474: the key this call ran on (customer keys only survive).
                        "secret_ref": transport_result.secret_ref,
                        # OMN-27099: the key slots tried, by name (never a value).
                        **slot_receipt_fields(
                            backend.credential_refs, transport_result
                        ),
                        # OMN-22224: the call's measured time (a timeout carries
                        # the time spent before the bound ended it).
                        "duration_ms": transport_result.latency_ms,
                        # OMN-20717: whether this rung's cost was measured.
                        "usage_source": transport_result.cost_usage_source.value,
                        "failure_class": (
                            transport_failure_class.value
                            if transport_failure_class is not None
                            else None
                        ),
                        # OMN-20154: which provider this rung called and what
                        # it answered, the same facts the bus path records.
                        "provider_id": _attempt_provider_id(backend.endpoint_ref),
                        "host": endpoint_host(backend.endpoint_ref),
                        # OMN-20168: what this rung was sent with, and the request's band.
                        "configuration": _attempt_configuration(
                            backend,
                            max_tokens=attempt_max_tokens,
                            temperature=attempt_temperature,
                        ),
                        "size_band": attempt_size_band,
                        "http_status": transport_result.http_status,
                        "provider_code": transport_result.provider_code,
                        # OMN-14063: surface WHY this tier was skipped (e.g. "endpoint
                        # ... failed health probe") on the attempt record itself, not
                        # only in the capture-file log line — a local->cloud escalation
                        # must be visible to the caller of ModelDelegateSkillResponse,
                        # not just an operator grepping logs after the fact.
                        "error_message": transport_failure_message,
                        # OMN-16932: the call never produced a response, so no
                        # accept/climb verdict was reachable. Typed as CLIMB /
                        # PROVIDER_CALL_FAILED rather than borrowed from the
                        # quality vocabulary, matching the bus path's record for
                        # the same situation.
                        "acceptance_decision": (
                            EnumDelegationAcceptanceDecision.CLIMB.value
                        ),
                        "acceptance_reason": (
                            EnumDelegationAcceptanceReason.PROVIDER_CALL_FAILED.value
                        ),
                    }
                )
                _record_endpoint_source(attempts[-1], backend)

                _record_transition(
                    attempts[-1],
                    transport_transition
                    if byok_same_backend_retry
                    else _moved(transport_transition, EnumMoveKind.MODEL_MOVE)
                    if next_chosen_model is not None
                    else _moved(transport_transition, EnumMoveKind.SIBLING_FALLBACK)
                    if transport_sibling is not None
                    else _moved(transport_transition, EnumMoveKind.TIER_CLIMB)
                    if escalated_backend is not None
                    else _moved(transport_transition, EnumMoveKind.KEY_MOVE)
                    if next_customer_key is not None
                    else self._decide_transition(
                        transport_cause,
                        task_type=task_type,
                        pinned=pinned_backend_id is not None,
                        escalation_count=escalation_count,
                        max_escalations=max_escalations,
                        next_rung_available=False,
                    ),
                )

                if byok_same_backend_retry:
                    logger.info(
                        "LocalDelegationDispatch: customer route retry "
                        "task_type=%s backend=%s re-issue %d/%d on transport "
                        "failure_class=%s correlation=%s reason=%s",
                        task_type,
                        backend.backend_id,
                        byok_retry_counts[backend.backend_id],
                        byok_backend_max_retries(backend.backend_id) or 0,
                        transport_failure_class,
                        correlation_id,
                        transport_failure_message,
                    )
                    if retry_wait > 0:
                        # OMN-23176: the provider's throttle window outlasts a
                        # back-to-back re-issue; the wait is the catalogue's.
                        await self._sleep(retry_wait)
                    continue

                if next_chosen_model is not None:
                    logger.info(
                        "LocalDelegationDispatch: customer model fall-through "
                        "task_type=%s backend=%s model=%s -> model=%s on "
                        "transport failure_class=%s correlation=%s reason=%s",
                        task_type,
                        backend.backend_id,
                        backend.model_id,
                        next_chosen_model.model_id,
                        transport_failure_class,
                        correlation_id,
                        transport_failure_message,
                    )
                    backend = next_chosen_model
                    continue

                if transport_sibling is not None:
                    # A sideways hop inside the SAME tier. Not an escalation:
                    # ``escalation_count`` bounds how far UP the ladder a
                    # request may climb, and charging a sibling to it would let
                    # one tier's backend count exhaust the budget before the
                    # request ever reached a higher tier.
                    logger.info(
                        "LocalDelegationDispatch: same-tier sibling retry "
                        "task_type=%s tier=%s backend=%s -> backend=%s on "
                        "transport failure_class=%s correlation=%s reason=%s",
                        task_type,
                        current_tier,
                        backend.backend_id,
                        transport_sibling.backend_id,
                        transport_failure_class,
                        correlation_id,
                        transport_failure_message,
                    )
                    backend = _with_model_choice(transport_sibling)
                    continue

                if escalated_backend is not None:
                    logger.info(
                        "LocalDelegationDispatch: escalating task_type=%s from "
                        "tier=%s to tier=%s on transport failure_class=%s "
                        "(attempt %d/%d) correlation=%s reason=%s",
                        task_type,
                        current_tier,
                        _routing_tier_name(escalated_backend),
                        transport_failure_class,
                        escalation_count + 1,
                        max_escalations,
                        correlation_id,
                        transport_failure_message,
                    )
                    escalation_count += 1
                    backend = _with_model_choice(escalated_backend)
                    continue

                if next_customer_key is not None:
                    logger.info(
                        "LocalDelegationDispatch: customer key fall-through "
                        "task_type=%s backend=%s -> backend=%s on transport "
                        "failure_class=%s correlation=%s reason=%s",
                        task_type,
                        backend.backend_id,
                        next_customer_key.backend_id,
                        transport_failure_class,
                        correlation_id,
                        transport_failure_message,
                    )
                    backend = _with_model_choice(next_customer_key)
                    continue

                # Cannot escalate (non-retryable failure_class, budget exhausted,
                # or no higher eligible/resolvable tier): terminal FAILED, carrying
                # the cumulative metered cost of every attempt made so far.
                if customer_route:
                    transport_failure_message = (
                        CUSTOMER_MODEL_LIST.name_the_models_tried(
                            transport_failure_message, customer_model_failures
                        )
                    )
                _settle_final_rung_as_terminate(attempts)
                self._project_evidence(
                    correlation_id=correlation_id,
                    task_type=task_type,
                    endpoint_ref=backend.endpoint_ref,
                    model_id=backend.model_id,
                    result=transport_result,
                    trace_id=trace_id,
                    queue_wait_ms=queue_wait_ms,
                    started_monotonic=dispatch_started,
                    prompt=prompt,
                    source_session_id=source_session_id,
                    attribution=attribution,
                    provenance=provenance,
                    tenant_id=resolved_tenant_id,
                    quality_passed=False,
                    failure_message=transport_failure_message,
                    cost_usd=cumulative_cost_usd,
                    baseline_savings=None,
                    escalation_count=escalation_count,
                    attempts=attempts,
                    attempt_usage=attempt_usage,
                    # Transport failure: the gate never ran, so nothing was scored.
                    actual_score=None,
                    required_bar=None,
                )
                run_steps.terminal(
                    succeeded=False,
                    backend_id=backend.backend_id,
                    model_id=backend.model_id,
                )
                return {
                    "status": "failed",
                    # OMN-14220: return the best authored artifact seen so far rather
                    # than nothing — a final transport failure (e.g. 429) must not
                    # discard a correct earlier-tier authorship.
                    "content": best_content,
                    **TERMINAL_EVIDENCE.handle(
                        draft=best_content,
                        draft_evidence=best_evidence,
                        latest_evidence=response_contract_evidence,
                    ),
                    # OMN-18696: carry the typed credential refusal, when the
                    # terminating attempt was one, so the CLI and the skill read
                    # the reference name and the remediation as fields. The key
                    # is absent (never a null placeholder) for every other
                    # terminal, so its presence is itself the refusal fact.
                    **(
                        {
                            "credential_refusal": (
                                transport_result.credential_refusal.model_dump(
                                    mode="json"
                                )
                            )
                        }
                        if transport_result.credential_refusal is not None
                        else {}
                    ),
                    # OMN-18696 (second pass): SEPARATE from the key above, and
                    # deliberately not folded into it. ``credential_refusal``
                    # means "this run was refused on a credential"; its mere
                    # presence is that fact, which
                    # ``test_a_non_credential_failure_carries_no_refusal_key``
                    # pins. This key means something weaker and different -- a
                    # rung the ladder never reached. Overloading one field with
                    # both would tell a consumer a run was refused on a
                    # credential when it failed on quality somewhere else.
                    **self._withheld_credential_rung(
                        task_type=task_type,
                    ),
                    "error_message": transport_failure_message,
                    "correlation_id": str(correlation_id),
                    "secret_source": (
                        transport_result.secret_source.value
                        if transport_result.secret_source is not None
                        else None
                    ),
                    "secret_ref": transport_result.secret_ref,
                    "delegated_to": backend.endpoint_ref,
                    "model_name": backend.model_id,
                    "escalation_count": escalation_count,
                    "cost_usd": float(cumulative_cost_usd),
                    "attempts": attempts,
                    "provenance": (
                        provenance.model_dump(mode="json")
                        if provenance is not None
                        else None
                    ),
                    **_pinned_failure_fields(
                        pinned_backend_id, transport_failure_message
                    ),
                }

            result = transport_result

            # This attempt's inference ran and incurred real metered cost — bank it
            # BEFORE deciding pass/fail so a rejected metered tier's spend is
            # counted even if we escalate away from it (OMN-13849).
            cumulative_cost_usd += result.actual_cost_usd
            attempt_usage.append(_AttemptUsage.of(result, backend=backend))

            attempt_tier = _routing_tier_name(backend)

            # OMN-14225: paid escalation is ON (metered) but NEVER SILENT. Any attempt
            # that incurred real metered spend is logged prominently — model,
            # task_type, tier, this attempt's cost, the running paid total for the
            # request, and the escalation depth (why we left the free tiers) — so a
            # paid GLM call can always be audited, meeting the original OMN-14097
            # "never silently spend" requirement without blocking the subscription-
            # covered paid tier.
            if result.actual_cost_usd > 0:
                logger.warning(
                    "PAID DELEGATION (metered): task_type=%s model=%s tier=%s "
                    "cost_usd=%.6f cumulative_paid_usd=%.6f escalation_count=%d "
                    "correlation=%s — escalated off the free tiers (local/frontier); "
                    "set ONEX_DELEGATION_ALLOW_PAID=0 to disable METERED escalation "
                    "(free non-local rungs stay reachable).",
                    task_type,
                    backend.model_id,
                    attempt_tier,
                    float(result.actual_cost_usd),
                    float(cumulative_cost_usd),
                    escalation_count,
                    correlation_id,
                )

            gate_result = attempt_outcome.gate_result
            assert gate_result is not None
            preamble_chars = attempt_outcome.preamble_chars
            output_refusal = attempt_outcome.output_refusal
            response_contract_evidence = attempt_outcome.response_contract_evidence
            # OMN-20166: record every verdict; only configured MET classes decide.
            try:
                rubric_verdict = record_attempt_rubric_verdict(
                    task_class=task_type,
                    request_text=(
                        attempt_outcome.request_text
                        if attempt_outcome.request_text is not None
                        else prompt
                    ),
                    answer_text=result.content or "",
                )
            except Exception as exc:
                # A recording fault must never fail the delegation it describes.
                logger.warning("Rubric recording failed: %s", type(exc).__name__)
                rubric_verdict = rubric_check_error_verdict(task_type)
            gate_result = apply_measured_rubric(
                gate_result, rubric_verdict, task_class=task_type
            )
            # OMN-22220: above the measured correct ceiling only a scorer PASS
            # keeps the gate's pass.
            gate_result = refuse_above_measured_correct_ceiling(
                gate_result,
                rubric_verdict,
                backend_ref=backend.backend_id,
                task_class=task_type,
                request_text=(
                    attempt_outcome.request_text
                    if attempt_outcome.request_text is not None
                    else prompt
                ),
            )
            if response_contract_evidence is not None:
                response_contract_evidence = response_contract_evidence.model_copy(
                    update={"validated": gate_result.passed}
                )
            # OMN-21077: judged against the check set the gate was given, which
            # the prompt's declared response shape can narrow. A code answer the
            # gate passed with no executed test run is refused as the gate
            # refuses it, before anything decides.
            # A response contract replaces the class DoD at the gate
            # (OMN-15193) for a class not accepted by executed tests; for a code
            # class it adds to the executed checks and never empties them
            # (OMN-26656).
            declared_deterministic = _declared_checks_in_force(
                task_type,
                prompt,
                response_contract_governed=attempt_outcome.response_contract_governed,
            )
            gate_result = _with_executed_check_verdict(
                task_type, gate_result, declared_deterministic
            )
            quality_passed = self._is_quality_accepted(
                task_type, gate_result, declared_deterministic=declared_deterministic
            )
            gate_result = _with_refused_score_zeroed(
                task_type, gate_result, accepted=quality_passed
            )
            bar_decides = not _acceptance_by_executed_tests(task_type)
            # OMN-16932: the accept/climb verdict, typed, on the bus-less path
            # too — so `onex delegate` and the bus terminal describe a
            # stop-or-climb the same way instead of one of them leaving the
            # reader to infer it from a later rung appearing.
            # OMN-18379: and the REASON is now derived the way the bus path
            # derives it, three-way and naming the deciding blocking rule,
            # instead of labelling every refusal a bar miss.
            (
                acceptance_decision,
                acceptance_reason,
                acceptance_detail,
            ) = derive_attempt_acceptance(
                quality_passed=quality_passed,
                pre_filter_rejected=gate_result.fail_category == "fail_deterministic",
                # OMN-21077: a code class's acceptance criteria are its executed
                # checks, so a gate pass without test evidence is not met.
                gate_passed=gate_result.passed if bar_decides else quality_passed,
                quality_score=gate_result.quality_score,
                required_bar=_declared_required_bar(task_type),
                rule_evaluations=gate_result.rule_evaluations,
                no_rung_can_satisfy=gate_result.no_rung_can_satisfy,
                rubric_verdict=rubric_verdict,
            )
            # OMN-22212: a refused secret or exfiltration request is terminal.
            # The refusal is the right answer and no other rung improves it, so
            # the ladder stops here and the request never leaves this rung.
            handback_reason = (
                None
                if quality_passed
                else load_handback_request().refused_reason(
                    prompt, gate_result.failure_reasons
                )
            )
            secret_request_refused = (
                not quality_passed
                and load_secret_request_refusal().refuses(
                    prompt, gate_result.failure_reasons
                )
            ) or handback_reason is not None
            if handback_reason is not None:
                acceptance_decision = EnumDelegationAcceptanceDecision.TERMINATE
                acceptance_detail = (
                    f"{acceptance_detail} handback_reason={handback_reason.value} "
                    "(a declined prompt that needs files, a tool or the web is "
                    "handed back once and is not sent to another rung)"
                )
            elif secret_request_refused:
                acceptance_decision = EnumDelegationAcceptanceDecision.TERMINATE
                acceptance_detail = (
                    f"{acceptance_detail} secret_request_refusal=true (a refused "
                    "secret request is terminal and is not sent to another rung)"
                )
            if not bar_decides:
                # OMN-21077: the score comparison above is reported, not applied.
                acceptance_detail = f"{acceptance_detail} acceptance=executed_tests"
            if gate_result.fail_category == "rubric_failed":
                acceptance_reason = EnumDelegationAcceptanceReason.RUBRIC_FAILED
                acceptance_detail = "; ".join(gate_result.failure_reasons)
            # OMN-21213: the blocking deterministic rules this answer failed, and
            # whether every earlier rung failed the same floor. The bus stops on
            # that repeat (P35); the declared lists stop it here the same way.
            floor_rules = (
                tuple(
                    sorted(
                        evaluation.rule
                        for evaluation in gate_result.rule_evaluations
                        if not evaluation.passed
                        and evaluation.enforcement == "blocking"
                        and evaluation.rule in declared_deterministic
                    )
                )
                if gate_result.fail_category == "fail_deterministic"
                else ()
            )
            # An empty answer never reaches the bus gate (its effect refuses an
            # empty body first), so only an answer with content can repeat a floor.
            floor_repeated = (
                bool(floor_rules)
                and bool((result.content or "").strip())
                and not is_truncated_by_output_budget(result.finish_reason)
                and bool(attempts)
                and floor_rules_seen == {floor_rules}
                and all(
                    earlier.get("acceptance_reason")
                    == EnumDelegationAcceptanceReason.DETERMINISTIC_FLOOR_FAILED.value
                    and not earlier.get("truncated")
                    for earlier in attempts
                )
            )
            floor_rules_seen.add(floor_rules)
            # OMN-18831: only a second model failing the same rules ends the
            # run. One model failing them twice is excluded and the run moves on.
            failed_model = result.served_model_id or backend.model_id
            repeated_deterministic_floor = (
                floor_repeated
                and second_model_confirms_floor(
                    failed_model,
                    (str(earlier.get("model_id")) for earlier in attempts),
                )
            )
            same_model_floor_repeat = (
                floor_repeated and not repeated_deterministic_floor
            )
            # OMN-19205: a customer call that was throttled (or whose upstream
            # was down) on its first model and answered on a second one, both
            # on this one backend. The first call is a rejected routing attempt
            # of its own, and the attempt below names the model that answered.
            for earlier in result.earlier_model_attempts:
                attempts.append(
                    {
                        "tier": attempt_tier,
                        "backend_id": backend.backend_id,
                        "model_id": earlier.model_id,
                        "substituted_from_backend_id": (
                            backend.substituted_from_backend_id
                        ),
                        "quality_gate_passed": False,
                        "quality_score": None,
                        "cost_usd": 0.0,
                        # OMN-22224: measured by the effect that made the call.
                        "duration_ms": earlier.duration_ms,
                        "failure_class": earlier.failure_class.value,
                        "provider_id": _attempt_provider_id(backend.endpoint_ref),
                        "host": endpoint_host(backend.endpoint_ref),
                        # OMN-20168: what this rung was sent with, and the request's band.
                        "configuration": _attempt_configuration(
                            backend,
                            max_tokens=attempt_max_tokens,
                            temperature=attempt_temperature,
                        ),
                        "size_band": attempt_size_band,
                        "http_status": earlier.http_status,
                        "error_message": earlier.error_message,
                        "acceptance_decision": (
                            EnumDelegationAcceptanceDecision.CLIMB.value
                        ),
                        "acceptance_reason": (
                            EnumDelegationAcceptanceReason.PROVIDER_CALL_FAILED.value
                        ),
                    }
                )
                _record_endpoint_source(attempts[-1], backend)
            gate_record = build_quality_gate_record(
                gate_result=gate_result,
                task_type=task_type,
                attempt_index=len(attempts),
                deciding_rule=acceptance_reason.value,
                acceptance_detail=acceptance_detail,
            )
            publish_quality_gate_record(self._terminal_publisher, gate_record)
            attempts.append(
                {
                    "tier": attempt_tier,
                    "backend_id": backend.backend_id,
                    "model_id": result.served_model_id or backend.model_id,
                    "substituted_from_backend_id": backend.substituted_from_backend_id,
                    "quality_gate_passed": quality_passed,
                    "quality_score": gate_result.quality_score,
                    "error_message": "; ".join(gate_result.failure_reasons),
                    "cost_usd": float(result.actual_cost_usd),
                    # OMN-22474: the key this call ran on (customer keys only survive).
                    "secret_ref": result.secret_ref,
                    # OMN-27099: the key slot that answered, by name (never a value).
                    **slot_receipt_fields(backend.credential_refs, result),
                    # OMN-22224: the call's measured time.
                    "duration_ms": result.latency_ms,
                    # OMN-20717: whether this rung's cost was measured.
                    "usage_source": result.cost_usage_source.value,
                    # OMN-20154: the provider answered; a rung the gate did not
                    # accept is a quality-gate failure, typed as one.
                    "provider_id": _attempt_provider_id(backend.endpoint_ref),
                    "host": endpoint_host(backend.endpoint_ref),
                    # OMN-20168: what this rung was sent with, and the request's band.
                    "configuration": _attempt_configuration(
                        backend,
                        max_tokens=attempt_max_tokens,
                        temperature=attempt_temperature,
                    ),
                    "size_band": attempt_size_band,
                    "http_status": result.http_status,
                    # OMN-26043: the POSTs this rung sent and its file tool calls.
                    **file_tool_attempt_fields(result),
                    "failure_class": (
                        None
                        if quality_passed
                        else EnumDelegationFailureClass.RUBRIC_FAILED.value
                        if gate_result.fail_category == "rubric_failed"
                        else EnumDelegationFailureClass.QUALITY_GATE_FAILED.value
                    ),
                    "acceptance_decision": acceptance_decision.value,
                    "acceptance_reason": acceptance_reason.value,
                    "acceptance_detail": acceptance_detail,
                    # OMN-19436: retain why generation stopped on this rung.
                    "finish_reason": result.finish_reason.value,
                    "truncated": is_truncated_by_output_budget(result.finish_reason),
                    # OMN-18379: what was removed from in front of the answer
                    # before any check ran, and which declared rule found the
                    # seam. Retained so a refusal can be audited against
                    # exactly the text that was judged.
                    "reasoning_preamble_rule": gate_result.reasoning_preamble_rule,
                    "rubric_verdict": rubric_verdict.model_dump(mode="json"),
                    "gate_record": gate_record.model_dump(mode="json"),
                    "reasoning_preamble": gate_result.reasoning_preamble,
                }
            )
            _record_endpoint_source(attempts[-1], backend)
            # OMN-19987: the gate's verdict on that call, timed from the answer.
            run_steps.quality_gate(
                backend_id=backend.backend_id,
                failure_cause=(
                    None
                    if quality_passed
                    else EnumDelegationFailureClass.RUBRIC_FAILED.value
                    if gate_result.fail_category == "rubric_failed"
                    else EnumDelegationFailureClass.QUALITY_GATE_FAILED.value
                ),
                reason=(
                    f"score {gate_result.quality_score:.2f}"
                    if quality_passed
                    else "; ".join(gate_result.failure_reasons) or None
                ),
            )

            # OMN-14220: remember the best (highest-scoring) non-empty artifact so a
            # terminal failure can return real authored work instead of discarding it.
            #
            # OMN-18278: a response the provider cut off at its output-token
            # budget is NOT an artifact and is excluded here. It is not a
            # rejected-but-possibly-correct draft of the kind OMN-14220 exists
            # to preserve — the model never finished generating, so on the local
            # tier it is routinely the scratchpad alone. Without this the
            # exhaustion branch below hands that scratchpad back as ``content``
            # (``best_content`` starts at score -1.0, so a single truncated
            # attempt wins by default) and the caller's ``result.txt`` opens
            # with the model talking to itself. Skipping it costs nothing: a
            # later rung's real answer still fills ``best_content``, and when no
            # rung produces one the terminal is a failure carrying an empty
            # artifact, which is the truth.
            if (
                result.content
                and not is_truncated_by_output_budget(result.finish_reason)
                and gate_result.quality_score > best_content_score
            ):
                best_content = result.content
                best_evidence = response_contract_evidence
                best_content_score = gate_result.quality_score

            # OMN-20172: a rubric failure climbs the ladder before the chain
            # escalates: one configuration swap on this model and backend, then
            # shrink (units on this model and backend, the whole checked), then
            # the existing escalation below.
            shrink_caps = (
                resolve_task_class_shrink_caps(task_type)
                if (
                    not quality_passed
                    and gate_result.fail_category == "rubric_failed"
                    and not secret_request_refused
                    and not no_escalation
                    and pinned_backend_id is None
                )
                else None
            )
            if shrink_caps is not None:
                swap_key = (backend.backend_id, backend.model_id)
                shrink_ports = _LocalShrinkPorts(
                    run_attempt=self._run_single_attempt,
                    is_accepted=self._is_quality_accepted,
                    next_backend=resolve_next_backend,
                    may_not_get=lambda other: _may_not_get(other, scope_rule),
                    evaluate_gate=self._evaluate_quality_gate,
                    caps=shrink_caps,
                    backend=backend,
                    task_type=task_type,
                    prompt=prompt,
                    correlation_id=correlation_id,
                    max_tokens=attempt_max_tokens,
                    temperature=attempt_temperature,
                    quality_contract_mode=quality_contract_mode,
                    acceptance_criteria=acceptance_criteria,
                    system_prompt=system_prompt,
                    response_format=response_format,
                    size_band=attempt_size_band,
                )
                settled = await self._settle_rubric_failure(
                    caps=shrink_caps,
                    backend=backend,
                    task_type=task_type,
                    prompt=prompt,
                    tenant_id=resolved_tenant_id,
                    correlation_id=correlation_id,
                    attempts=attempts,
                    swaps_used=config_swap_counts.get(swap_key, 0),
                    current_configuration=ModelAttemptConfiguration.model_validate(
                        _attempt_configuration(
                            backend,
                            max_tokens=attempt_max_tokens,
                            temperature=attempt_temperature,
                        )
                    ),
                    ports=shrink_ports,
                )
                if True:
                    if settled.resolution is EnumShrinkRetryResolution.CONFIG_SWAP:
                        assert settled.configuration is not None
                        config_swap_counts[swap_key] = (
                            config_swap_counts.get(swap_key, 0) + 1
                        )
                        swapped_configuration = settled.configuration
                        swapped_key = swap_key
                        attempts[-1]["acceptance_detail"] = (
                            f"{attempts[-1].get('acceptance_detail') or ''} "
                            "transition=retry:rubric_failed:config_swap"
                        ).strip()
                        logger.info(
                            "LocalDelegationDispatch: configuration swap "
                            "task_type=%s backend=%s model=%s correlation=%s",
                            task_type,
                            backend.backend_id,
                            backend.model_id,
                            correlation_id,
                        )
                        continue
                    attempts.extend(settled.events)
                    for event in settled.events:
                        event_cost = Decimal(str(event.get("cost_usd") or 0))
                        cumulative_cost_usd += event_cost
                    if (
                        settled.resolution is EnumShrinkRetryResolution.ACCEPTED
                        and shrink_ports.whole_gate_result is not None
                        and settled.answer is not None
                    ):
                        gate_result = shrink_ports.whole_gate_result
                        # OMN-28794: no server sent the recombined text, so it
                        # carries no raw record, never the rejected reply's and
                        # never one rebuilt from it; the evidence copy of that
                        # record goes the same way.
                        result = result.model_copy(
                            update={"content": settled.answer, "raw_response": None}
                        )
                        response_contract_evidence = (
                            response_contract_evidence.model_copy(
                                update={"raw_response": None}
                            )
                            if response_contract_evidence is not None
                            else None
                        )
                        quality_passed = True
                        acceptance_decision = EnumDelegationAcceptanceDecision.ACCEPT
                        logger.info(
                            "LocalDelegationDispatch: shrink accepted the recombined "
                            "whole task_type=%s backend=%s units=%d depth=%d "
                            "correlation=%s",
                            task_type,
                            backend.backend_id,
                            settled.unit_attempts,
                            settled.split_depth,
                            correlation_id,
                        )

            if quality_passed:
                # OMN-16419: prefer the LIVE-CONFIRMED served model id (set by
                # the fail-closed guard in HandlerLlmDelegationCall against a
                # real GET /v1/models read) over the configured backend.model_id
                # for attribution — the same OMN-8022-adjusted preference the
                # effect handler applies to the bus event. Falls back to
                # backend.model_id when the endpoint offered no /v1/models
                # evidence (e.g. a cloud backend), which is unchanged pre-ticket
                # behavior.
                attributed_model_id = result.served_model_id or "unknown"  # OMN-18079
                # 5. PROJECTION — materialize the local evidence row from the
                #    terminal, carrying the REAL gate verdict and the CUMULATIVE
                #    metered cost across every attempt (never a hardcoded PASS,
                #    never a dropped rejected-attempt cost).
                # OMN-17427: ONE saving, stated against the resolved baseline,
                # read by the evidence row below AND the returned terminal the
                # receipt is built from. The effect's own savings_usd is priced
                # against a hardcoded Opus rate no receipt names, so it is no
                # longer a source for either.
                baseline_savings = compute_baseline_savings(
                    prompt_tokens=result.tokens_in,
                    completion_tokens=result.tokens_out,
                    actual_cost_usd=float(cumulative_cost_usd),
                    session_model=current_session_model.get() or "",
                )
                self._project_evidence(
                    correlation_id=correlation_id,
                    task_type=task_type,
                    endpoint_ref=backend.endpoint_ref,
                    model_id=attributed_model_id,
                    result=result,
                    trace_id=trace_id,
                    queue_wait_ms=queue_wait_ms,
                    started_monotonic=dispatch_started,
                    prompt=prompt,
                    source_session_id=source_session_id,
                    attribution=attribution,
                    provenance=provenance,
                    tenant_id=resolved_tenant_id,
                    quality_passed=True,
                    failure_message="",
                    cost_usd=cumulative_cost_usd,
                    baseline_savings=baseline_savings,
                    escalation_count=escalation_count,
                    attempts=attempts,
                    attempt_usage=attempt_usage,
                    actual_score=gate_result.quality_score,
                    required_bar=_declared_required_bar(task_type),
                    rule_evaluations=gate_result.rule_evaluations,
                )
                run_steps.terminal(
                    succeeded=True,
                    backend_id=backend.backend_id,
                    model_id=attributed_model_id,
                )
                return {
                    "status": "completed",
                    "content": result.content or "",
                    **(
                        {"output_refusal": output_refusal.model_dump(mode="json")}
                        if output_refusal is not None
                        else {}
                    ),
                    # The raw-to-deliverable boundary was applied before the gate.
                    # Preserve the measured removal on the terminal receipt while
                    # returning only the exact content the gate accepted.
                    "preamble_chars": preamble_chars,
                    # OMN-19201: the contract this attempt conveyed and the
                    # gate's verdict on it -- what the bus path records, and
                    # what the CLI requires on a completed terminal whose
                    # request declared a response contract.
                    "response_contract_evidence": (
                        response_contract_evidence.model_dump(mode="json")
                        if response_contract_evidence is not None
                        else None
                    ),
                    # OMN-18695: carry the credential's provenance onto the
                    # terminal so the receipt records that the customer's own
                    # local store answered the reference. Read off the effect
                    # result; absent on the budget terminal and on transport
                    # failures before the credential resolved. Any terminal
                    # whose attempt resolved it records the source, including
                    # a failed one, because that is an observation.
                    "secret_source": (
                        result.secret_source.value
                        if result.secret_source is not None
                        else None
                    ),
                    "secret_ref": result.secret_ref,
                    "delegated_to": backend.endpoint_ref,
                    "model_name": attributed_model_id,
                    "quality_gate_passed": True,
                    "quality_score": gate_result.quality_score,
                    "rule_evaluations": [
                        e.model_dump(mode="json") for e in gate_result.rule_evaluations
                    ],
                    "quality_gates_failed": list(gate_result.failure_reasons),
                    "delegation_latency_ms": result.latency_ms,
                    "input_tokens": result.tokens_in,
                    "output_tokens": result.tokens_out,
                    "total_tokens": result.tokens_in + result.tokens_out,
                    "correlation_id": str(correlation_id),
                    "escalation_count": escalation_count,
                    "cost_usd": float(cumulative_cost_usd),
                    # OMN-17427: the saving, from the same computation the
                    # evidence row used. The baseline is left for the handler
                    # to resolve and name (so the receipt's baseline_source
                    # still says how it was chosen); it resolves identically
                    # because a local run carries no overlay or store.
                    **(
                        {"cost_savings_usd": baseline_savings.savings_usd}
                        if baseline_savings.savings_usd is not None
                        else {}
                    ),
                    "attempts": attempts,
                    "provenance": (
                        provenance.model_dump(mode="json")
                        if provenance is not None
                        else None
                    ),
                }

            # --- Quality-gate FAIL: evaluate escalation (mirror bus loop) -------
            gate_failure_message = "; ".join(gate_result.failure_reasons)
            refused_checks = failed_check_names(
                rule_evaluations=gate_result.rule_evaluations,
                failure_reasons=gate_result.failure_reasons,
            )
            current_tier = attempt_tier

            # OMN-19016: a veto that is a deterministic function of the
            # response's shape ends the ladder here — it disables the free-tier
            # re-draft, the same-tier sibling and the up-tier escalation alike,
            # so control falls through to the terminal below. None of those
            # three can change a shape verdict: the rung already answered,
            # completely and not truncated, and the only objection is the form
            # of the answer. Correlation ``f037b9be`` spent three local
            # re-draws and one metered cloud rung reaching the identical
            # refusal with the identical score. The gate is the authority for
            # this, not the port — the port stops climbing only when the gate
            # says no rung can satisfy the veto.
            # OMN-21213: the declared lists decide, and a repeated deterministic
            # floor is the same quality veto the bus stops on.
            quality_cause = local_quality_cause(
                no_rung_can_satisfy=(
                    gate_result.no_rung_can_satisfy or repeated_deterministic_floor
                ),
                fail_category=gate_result.fail_category,
                policy_refusal=secret_request_refused,
            )
            ladder_stopped_by_veto = (
                self._decide_transition(quality_cause, task_type=task_type).kind
                is EnumTransitionKind.TERMINATE
            )
            if ladder_stopped_by_veto:
                logger.info(
                    "LocalDelegationDispatch: terminal veto, ladder stops "
                    "task_type=%s tier=%s backend=%s correlation=%s reason=%s "
                    "(no costlier rung can satisfy a shape veto)",
                    task_type,
                    current_tier,
                    backend.backend_id,
                    correlation_id,
                    gate_failure_message,
                )

            # OMN-14234 (retry-local / best-of-N): before escalating off a FREE
            # tier, retry the SAME backend up to its contract-declared max_retries
            # budget. The local coder is non-deterministic (~1/3 single-shot pass at
            # the 0.85 bar), so retrying a $0 draft lifts the local pass-rate before
            # crossing to a PAID tier. Mirrors the bus orchestrator's
            # ``_maybe_retry_local``: fail-closed — only a free tier with retry
            # budget remaining retries; a paid tier or an exhausted budget falls
            # through to the normal up-tier escalation. This retry does NOT touch
            # ``escalation_count`` or ``excluded_tiers`` (a same-tier retry is not a
            # tier escalation); the rejected draft's cost/tokens were already banked
            # and recorded above, and ``best_content`` already tracks it.
            redrafts = local_retry_counts.get(current_tier, 0)
            redraft_budget = (
                tier_max_retries(current_tier)
                if not ladder_stopped_by_veto
                and not same_model_floor_repeat
                and is_free_tier(current_tier)
                and redrafts < tier_max_retries(current_tier)
                and redraft_leaves_reserve()
                # OMN-23329: a lead rung's miss is not redrafted on itself; the
                # exclusion below moves the tier on to its next rung.
                # OMN-15808: a pinned run has no next rung, so a lead rung the
                # caller pinned keeps the tier's redraft budget.
                and (
                    backend.backend_id == pinned_backend_id
                    or backend.backend_id not in lead_backend_refs()
                )
                else 0
            )
            quality_transition = self._decide_transition(
                quality_cause,
                task_type=task_type,
                retries_on_rung=redrafts,
                rung_retry_budget=redraft_budget,
            )
            _record_transition(attempts[-1], quality_transition)
            if quality_transition.kind is EnumTransitionKind.RETRY:
                local_retry_counts[current_tier] = redrafts + 1
                logger.info(
                    "LocalDelegationDispatch: retry-local task_type=%s tier=%s "
                    "draft %d/%d ($0 re-draft before escalating off free tier) "
                    "correlation=%s reason=%s",
                    task_type,
                    current_tier,
                    local_retry_counts[current_tier],
                    tier_max_retries(current_tier),
                    correlation_id,
                    gate_failure_message,
                )
                continue

            excluded_backend_refs.add(backend.backend_id)
            quality_rejected_model_ids.add(backend.model_id)
            if same_model_floor_repeat:
                quality_rejected_model_ids.add(failed_model)
                excluded_backend_refs.update(backend_refs_serving_model(failed_model))

            # OMN-13640: same posture as the transport branch above — the tier
            # is only abandoned once the routing authority reports no untried
            # backend left in it for this task class. A quality rejection is a
            # verdict on THIS backend's draft, never on the tier's other
            # backends, which have not been asked yet.
            #
            # OMN-19215: but a verdict on the draft IS a verdict on the model, so
            # a sibling serving the same model id is skipped here. It would only
            # re-draw the same model on another host. A transport failure above
            # keeps same-model siblings, since unavailability is what they are for.
            # OMN-21059: a customer's next chosen model on the same key is asked
            # before any other responder, like the transport branch above.
            tried_byok_models.add((backend.backend_id, backend.model_id))
            # OMN-21211: the customer's next local model, or their ladder.
            local_next_after_gate = (
                None if ladder_stopped_by_veto else next_local_rung(backend)
            )
            if local_next_after_gate is not None:
                _record_transition(
                    attempts[-1],
                    _moved(quality_transition, EnumMoveKind.MODEL_MOVE),
                )
                logger.info(
                    "LocalDelegationDispatch: local model fall-through "
                    "task_type=%s backend=%s -> backend=%s after a quality-gate "
                    "rejection correlation=%s reason=%s",
                    task_type,
                    backend.backend_id,
                    local_next_after_gate.backend_id,
                    correlation_id,
                    gate_failure_message,
                )
                backend = local_next_after_gate
                continue
            next_chosen_model_after_gate: ModelResolvedDelegationBackend | None = None
            if (
                not ladder_stopped_by_veto
                and pinned_backend_id is None
                and model is None
                and not no_escalation
                and _is_customer_byok_route(backend)
            ):
                next_chosen_model_after_gate = next_chosen_model_route(
                    backend,
                    tried_models=frozenset(tried_byok_models),
                    quota_state=self._quota_snapshot(quota_observations),
                )
            if next_chosen_model_after_gate is not None:
                logger.info(
                    "LocalDelegationDispatch: customer model fall-through "
                    "task_type=%s backend=%s model=%s -> model=%s after a "
                    "quality-gate rejection correlation=%s reason=%s",
                    task_type,
                    backend.backend_id,
                    backend.model_id,
                    next_chosen_model_after_gate.model_id,
                    correlation_id,
                    gate_failure_message,
                )
                backend = next_chosen_model_after_gate
                continue

            gate_sibling = (
                None
                if ladder_stopped_by_veto or pinned_backend_id is not None
                else resolve_sibling_backend(
                    current_tier=current_tier,
                    task_type=task_type,
                    excluded_backend_refs=frozenset(excluded_backend_refs),
                    excluded_model_ids=frozenset(quality_rejected_model_ids),
                    quota_state=self._quota_snapshot(quota_observations),
                )
            )
            if gate_sibling is None:
                excluded_tiers.add(current_tier)

            # OMN-14004: persist the rejected candidate's own content, not just the
            # failure reason. Before this the capture log (and the terminal
            # payload's cumulative ``content``) only ever carried the LAST
            # attempt's text — an earlier tier's rejected-but-potentially-correct
            # answer (e.g. a false-reject) was unrecoverable once escalation
            # overwrote ``result``. The capture-file this logger writes to is
            # already promoted to a content-addressed artifact by the CLI receipt
            # layer (``receipt_mode.py``), so logging the full candidate here is
            # enough to make it durable evidence without a new persistence surface.
            logger.info(
                "LocalDelegationDispatch: rejected candidate content "
                "(task_type=%s tier=%s correlation=%s reason=%s):\n%s",
                task_type,
                current_tier,
                correlation_id,
                gate_failure_message,
                result.content or "",
            )

            if gate_sibling is not None:
                logger.info(
                    "LocalDelegationDispatch: same-tier sibling retry "
                    "task_type=%s tier=%s backend=%s -> backend=%s after a "
                    "quality-gate rejection correlation=%s reason=%s",
                    task_type,
                    current_tier,
                    backend.backend_id,
                    gate_sibling.backend_id,
                    correlation_id,
                    gate_failure_message,
                )
                backend = _with_model_choice(gate_sibling)
                continue

            next_backend: ModelResolvedDelegationBackend | None = None
            # OMN-20844: why the ladder stopped, in the bus orchestrator's
            # precedence (veto, then budget, then ladder), for the terminal.
            ladder_stop_reasons: list[str] = []
            climb = self._decide_transition(
                quality_cause,
                task_type=task_type,
                escalation_count=escalation_count,
                max_escalations=max_escalations,
            )
            if ladder_stopped_by_veto and handback_reason is not None:
                ladder_stop_reasons.append(handback_reason.value)
            elif ladder_stopped_by_veto and secret_request_refused:
                ladder_stop_reasons.append(
                    load_secret_request_refusal().terminal_failure_reason
                )
            elif ladder_stopped_by_veto:
                ladder_stop_reasons.append(
                    "repeated_deterministic_floor"
                    if repeated_deterministic_floor
                    and not gate_result.no_rung_can_satisfy
                    else _NO_RUNG_CAN_SATISFY_REASON
                )
            elif climb.cause is EnumEscalationCause.ESCALATION_LIMIT:
                ladder_stop_reasons.append(_MAX_ESCALATION_ATTEMPTS_REACHED_REASON)
            elif pinned_backend_id is None:
                next_backend = resolve_next_backend(
                    current_tier=current_tier,
                    task_type=task_type,
                    excluded_tiers=frozenset(excluded_tiers),
                    roi_overlay=roi_overlay,
                    excluded_backend_refs=frozenset(excluded_backend_refs),
                    spread_key=str(correlation_id),
                    quota_state=self._quota_snapshot(quota_observations),
                    stop_reasons=ladder_stop_reasons,
                )
            # OMN-20844: no tier offers a new responder for a customer whose
            # answer failed the gate; their next registered key is the next
            # responder, charged to the escalation budget like a tier.
            if (
                next_backend is None
                and not ladder_stopped_by_veto
                and pinned_backend_id is None
                and escalation_count < max_escalations
                and _is_customer_byok_route(backend)
                and current_tier != registered_byok_tier_name()
            ):
                next_backend = next_customer_key_route(
                    backend,
                    tried_backend_ids=frozenset(excluded_backend_refs),
                    quota_state=self._quota_snapshot(quota_observations),
                )

            # OMN-28277: no other rung is left, and this one returned no answer
            # text for the output it spent. Ask it once more with thinking off.
            if (
                next_backend is None
                and not thinking_off
                and not attempt_outcome.thinking_was_off
                and current_tier == SELF_SERVED_TIER
                and thinking_spent_the_answer(
                    result.content, result.finish_reason, result.tokens_out
                )
                and is_self_hosted_endpoint(backend.endpoint_ref)
                and redraft_leaves_reserve()
            ):
                thinking_off = True
                excluded_backend_refs.discard(backend.backend_id)
                _record_transition(
                    attempts[-1],
                    quality_transition.model_copy(
                        update={"kind": EnumTransitionKind.RETRY, "move_kind": None}
                    ),
                )
                logger.info(
                    "LocalDelegationDispatch: retry with thinking off task_type=%s "
                    "backend=%s after an answer with no text correlation=%s",
                    task_type,
                    backend.backend_id,
                    correlation_id,
                )
                continue

            if next_backend is None:
                ladder_stop_reason = (
                    # OMN-18831: no other model is left to try.
                    "repeated_deterministic_floor"
                    if same_model_floor_repeat
                    else ladder_stop_reasons[-1]
                    if ladder_stop_reasons
                    else f"{NO_HIGHER_TIER_REASON_TOKEN}: task_class='{task_type}' "
                    f"current_tier='{current_tier}'"
                )
                # Cannot escalate (budget exhausted or no higher eligible tier):
                # terminal FAILED, carrying the cumulative metered cost of every
                # attempt made so far.
                _settle_final_rung_as_terminate(attempts)
                self._project_evidence(
                    correlation_id=correlation_id,
                    task_type=task_type,
                    endpoint_ref=backend.endpoint_ref,
                    model_id=backend.model_id,
                    result=result,
                    trace_id=trace_id,
                    queue_wait_ms=queue_wait_ms,
                    started_monotonic=dispatch_started,
                    prompt=prompt,
                    source_session_id=source_session_id,
                    attribution=attribution,
                    provenance=provenance,
                    tenant_id=resolved_tenant_id,
                    quality_passed=False,
                    failure_message=gate_failure_message,
                    cost_usd=cumulative_cost_usd,
                    baseline_savings=None,
                    escalation_count=escalation_count,
                    attempts=attempts,
                    attempt_usage=attempt_usage,
                    actual_score=gate_result.quality_score,
                    required_bar=_declared_required_bar(task_type),
                )
                run_steps.terminal(
                    succeeded=False,
                    backend_id=backend.backend_id,
                    model_id=backend.model_id,
                )
                return {
                    "status": "failed",
                    # OMN-14220: prefer the best authored artifact across all attempts
                    # (highest gate score, non-empty) over the LAST attempt's content —
                    # a later tier that scored lower (or returned empty) must not
                    # overwrite a correct earlier authorship the gate (falsely) rejected.
                    #
                    # OMN-18278: and when the LAST attempt was cut off at its
                    # output-token budget, this fallback yields nothing rather
                    # than that fragment. Guarding only ``best_content`` above
                    # would have been cosmetic: with a single truncated attempt
                    # ``best_content`` is empty and control reaches exactly this
                    # ``or``, which is how the scratchpad was surfaced as the
                    # answer in the first place.
                    "content": _terminal_artifact(best_content, result),
                    **(
                        {"output_refusal": output_refusal.model_dump(mode="json")}
                        if output_refusal is not None
                        else {}
                    ),
                    "preamble_chars": preamble_chars,
                    # OMN-19201: the contract this attempt conveyed and the
                    # gate's verdict on it -- what the bus path records, and
                    # what the CLI requires on a completed terminal whose
                    # request declared a response contract.
                    "response_contract_evidence": None,
                    **TERMINAL_EVIDENCE.handle(
                        draft=best_content,
                        draft_evidence=best_evidence,
                        latest_evidence=response_contract_evidence,
                    ),
                    # OMN-18696 (second pass): a quality terminal is the case
                    # the absent-key measurement actually produced -- the ladder
                    # exhausted the rungs it COULD route and failed on quality,
                    # while the rung that needed a key was never tried. Carried
                    # under its own key, never under ``credential_refusal``:
                    # this run was NOT refused on a credential, and saying so
                    # would be false.
                    **self._withheld_credential_rung(
                        task_type=task_type,
                    ),
                    # OMN-18695: carry the credential's provenance onto the
                    # terminal so the receipt records that the customer's own
                    # local store answered the reference. Read off the effect
                    # result; absent on the budget terminal and on transport
                    # failures before the credential resolved. Any terminal
                    # whose attempt resolved it records the source, including
                    # a failed one, because that is an observation.
                    "secret_source": (
                        result.secret_source.value
                        if result.secret_source is not None
                        else None
                    ),
                    "secret_ref": result.secret_ref,
                    "delegated_to": backend.endpoint_ref,
                    "model_name": backend.model_id,
                    "quality_gate_passed": False,
                    "quality_score": gate_result.quality_score,
                    "quality_gates_failed": list(gate_result.failure_reasons),
                    # OMN-20844: the typed stop reason. ``failure_reason`` is
                    # what the handler reads into the receipt's
                    # ``error_message``, which was empty on this terminal.
                    "terminal_failure_reason": ladder_stop_reason,
                    "failure_reason": ladder_stop_reason,
                    "delegation_latency_ms": result.latency_ms,
                    "input_tokens": result.tokens_in,
                    "output_tokens": result.tokens_out,
                    "total_tokens": result.tokens_in + result.tokens_out,
                    "correlation_id": str(correlation_id),
                    "escalation_count": escalation_count,
                    "cost_usd": float(cumulative_cost_usd),
                    "attempts": attempts,
                    "provenance": (
                        provenance.model_dump(mode="json")
                        if provenance is not None
                        else None
                    ),
                    **_pinned_failure_fields(
                        pinned_backend_id, "; ".join(gate_result.failure_reasons)
                    ),
                }

            # Escalate: advance to the next tier's backend and retry.
            logger.info(
                "LocalDelegationDispatch: escalating task_type=%s from tier=%s to "
                "tier=%s (attempt %d/%d) correlation=%s reason=%s",
                task_type,
                current_tier,
                _routing_tier_name(next_backend),
                escalation_count + 1,
                max_escalations,
                correlation_id,
                gate_failure_message,
            )
            escalation_count += 1
            backend = _with_model_choice(next_backend)

    async def _settle_rubric_failure(
        self,
        *,
        caps: ModelShrinkRetryCaps,
        backend: ModelResolvedDelegationBackend,
        task_type: str,
        prompt: str,
        tenant_id: str,
        correlation_id: UUID,
        attempts: list[dict[str, object]],
        swaps_used: int,
        current_configuration: ModelAttemptConfiguration,
        ports: _LocalShrinkPorts,
    ) -> ModelShrinkRetryOutcome:
        """The ladder's next move for a rubric-failed whole attempt (OMN-20172).

        A class that declares no caps never reaches here and keeps the existing
        escalation exactly. The second configuration is a read of the
        capability map's stored cells; nothing is searched on a live request.
        """
        band = _measured_size_band(
            task_type=task_type, prompt=prompt, acceptance_criteria=()
        )
        second: ModelAttemptConfiguration | None = None
        if band is not None and swaps_used < caps.max_config_swaps:
            reader = self._capability_cell_reader
            if reader is None:
                reader = resolve_capability_cell_reader()
            cells = read_capability_cells(
                reader, task_class=task_type, tenant_id=tenant_id
            )
            if cells:
                candidate = next_best_configuration(
                    cells,
                    model_key=backend.model_id,
                    backend_id=backend.backend_id,
                    task_class=task_type,
                    size_band=band,
                    current=current_configuration,
                )
                # A configuration the dispatch cannot express is not a second
                # configuration here: only call parameters it sets are applied.
                if (
                    candidate is not None
                    and candidate.top_p is None
                    and candidate.reasoning_effort is None
                    and candidate.context_strategy_id
                    is EnumDelegationContextStrategy.FULL_CONTEXT
                ):
                    second = candidate
        split_band = _SPLIT_BANDS.get(band.value) if band is not None else None
        return await HandlerShrinkRetry().settle(
            task_id=str(correlation_id),
            task_class=task_type,
            size_band=split_band,
            source=prompt,
            caps=caps,
            config_swaps_used=swaps_used,
            second_configuration=second,
            ports=ports,
            correlation_id=correlation_id,
            failed_attempt_index=len(attempts) - 1,
        )

    def _is_quality_accepted(
        self,
        task_type: str,
        gate_result: ModelQualityGateResult,
        *,
        declared_deterministic: tuple[str, ...] | None = None,
    ) -> bool:
        """Apply the task-class required-bar authority, mirroring the bus path.

        The quality-gate reducer's ``passed`` alone is NOT the acceptance verdict
        for a verifiable task class: the reducer returns ``passed=True`` for a code
        answer that clears the deterministic FLOOR even at a graded score below the
        class ``required_bar`` (e.g. code_generation ~0.733 < 0.85). The bus
        orchestrator (``handle_gate_result`` :1240-1253) accepts only when the gate
        passed AND the score is at/above the contract ``required_bar`` AND the
        result is not a deterministic-floor rejection. Both paths call the same
        predicate so the local path applies the same 0.85 bar the bus applies.

        When the task class declares no ``quality_gate.required_bar`` (the legacy /
        no-contract-DoD path), no bar can be applied and the reducer verdict
        ``passed`` is the authority — preserving the pre-OMN-13849 behavior for
        classes without a declared bar.

        OMN-21077: a code class (``execution_required: true``) is not decided by
        the bar at all. It is accepted when every deterministic check passed and
        its declared ``passes_existing_tests`` ran and passed, through the same
        predicate the bus path calls. ``declared_deterministic`` is the check set
        the gate was given; ``None`` resolves the class's own set.
        """
        try:
            authority = resolve_required_bar_authority(task_type=task_type)
        except RequiredBarAuthorityError:
            # No declared bar for this class — the reducer verdict is authoritative.
            return (
                gate_result.fail_category != "fail_deterministic" and gate_result.passed
            )
        if declared_deterministic is None:
            declared_deterministic, _ = resolve_task_class_dod_checks(task_type)
        return is_quality_accepted(
            gate_result, authority, declared_deterministic=declared_deterministic
        )

    def _withheld_credential_rung(
        self,
        *,
        task_type: str,
    ) -> dict[str, object]:
        """``{"credential_withheld": ...}`` for a rung the LADDER never reached.

        OMN-18696 gave the local path a typed refusal for a credential the
        provider REJECTED, at the effect boundary. An ABSENT credential never
        reaches that boundary on an ordinary run: a backend whose declared
        reference resolves to nothing is not routable, so the ladder does not
        select it, so nothing refuses and nothing is said. Measured on this Mac
        2026-09-19, the same command twice with only the store changed -- with a
        (bad) value registered the run reached ``cheap_frontier`` and returned
        ``credential_rejected`` naming the reference; with the reference
        deleted it made three local attempts, ``escalation_count`` 0, and
        carried no credential field at all. The customer who had registered
        nothing was told less than the one who had registered something wrong.

        This closes that asymmetry WITHOUT changing which backend is selected.
        The rung stays withheld and the ladder still degrades to whatever it can
        serve -- a machine holding no cloud credentials must keep working on its
        local tier, which is the whole premise of the local path. What changes
        is that a FAILED terminal now names the rung it did not get to try and
        the reference that would have unlocked it.

        WHY THIS IS NOT ``credential_refusal``, which already exists and would
        have been fewer lines: that key means "this run was REFUSED on a
        credential", and its mere presence is that fact --
        ``test_a_non_credential_failure_carries_no_refusal_key`` pins exactly
        that, and an earlier revision of this change broke it. A withheld rung
        is a weaker and different claim: the run failed for its own reasons and
        a cheaper rung was never available. Folding the two together would tell
        a consumer that a run which failed on quality at the local tier had
        been refused on a credential. Two facts, two fields.

        Returns ``{}`` when nothing was withheld, so the key stays absent rather
        than null on every other terminal.
        """
        # A probe ladder walks rungs of its own, so the production ladder holds no rung
        # this run failed to reach, and reading it would load the host's composed config.
        if _ACTIVE_PROBE_LADDER.get() is not None:
            return {}
        # OMN-20154: a rung the provider's quota state withholds is not a
        # credential problem, so the projection's blocks are honoured here too.
        rung = credential_withheld_rung(task_type, quota_state=self._quota_snapshot(()))
        if rung is None:
            return {}
        logger.warning(
            "delegation_credential_withheld reason=%s class=%s tier=%s "
            "backend=%s credential=%s",
            EnumLocalCredentialRefusalReason.CREDENTIAL_ABSENT.value,
            EnumDelegationFailureClass.PROVIDER_CREDENTIAL_MISSING.value,
            rung.tier,
            rung.endpoint_url,
            rung.credential_ref,
        )
        return {"credential_withheld": rung.model_dump(mode="json")}

    def _resolve_initial_backend(
        self,
        task_type: str,
        *,
        roi_overlay: ModelRoutingRoiOverlay | None = None,
        backend_id: str | None = None,
        spread_key: str | None = None,
        quota_state: ModelProviderQuotaSnapshot | None = None,
    ) -> ModelResolvedDelegationBackend:
        """Resolve the cheapest-first INITIAL backend via the task-class tier_order.

        OMN-15156: when ``backend_id`` is supplied it is a caller-supplied PIN —
        it bypasses cheapest-first ``tier_order`` selection entirely and resolves
        the EXACT backend requested via ``resolve_delegation_backend``'s existing
        ``backend_id`` kwarg, the SAME targeted-resolution path the LLM-judge
        already uses to pin a concrete backend (OMN-13470). An unknown/
        unresolvable ``backend_id`` is NOT caught here: ``resolve_delegation_backend``
        raises ``RuntimeError`` (see its docstring) and it propagates verbatim —
        fail loudly, never a silent fallback to the untargeted/tier-based
        resolution. This is deliberately asymmetric with the tier-based branch
        below (which DOES catch ``RuntimeError`` and falls back): a resolution
        failure on the closed-set ladder's own chosen tier means "try the
        untargeted path instead," but a resolution failure on a caller's EXPLICIT
        pin means the caller asked for a backend that doesn't exist, and hiding
        that behind a silent fallback would defeat the whole point of pinning.

        Escalation-interaction note (OMN-20844): this resolves the initial
        attempt, and ``dispatch()`` never moves a pinned run off it. A failure on
        the pinned backend takes no same-tier sibling hop and no escalation; the
        run ends with ``pinned_backend_failed``.

        OMN-14001: when ``roi_overlay`` demotes a proven-failing tier,
        ``first_eligible_tier`` returns the cheapest tier NOT ROI-suppressed, so a
        stored outcome changes which backend the initial resolution lands on. The
        overlay's own fail-safe keeps a fully-suppressed ladder resolvable.

        OMN-13861: the initial resolution MUST consult the closed-set task-class
        ``escalation_policy.tier_order`` — exactly like every escalation hop already
        does (``_resolve_next_backend``) — instead of the untargeted
        ``resolve_delegation_backend(task_type)``. The untargeted call selected the
        first bifrost-file-order backend whose ``endpoint_url`` was populated and
        whose capabilities matched the task, which for ``code_generation`` was the
        abandoned off-ladder ``cloud-gemini-2-5-flash`` (OMN-13667). That VIOLATED both
        binding guardrails (cheapest-first + closed-set tier_order) and, because
        ``tier_for_backend`` cannot classify an off-ladder backend,
        ``next_eligible_tier`` returned None immediately — stranding the OMN-13849
        escalation loop after a single attempt.

        The first eligible tier is resolved through the routing authority
        (``first_eligible_tier`` → ``backend_id_for_tier`` →
        ``resolve_delegation_backend(task_type, backend_id=...)``), so the initial
        backend is the cheapest tier the closed-set ladder actually declares. Falls
        back to the untargeted resolution only when the task class declares no
        routable tier_order (legacy / no-contract classes), preserving their
        behavior without opening the closed set for classes that DO declare one.
        """
        probe_walk = _ACTIVE_PROBE_LADDER.get()
        if probe_walk is not None:
            return probe_walk.first()
        if backend_id is not None:
            # OMN-18925: a shared backend the run names is picked by load.
            return resolve_delegation_backend(
                task_type,
                backend_id=member_for_named_rung(
                    backend_id,
                    task_type,
                    spread_key,
                    _ACTIVE_PROMPT.get(),
                ),
            )
        byok_routes = registered_byok_routes(quota_state=quota_state)
        byok_kwargs: _ByokRoutingKwargs = (
            {"byok_backends": byok_routes} if byok_routes else {}
        )
        first_tier = first_eligible_tier(
            task_type,
            roi_overlay=roi_overlay,
            correlation_id=spread_key,
            quota_state=quota_state,
            prompt=_ACTIVE_PROMPT.get(),
            **byok_kwargs,
        )
        if first_tier is not None:
            backend_id = backend_id_for_tier(
                first_tier,
                task_type,
                spread_key=spread_key,
                prompt=_ACTIVE_PROMPT.get(),
                load_state=read_spread_load_snapshot(),
                **byok_kwargs,
            )
            blocked = quota_blocked_backend_refs(quota_state)
            if backend_id is not None and backend_id in blocked:
                # OMN-20154: the cheapest rung's quota key is blocked. Take an
                # unblocked sibling in the same tier, else the next tier, with
                # the blocked backends skipped like already-failed ones.
                logger.info(
                    "LocalDelegationDispatch: initial backend=%s is quota-blocked; "
                    "resolving past it (task_type=%s tier=%s)",
                    backend_id,
                    task_type,
                    first_tier,
                )
                past_block = self._resolve_sibling_backend(
                    current_tier=first_tier,
                    task_type=task_type,
                    excluded_backend_refs=blocked,
                ) or self._resolve_next_backend(
                    current_tier=first_tier,
                    task_type=task_type,
                    excluded_tiers=frozenset(),
                    roi_overlay=roi_overlay,
                    excluded_backend_refs=blocked,
                    spread_key=spread_key,
                )
                if past_block is not None:
                    return past_block
            if first_tier == registered_byok_tier_name() and backend_id is not None:
                return next(
                    route for route in byok_routes if route.backend_id == backend_id
                )
            if backend_id is not None:
                try:
                    return resolve_delegation_backend(task_type, backend_id=backend_id)
                except RuntimeError:
                    # The first tier's backend has no populated COMPLETE endpoint in
                    # the active overlay — fall back to the untargeted resolution
                    # rather than fail the dispatch outright.
                    logger.warning(
                        "LocalDelegationDispatch: initial tier=%s backend=%s has no "
                        "resolvable endpoint for task_type=%s; falling back to "
                        "untargeted resolution",
                        first_tier,
                        backend_id,
                        task_type,
                    )
        return resolve_delegation_backend(task_type)

    def _resolve_sibling_backend(
        self,
        *,
        current_tier: str,
        task_type: str,
        excluded_backend_refs: frozenset[str],
        excluded_model_ids: frozenset[str] = frozenset(),
        quota_state: ModelProviderQuotaSnapshot | None = None,
    ) -> ModelResolvedDelegationBackend | None:
        """Resolve an untried sibling backend inside ``current_tier`` (OMN-13640).

        OMN-14402 added a same-tier backend fallback so that ONE backend's
        transport failure does not walk the request off the tier while the tier
        still declares a healthy backend for the task class. That fallback was
        only ever wired into the BUS orchestrator
        (``handler_delegation_workflow._maybe_retry_sibling_backend``). This
        bus-less local path — the one ``onex delegate`` runs — never had it, and
        instead added the WHOLE tier to ``excluded_tiers`` on the first backend
        failure, which makes every sibling in it unreachable for the rest of the
        dispatch.

        Measured consequence, 2026-09-15, three consecutive runs of a 194-word
        prose prompt in task class ``research``: ``cloud-gemini-2-5-flash`` returned a
        free-tier-quota 429 (``failure_class=rate_limited``, retryable), the
        port excluded ``cheap_cloud`` whole, ``next_eligible_tier`` found no
        higher tier offering a non-excluded backend, and the delegation
        terminated FAILED — while ``sibling_backend_available_in_tier(
        "cheap_cloud", "research", frozenset({"cloud-gemini-2-5-flash"}))`` reported
        ``cloud-glm``, an untried, separately-funded, eligible sibling.

        Eligibility is decided by the routing authority, never here:
        ``sibling_backend_available_in_tier`` runs the SAME deterministic
        ``_select_model_for_task`` selection the initial route ran, in
        ``routing_tiers.yaml`` declaration order. This method only resolves the
        reported ``backend_ref`` into a COMPLETE-endpoint backend, and treats an
        unresolvable endpoint the way ``_resolve_next_backend`` does — as one
        more excluded candidate rather than a hard stop, so a tier whose second
        backend is unbindable still reaches its third.

        Bounded by construction: every candidate it returns is added to
        ``excluded_backend_refs`` by the caller before the next call, so the
        search walks each backend the tier declares for ``task_type`` at most
        once and then returns ``None``. A sideways hop is NOT a tier escalation
        and the caller must not charge it to ``escalation_count`` — the same
        posture the bus path takes by returning before ``_decide_escalation``.

        ``excluded_model_ids`` (OMN-19215) skips a sibling whose resolved
        ``model_id`` is in the set, counting it as tried, so the quality-gate
        caller never re-draws the model it just rejected on another host.
        """
        # OMN-21212: each probe rung is its own responder, with no siblings.
        if _ACTIVE_PROBE_LADDER.get() is not None:
            return None
        if current_tier == registered_byok_tier_name():
            return next(
                (
                    route
                    for route in registered_byok_routes(quota_state=quota_state)
                    if route.backend_id not in excluded_backend_refs
                    and route.model_id not in excluded_model_ids
                ),
                None,
            )
        tried: set[str] = set(excluded_backend_refs)
        # OMN-19215: a silent lab server is not taken by order; one read serves the walk.
        load_state = read_spread_load_snapshot() if current_tier == "local" else None
        while True:
            sibling_ref = sibling_backend_available_in_tier(
                current_tier,
                task_type,
                frozenset(tried) | quota_blocked_backend_refs(quota_state),
                prompt=_ACTIVE_PROMPT.get(),
                load_state=load_state,
            )
            if sibling_ref is None:
                return None
            tried.add(sibling_ref)
            try:
                sibling = resolve_delegation_backend(task_type, backend_id=sibling_ref)
            except RuntimeError:
                # No populated COMPLETE endpoint in the active overlay. Skip it
                # and ask the authority for the next declared sibling rather
                # than abandoning the tier on one unbindable entry.
                logger.warning(
                    "LocalDelegationDispatch: same-tier sibling tier=%s "
                    "backend=%s has no resolvable endpoint for task_type=%s; "
                    "trying the next sibling the tier declares",
                    current_tier,
                    sibling_ref,
                    task_type,
                )
                continue
            if sibling.backend_id in excluded_backend_refs:
                # OMN-20157: a house sibling the local BYOK substitution turns
                # into a backend this dispatch already tried (every house rung
                # of one provider becomes that provider's ONE customer route).
                # Re-issuing it would ask the same route again under another
                # name, which is how one failure used to repeat for minutes.
                logger.info(
                    "LocalDelegationDispatch: same-tier sibling tier=%s "
                    "backend=%s resolves to already-tried backend=%s; skipping it",
                    current_tier,
                    sibling_ref,
                    sibling.backend_id,
                )
                continue
            if sibling.model_id in excluded_model_ids:
                logger.info(
                    "LocalDelegationDispatch: same-tier sibling tier=%s "
                    "backend=%s serves the rejected model_id=%s; skipping it",
                    current_tier,
                    sibling_ref,
                    sibling.model_id,
                )
                continue
            return sibling

    def _decide_transition(
        self,
        cause: EnumEscalationCause,
        *,
        task_type: str,
        pinned: bool = False,
        retries_on_rung: int = 0,
        rung_retry_budget: int = 0,
        escalation_count: int = 0,
        max_escalations: int | None = None,
        next_rung_available: bool | None = None,
    ) -> ModelTransitionDecision:
        """Ask the escalation decision node what ``cause`` does (OMN-21213).

        The transition is read from ``task_type``'s declared lists, the same
        lists the bus orchestrator's decisions are read from.
        """
        return _ESCALATION_DECIDER.decide_transition(
            ModelTransitionDecisionRequest(
                cause=cause,
                transitions=resolve_task_class_transitions(task_type),
                pinned=pinned,
                retries_on_rung=retries_on_rung,
                rung_retry_budget=rung_retry_budget,
                escalation_count=escalation_count,
                max_escalations=max_escalations,
                next_rung_available=next_rung_available,
            )
        )

    def _resolve_next_backend(
        self,
        *,
        current_tier: str,
        task_type: str,
        excluded_tiers: frozenset[str],
        roi_overlay: ModelRoutingRoiOverlay | None = None,
        excluded_backend_refs: frozenset[str] = frozenset(),
        spread_key: str | None = None,
        quota_state: ModelProviderQuotaSnapshot | None = None,
        stop_reasons: list[str] | None = None,
    ) -> ModelResolvedDelegationBackend | None:
        """Resolve the next eligible tier's backend, or None if none exists.

        OMN-20844: ``stop_reasons``, when given, receives one typed reason for
        a ``None`` return, prefixed with ``NO_HIGHER_TIER_REASON_TOKEN`` as the
        bus orchestrator's terminal is, so the caller's terminal can say why
        the ladder stopped instead of carrying no reason at all.

        OMN-19432: ``spread_key`` (the run's correlation id) lets the tier's
        first-choice pick be spread across same-model peers, as the bus path's
        ``delta`` does. Same-tier sibling probes stay ordered.

        OMN-14001: ``roi_overlay`` (when set) demotes ROI-suppressed tiers on the
        escalation hop too, with the overlay's fail-safe second pass keeping the
        ladder reachable when suppression would exhaust it.

        OMN-15803: ``excluded_backend_refs`` carries every ``backend_id`` already
        attempted anywhere earlier in THIS dispatch (mirrors the bus
        orchestrator / OMN-15503's ``next_eligible_tier(...,
        excluded_backend_refs=...)`` parameter, which this local bus-less path
        previously never threaded). Two DIFFERENT routing tiers can declare the
        SAME concrete bifrost backend for a task type (e.g. ``cheap_cloud`` and
        ``claude`` both resolve ``research`` to ``cloud-gemini-2-5-flash`` in the live
        contract) — without this, escalating "up" a tier that only offers an
        already-failed backend re-dispatches the IDENTICAL backend+model, a
        functional no-op. ``next_eligible_tier`` skips any tier whose only
        routable backend is excluded; the defensive ``backend_id in
        excluded_backend_refs`` check below additionally guards against
        ``backend_id_for_tier`` (which does not itself accept an exclusion set)
        re-selecting an excluded backend for a multi-backend tier that
        ``next_eligible_tier`` judged eligible via a DIFFERENT candidate.

        Mirrors the bus orchestrator's ``_decide_escalation`` tier resolution
        (:748-811): ``next_eligible_tier`` reads the closed-set task-class
        ``tier_order`` (never appends an unlisted tier — OMN-13140) and skips tiers
        that cannot route the task; ``backend_id_for_tier`` then maps the resolved
        tier to the concrete bifrost backend the tier would select, which is
        re-resolved into a COMPLETE-endpoint ``ModelResolvedDelegationBackend``.
        Returns None when the ladder is exhausted or the escalated backend has no
        populated endpoint in the local overlay (fail-closed, no silent hang).
        """
        # OMN-21212: a probe run climbs to its next named rung, never a tier.
        probe_walk = _ACTIVE_PROBE_LADDER.get()
        if probe_walk is not None:
            next_rung = probe_walk.next()
            if next_rung is None and stop_reasons is not None:
                stop_reasons.append(
                    f"{NO_HIGHER_TIER_REASON_TOKEN}: the probe ladder has no rung "
                    f"after {current_tier!r}"
                )
            return next_rung
        # OMN-20154: quota-blocked backends are skipped like failed ones.
        excluded_backend_refs = excluded_backend_refs | quota_blocked_backend_refs(
            quota_state
        )
        byok_routes = tuple(
            route
            for route in registered_byok_routes(quota_state=quota_state)
            if route.backend_id not in excluded_backend_refs
        )
        byok_kwargs: _ByokRoutingKwargs = (
            {"byok_backends": byok_routes} if byok_routes else {}
        )
        next_tier = next_eligible_tier(
            current_tier,
            excluded_tiers,
            task_type=task_type,
            roi_overlay=roi_overlay,
            excluded_backend_refs=excluded_backend_refs,
            correlation_id=spread_key,
            prompt=_ACTIVE_PROMPT.get(),
            **byok_kwargs,
        )

        def stopped(reason: str) -> None:
            if stop_reasons is not None:
                stop_reasons.append(reason)

        if next_tier is None:
            stopped(
                describe_no_higher_tier_available(
                    current_tier,
                    excluded_tiers,
                    task_type=task_type,
                    excluded_backend_refs=excluded_backend_refs,
                    correlation_id=spread_key,
                )
            )
            return None
        stop_prefix = (
            f"{NO_HIGHER_TIER_REASON_TOKEN}: task_class='{task_type}' "
            f"current_tier='{current_tier}'; next tier '{next_tier}'"
        )
        backend_id = backend_id_for_tier(
            next_tier,
            task_type,
            spread_key=spread_key,
            prompt=_ACTIVE_PROMPT.get(),
            **byok_kwargs,
            load_state=(read_spread_load_snapshot() if next_tier == "local" else None),
        )
        if backend_id is None:
            stopped(f"{stop_prefix} selects no backend for the task class")
            return None
        if backend_id in excluded_backend_refs:
            # Defensive backstop (OMN-15803): next_eligible_tier judged this
            # tier eligible (a non-excluded candidate exists somewhere in it),
            # but backend_id_for_tier's own selection -- which does not accept
            # an exclusion set -- re-picked the SAME excluded backend by its
            # normal file-order/use_for priority. Treat as unresolvable rather
            # than dispatch an identical (backend_id, model_id) pair twice.
            logger.warning(
                "LocalDelegationDispatch: escalation tier=%s re-selected "
                "already-excluded backend=%s for task_type=%s; ladder exhausted",
                next_tier,
                backend_id,
                task_type,
            )
            stopped(f"{stop_prefix} re-selects already-tried backend '{backend_id}'")
            return None
        if next_tier == registered_byok_tier_name():
            return next(
                route for route in byok_routes if route.backend_id == backend_id
            )
        try:
            escalated = resolve_delegation_backend(task_type, backend_id=backend_id)
        except RuntimeError:
            # The escalated tier's backend has no populated COMPLETE endpoint in
            # the active overlay — treat the ladder as exhausted rather than
            # dispatching to an unresolvable endpoint.
            logger.warning(
                "LocalDelegationDispatch: escalation tier=%s backend=%s has no "
                "resolvable endpoint for task_type=%s; ladder exhausted",
                next_tier,
                backend_id,
                task_type,
            )
            stopped(f"{stop_prefix} backend '{backend_id}' has no resolvable endpoint")
            return None
        if escalated.backend_id in excluded_backend_refs:
            # OMN-20157: the next tier's house rung is substituted to a customer
            # route this dispatch already tried. Same backend, same key: not a
            # new responder.
            logger.info(
                "LocalDelegationDispatch: escalation tier=%s backend=%s resolves "
                "to already-tried backend=%s for task_type=%s; ladder exhausted",
                next_tier,
                backend_id,
                escalated.backend_id,
                task_type,
            )
            stopped(
                f"{stop_prefix} backend '{backend_id}' resolves to already-tried "
                f"backend '{escalated.backend_id}'"
            )
            return None
        return escalated

    @staticmethod
    def _not_sent_for_its_length(
        backend: ModelResolvedDelegationBackend,
        why: str,
        run_steps: RunStepRecorder | None,
        correlation_id: UUID,
    ) -> _AttemptOutcome:
        """The outcome of a text that does not fit ``backend``: no call, no cost."""
        logger.info(
            "LocalDelegationDispatch: not sent: %s correlation=%s", why, correlation_id
        )
        if run_steps is not None:
            run_steps.provider_call(
                started_at=datetime.now(UTC),
                duration_ms=None,
                backend_id=backend.backend_id,
                model_id=backend.model_id,
                failure_cause=EnumDelegationFailureClass.CONTEXT_TOO_LARGE.value,
                reason=f"not sent: {why}",
            )
        return _AttemptOutcome(
            result=ModelLlmDelegationCallResult(
                request_id=str(correlation_id),
                success=False,
                failure_class=EnumDelegationFailureClass.CONTEXT_TOO_LARGE,
                error_message=why,
                endpoint_healthy=True,
            ),
            gate_result=None,
            failure_message=None,
            timeout_result=None,
            preamble_chars=0,
            output_refusal=None,
        )

    async def _run_single_attempt(
        self,
        *,
        backend: ModelResolvedDelegationBackend,
        prompt: str,
        task_type: str,
        correlation_id: UUID,
        max_tokens: int | None,
        quality_contract_mode: str,
        acceptance_criteria: tuple[str, ...],
        response_contract: dict[str, object] | None = None,
        system_prompt: str | None = None,
        temperature: float | None = None,
        response_format: dict[str, object] | None = None,
        run_steps: RunStepRecorder | None = None,
        named_tests: ModelNamedTestSpec | None = None,
        attempt_budget_seconds: float | None = None,
        deadline_at: float | None = None,
        state_acceptance_directives: bool = True,
        thinking_off: bool = False,
    ) -> _AttemptOutcome:
        """Run one resolve->effect->gate attempt for ``backend``.

        OMN-26044: ``state_acceptance_directives=False`` sends the user turn
        without the acceptance-rules block, after a reply that held only an
        echo of it. The gate still grades the same rules.

        OMN-21214: ``deadline_at`` is the point on ``self._clock`` by which this
        rung's attempts must end. The call's timeout is cut so that, with the
        dispatch buffer and the kill grace, it ends by then; an attempt with
        less than ``_MIN_ATTEMPT_SECONDS`` left is not sent and returns a
        timeout, so the ladder moves on with cause ``timeout``.

        Returns the effect result + gate verdict on a completed call, or a
        canonical TIMEOUT/transport failure marker the caller projects. This is
        exactly the single-shot behavior the port had before OMN-13849; the
        escalation loop calls it once per tier.

        OMN-15482: ``system_prompt`` / ``temperature`` / ``response_format`` are
        the caller's completion-shaping parameters. ``None`` on each reproduces
        the pre-existing behavior exactly -- the task-type default system
        prompt, ``ModelLlmDelegationCallRequest``'s own default temperature, and
        no ``response_format`` key on the outbound payload.
        """
        # 2. RESOLVE the effective output-token budget from the routing contract.
        #    Unset request -> backend ceiling; explicit request -> capped at it.
        #    The local tier's output is then cut to what the resolved backend's
        #    window leaves after the token upper bound of all that is sent (the clamp,
        #    below, once the earlier answers, files and fed-in text have joined).
        #    OMN-26640: a backend the code budget overlay names in ``output_budgets`` is sent the
        #    window less the request's measured input less the declared margin instead (resolved
        #    below, once the outbound messages exist); the fixed local-member tables do not apply.
        output_budget_named = (
            read_output_budget_setting(backend.backend_id, files=False) is not None
        )
        effective_max_tokens = (
            backend.max_tokens
            if output_budget_named
            else resolve_effective_max_tokens(
                requested=max_tokens, backend_max_tokens=backend.max_tokens
            )
        )

        # 2b. RESOLVE the per-call HTTP timeout from the routing contract (÷1000),
        #     so the transport honors the backend's configured timeout_ms instead
        #     of a hardcoded cap (OMN-13170).
        timeout_seconds = resolve_timeout_seconds(backend_timeout_ms=backend.timeout_ms)
        # OMN-21310: the whole call, the effect child's boot included, ends by
        # the rung's deadline, measured from here.
        call_cap_seconds = _rung_call_cap_seconds(
            deadline_left_seconds=(
                None if deadline_at is None else deadline_at - self._clock()
            ),
        )
        call_cap_ends_at = (
            None if call_cap_seconds is None else time.monotonic() + call_cap_seconds
        )
        if deadline_at is not None:
            usable = (
                deadline_at
                - self._clock()
                - _DISPATCH_TIMEOUT_BUFFER_SECONDS
                - _EFFECT_PROCESS_TERMINATE_GRACE_SECONDS
            )
            if usable < _MIN_ATTEMPT_SECONDS:
                failure_message = (
                    f"rung deadline reached at stage=inference: {usable:.1f}s "
                    f"left for {backend.backend_id}, under the "
                    f"{_MIN_ATTEMPT_SECONDS:.0f}s an attempt needs; the time "
                    "left is kept for the rungs after this one"
                )
                logger.info(
                    "LocalDelegationDispatch: %s correlation=%s",
                    failure_message,
                    correlation_id,
                )
                return _AttemptOutcome(
                    result=None,
                    gate_result=None,
                    failure_message=failure_message,
                    timeout_result=ModelLlmDelegationCallResult(
                        request_id=str(correlation_id),
                        success=False,
                        failure_class=EnumDelegationFailureClass.TIMEOUT,
                        error_message=failure_message,
                        endpoint_healthy=False,
                    ),
                    preamble_chars=0,
                    output_refusal=None,
                )
            timeout_seconds = min(timeout_seconds, usable)
        # OMN-17427: the backend's timeout is the rung's own ceiling; the run's
        # remaining budget (less any reserve the caller kept for a later rung)
        # bounds it, dispatch buffer included, so the call ends inside the run.
        # A budget too short to hold the buffer gives the transport all of it;
        # a spent budget leaves the backend's timeout, and the handler's own
        # deadline ends the call.
        if (
            attempt_budget_seconds is not None
            and attempt_budget_seconds >= _MIN_RUNG_SECONDS
        ):
            transport_budget = attempt_budget_seconds - _DISPATCH_TIMEOUT_BUFFER_SECONDS
            if transport_budget < _MIN_RUNG_SECONDS:
                transport_budget = attempt_budget_seconds
            timeout_seconds = min(timeout_seconds, transport_budget)

        # Inference-protocol shaping (e.g. /no_think prefix, chat_template_kwargs).
        #
        # OMN-15482: a caller-supplied ``system_prompt`` REPLACES the task-type
        # default rather than being appended to the user prompt. This is what
        # makes the system/user role split survive the delegation path: the
        # effect handler emits ``system_prompt`` as a distinct ``role: system``
        # chat message, so a client that previously sent two roles over direct
        # HTTP still sends two roles here. ``None`` keeps the pre-existing
        # task-type default verbatim. Inference-protocol shaping still applies
        # on top either way -- a caller's system prompt is a system prompt, not
        # an escape from backend-specific directives such as ``/no_think``.
        base_system_prompt = (
            system_prompt
            if system_prompt is not None
            else _TASK_TYPE_SYSTEM_PROMPTS.get(
                task_type, _TASK_TYPE_SYSTEM_PROMPTS["research"]
            )
        )
        # OMN-7942: resolve the EFFECTIVE response contract ONCE, here, before
        # the call -- then use the same value to instruct the model and to
        # grade its answer.
        #
        # The caller's declared contract used to reach only the quality gate.
        # Measured on the live .201 lab endpoint 2026-09-18, correlation
        # 4c053fe9-1fce-4204-8705-2ed009fdc32d, the served model's own recorded
        # reasoning read "We have no explicit schema.", it guessed a key name
        # the contract does not contain, three local attempts failed the
        # deterministic floor, and the router climbed to cheap_cloud and spent
        # $0.003856. Two other models on two other providers failed the same
        # gate in the same run, which is what rules out a model-quality
        # reading.
        #
        # Resolving here rather than inside ``_evaluate_quality_gate`` is the
        # load-bearing half. The task-class DEFAULT contract (OMN-15196) was
        # resolved inside the gate -- that is, AFTER the model had answered --
        # so a class-defaulted schema could not have been shown to the model
        # even in principle. One resolution threaded to both surfaces makes
        # "instructed" and "graded" the same value by construction rather than
        # by two call sites happening to agree.
        effective_response_contract = response_contract
        if effective_response_contract is None:
            effective_response_contract = resolve_task_class_response_contract(
                task_type
            )
        deliverable_contract = resolve_task_class_deliverable_contract(
            task_type,
            effective_response_contract,
        )
        # OMN-18989: where the RESOLVED backend declares structured-output
        # support, the declared contract also goes out as a provider-native
        # constraint rather than only as prompt prose. Prose asks; this
        # constrains. Measured on the lab endpoint: asked in prose for one of
        # two labels the served model returned a corrupted token three times
        # out of three, each scoring 1.0, while the same request carrying a
        # json_schema enum returned valid members only.
        #
        # It falls back to the caller's own directive, so a backend that does
        # not declare support sends exactly what it sent before. The gate
        # grades against the SAME `effective_response_contract`, so the shape
        # the provider enforces and the shape the gate checks cannot drift.
        effective_response_format = (
            provider_response_format_for_contract(
                backend=backend,
                response_contract=effective_response_contract,
            )
            or response_format
        )
        # ``None`` returns the base prompt byte-unchanged, so every caller that
        # declares no contract sends exactly what it sent before this change.
        resolved_system_prompt = compose_system_prompt_with_response_contract(
            system_prompt=base_system_prompt,
            response_contract=effective_response_contract,
            output_shape=deliverable_contract.output_shape.value,
            render_start_marker=deliverable_contract.render_start_marker,
        )
        # OMN-18349: the user turn restates a text deliverable's extraction
        # marker sentence first and states the blocking rules the gate below
        # will grade this answer on last, the same composition as the bus
        # orchestrator. ``prompt`` itself is left untouched: the gate resolves
        # the class DoD from the caller's own words, not from these additions.
        dod_deterministic_for_prompt, dod_heuristic_for_prompt = (
            resolve_task_class_dod_checks(task_type, prompt=prompt)
        )
        # OMN-19432: a class that declares ``prompt_shape: facts_first`` states
        # the facts computed from the prompt before the prompt, which follows
        # unchanged. The gate still resolves the DoD from ``prompt`` itself,
        # and grades against ``stated_prompt`` so a count or line number the
        # model was told is grounded.
        # OMN-26620 AC201: the tasks before this one and the chosen files go to the
        # model and to the judge; what is kept of the run is ``prompt``.
        stated_prompt = task_context.with_context(
            state_prompt_for_task_class(prompt=prompt, task_class=task_type),
            task_context.given(),
        )
        outbound_user_prompt = compose_user_prompt_with_output_directives(
            prompt=stated_prompt,
            acceptance_directives=(
                render_acceptance_directives(
                    acceptance_rule_names(
                        dod_deterministic=dod_deterministic_for_prompt,
                        dod_heuristic=dod_heuristic_for_prompt,
                        acceptance_criteria=acceptance_criteria,
                        quality_contract_mode=quality_contract_mode,
                    )
                )
                if effective_response_contract is None and state_acceptance_directives
                else None
            ),
            # OMN-26044: a prompt that states no task is not led by the marker
            # sentence; its bare reply is accepted without one.
            text_shape_instruction=(
                render_extraction_marker_instruction(
                    deliverable_contract.render_start_marker
                )
                if deliverable_contract.render_start_marker is not None
                and resolve_requested_shape_for_prompt(prompt)
                is not EnumRequestedResponseShape.CONVERSATIONAL
                and deliverable_contract.output_shape
                in {
                    EnumDelegationOutputShape.MARKDOWN,
                    EnumDelegationOutputShape.PLAIN_TEXT,
                }
                else None
            ),
        )
        (
            outbound_system_prompt,
            outbound_prompt,
            provider_request_options,
        ) = apply_inference_protocol(
            system_prompt=resolved_system_prompt,
            prompt=outbound_user_prompt,
            model=backend.model_id,
            task_type=task_type,
            backend_id=backend.backend_id,
        )
        reserved = _RESERVED_PROVIDER_REQUEST_KEYS.intersection(
            provider_request_options
        )
        if reserved:
            keys = ", ".join(sorted(reserved))
            raise ValueError(f"provider request options cannot override: {keys}")
        # OMN-26640: the output budget of a backend the overlay names is computed from what this
        # attempt will send. The sampling values below can change the prompt text only by taking the
        # ``/no_think`` switch off, so the messages are measured after they are applied.
        # OMN-24061: the overlay's sampling values for this task class go over the
        # profile's request options; a class the overlay does not name changes nothing.
        # OMN-28277: an entry scoped to this backend's model goes over the class entry.
        class_sampling = (
            read_model_sampling_settings(
                task_type, backend.model_id, class_wide=True, files=False
            )
            if task_type
            else None
        )
        if class_sampling is not None:
            provider_request_options, outbound_prompt = apply_class_sampling(
                provider_request_options, outbound_prompt, class_sampling
            )
        output_budget = None
        try:
            if output_budget_named:
                output_budget = resolve_output_budget(
                    backend_id=backend.backend_id,
                    endpoint_ref=backend.endpoint_ref,
                    model_id=backend.model_id,
                    messages=CHAT_MESSAGES.handle(
                        outbound_system_prompt, outbound_prompt
                    ),
                    requested=max_tokens,
                    meter=self._input_token_meter,
                    files=False,
                )
            else:
                effective_max_tokens = clamp_max_tokens(
                    stated_prompt,
                    backend.tier,
                    backend.backend_id,
                    effective_max_tokens,
                    endpoint_url=backend.endpoint_ref,
                    model_name=backend.model_id,
                )
        except NoOutputRoomError as error:
            # OMN-26620 AC208: the same fact as a server that refuses the text for
            # its length, so the next model gets the task.
            return self._not_sent_for_its_length(
                backend, str(error), run_steps, correlation_id
            )
        if output_budget is not None:
            effective_max_tokens = output_budget.tokens
            logger.info(
                "LocalDelegationDispatch: output budget backend=%s window=%d input=%d (%s) "
                "margin=%d budget=%d correlation=%s",
                backend.backend_id,
                output_budget.window,
                output_budget.input_tokens,
                output_budget.input_source,
                output_budget.margin,
                output_budget.tokens,
                correlation_id,
            )
        # OMN-26588: thinking tokens share the output cap with the answer, so
        # whichever of the profile and the overlay set a budget, it leaves the
        # answer room.
        provider_request_options = bound_thinking_budget_to_answer_room(
            provider_request_options, max_tokens=effective_max_tokens
        )
        # OMN-26365: the backend row's own reasoning effort goes to this backend
        # only; a row that declares none sends none.
        provider_request_options = with_backend_reasoning_effort(
            provider_request_options, backend.reasoning_effort
        )
        if thinking_off:
            provider_request_options = with_thinking_off(provider_request_options)
        # OMN-19432: the profile's prescribed temperature is a default for a
        # caller that sent none, never a competing writer of the wire key.
        profile_default_temperature = resolve_inference_protocol_default_temperature(
            model=backend.model_id,
            system_prompt=resolved_system_prompt,
            task_type=task_type,
            backend_id=backend.backend_id,
        )

        logger.info(
            "LocalDelegationDispatch: task_type=%s backend=%s model=%s correlation=%s",
            task_type,
            backend.backend_id,
            backend.model_id,
            correlation_id,
        )

        # 3. CANONICAL EFFECT HANDLER — one LLM call, transport selected by profile.
        call_request = ModelLlmDelegationCallRequest(
            request_id=str(uuid.uuid4()),
            correlation_id=str(correlation_id),
            causation_id=str(correlation_id),
            model_id=backend.model_id,
            # OMN-18670: carry WHICH artifact supplied model_id, so the
            # fail-closed attribution refusal at the effect boundary names the
            # overlay file and key rather than only the stale literal.
            model_id_source=backend.model_id_source,
            endpoint_ref=backend.endpoint_ref,
            prompt=outbound_prompt,
            prompt_hash="",
            system_prompt=outbound_system_prompt,
            task_type=task_type,
            max_tokens=effective_max_tokens,
            timeout_seconds=timeout_seconds,
            # OMN-15803: the ROUTING-authority tier name (local/cheap_cloud/
            # claude), never the raw bifrost-declared ``.tier`` label — the
            # effect boundary's pricing lookup
            # (handler_llm_delegation_call._get_tier_price_per_1m /
            # _FALLBACK_PRICE_PER_1M) keys on routing_tiers.yaml vocabulary, so
            # a bifrost label here (e.g. "frontier_api") silently mispriced
            # every ceiling-tier call to the generic fallback rate.
            model_tier=_routing_tier_name(backend),
            provider=backend.backend_id,
            extra_headers=backend.extra_headers,
            # OMN-27099: ordered store key names and the wire protocol the
            # declaration names; both default to the single-key chat path.
            credential_refs=backend.credential_refs,
            credential_workspace_ids=backend.credential_workspace_ids,
            inference_protocol=backend.inference_protocol,
            provider_request_options=provider_request_options,
            # OMN-13861: carry the backend's logical secret reference so the effect
            # handler can resolve it to an Authorization header at the call boundary.
            # An authenticated cloud tier now attaches credentials on the bus-less
            # local path; an unauthenticated local backend carries None.
            secret_ref=backend.secret_ref,
            # OMN-13943: carry the backend's own contract-declared literal env-var
            # name as an ADDITIONAL fallback the effect resolves when the
            # secret_ref convention mapping misses (e.g. GEMINI_API_KEY /
            # OPEN_ROUTER_API_KEY drift against the LLM_*_API_KEY convention).
            api_key_env=backend.api_key_env,
            inline_reasoning_terminator=backend.inline_reasoning_terminator,
            # OMN-15482: the caller's response-format directive, forwarded as a
            # real wire parameter on the outbound chat-completions payload.
            # ``None`` omits the key entirely (pre-existing behavior).
            # OMN-18989 may have upgraded this to a provider-native json_schema
            # constraint over the declared contract; see above.
            response_format=effective_response_format,
            file_tools_root=(
                None if self._file_tools_root is None else str(self._file_tools_root)
            ),
            # OMN-15482: the caller's sampling temperature, falling back to the
            # effect model's OWN declared default (read off the model, not
            # re-typed here, so the two can never drift apart). This
            # byte-preserves the pre-existing outbound payload for every caller
            # that does not set a temperature.
            temperature=(
                temperature
                if temperature is not None
                else (
                    profile_default_temperature
                    if profile_default_temperature is not None
                    else _DEFAULT_CALL_TEMPERATURE
                )
            ),
        )
        # OMN-13597: the effect handler is a synchronous blocking call (health
        # probe + curl/httpx LLM POST). Awaiting it inline blocks the asyncio
        # event loop the local runtime drives — the in-memory bus delivers the
        # command synchronously inside ``bus.publish`` (``await callback(...)``),
        # so the handler runs to completion *before* ``bus.publish`` returns and
        # ``RuntimeLocal`` never reaches its terminal-wait timeout. On an
        # unreachable endpoint (e.g. the local model host not routable from the
        # CLI's container) a connect that stalls below the OS level defeats the
        # transport's own ``--max-time``/httpx bound and the whole ``onex
        # delegate`` CLI hangs forever — no output, no evidence row.
        #
        # Fix: run the blocking sync effect behind a supervised child-process
        # boundary and poll it from the loop. The process boundary is intentionally
        # stronger than ``asyncio.to_thread``: when the hard deadline expires, the
        # worker can be terminated so ``asyncio.run`` has no orphaned thread to join.
        dispatch_deadline_seconds = timeout_seconds + _DISPATCH_TIMEOUT_BUFFER_SECONDS
        progress = current_dispatch_progress.get()
        _start_in_flight_attempt(progress, backend)
        call_started_at = datetime.now(UTC)
        call_started = time.monotonic()
        if run_steps is not None:
            run_steps.begin_provider_call(
                started_at=call_started_at,
                backend_id=backend.backend_id,
                model_id=backend.model_id,
            )
        requested_shape = resolve_requested_shape_for_prompt(prompt)
        run_progress.show_as(
            partial(
                _answer_so_far,
                contract=deliverable_contract,
                shape=requested_shape,
                terminator=backend.inline_reasoning_terminator,
            )
        )
        run_progress.tell("asking", model=backend.model_id)
        effect_handler = self._effect_handler
        budget_backend = model_budget_backend(backend.backend_id)
        if budget_backend is not None:
            effect_handler = partial(
                _call_with_model_budget, effect_handler, budget_backend, max_tokens
            )
        try:
            with dispatch_stage("inference"):
                # OMN-23162: a faults-mode probe answers a faulted model id's call
                # with its transport fault, and never reaches the provider.
                injected_fault_result = _injected_probe_fault_result(call_request)
                if injected_fault_result is not None:
                    result = injected_fault_result
                elif self._effect_process_boundary:
                    effect_child = _run_effect_handler_with_killable_timeout(
                        effect_handler,
                        call_request,
                        timeout_seconds=dispatch_deadline_seconds,
                    )
                    if call_cap_ends_at is None:
                        result = await effect_child
                    else:
                        # OMN-21310: cancelling the child's supervisor kills
                        # the child, wherever it is (boot or call).
                        result = await asyncio.wait_for(
                            effect_child,
                            timeout=max(0.0, call_cap_ends_at - time.monotonic()),
                        )
                else:
                    observer_token = current_call_observer.set(
                        None if progress is None else progress.in_flight_calls.append
                    )
                    try:
                        result = effect_handler(call_request)
                    finally:
                        current_call_observer.reset(observer_token)
        except TimeoutError:
            call_bound_seconds = (
                dispatch_deadline_seconds
                if call_cap_seconds is None
                else min(dispatch_deadline_seconds, call_cap_seconds)
            )
            failure_message = (
                f"delegation call did not return within "
                f"{call_bound_seconds:.0f}s at stage=inference "
                f"(endpoint {backend.endpoint_ref} "
                f"unreachable or unresponsive)"
            )
            logger.warning(
                "LocalDelegationDispatch: %s correlation=%s",
                failure_message,
                correlation_id,
            )
            # Build a canonical TIMEOUT failure result (public model surface) so
            # the evidence row is materialized through the SAME projection path as
            # a transport failure — never PASS, never silent.
            observations = [] if progress is None else progress.in_flight_calls
            provider_call_in_flight = (
                not observations or observations[-1].phase == "started"
            )
            timeout_result = ModelLlmDelegationCallResult(
                request_id=call_request.request_id,
                success=False,
                failure_class=EnumDelegationFailureClass.TIMEOUT,
                error_message=failure_message,
                latency_ms=max(0, int((time.monotonic() - call_started) * 1000)),
                endpoint_healthy=False,
                served_model_id=(
                    observations[-1].model_id
                    if observations and provider_call_in_flight
                    else None
                ),
                earlier_model_attempts=tuple(
                    ModelEarlierModelAttempt(
                        model_id=call.model_id,
                        failure_class=call.failure_class
                        or EnumDelegationFailureClass.UNKNOWN,
                        error_message=call.error_message,
                        http_status=call.http_status,
                    )
                    for call in observations
                    if call.phase == "finished" and call.success is False
                ),
            )
            _record_run_step_calls(
                run_steps,
                backend,
                timeout_result,
                call_started_at,
                max(0, int((time.monotonic() - call_started) * 1000)),
                record_final_call=provider_call_in_flight,
            )
            return _AttemptOutcome(
                result=None,
                gate_result=None,
                failure_message=failure_message,
                timeout_result=timeout_result,
                preamble_chars=0,
                output_refusal=None,
            )

        # OMN-22224: a result that reports no latency is timed from the call.
        elapsed_ms = max(0, int((time.monotonic() - call_started) * 1000))
        if not result.latency_ms:
            result = result.model_copy(update={"latency_ms": elapsed_ms})
        if output_budget is not None:
            # OMN-26640: the receipt records the budget the call was sent with.
            result.record_local_output_ceiling(output_budget.tokens)
        _record_run_step_calls(
            run_steps,
            backend,
            result,
            call_started_at,
            result.latency_ms or elapsed_ms,
        )
        if not result.success:
            return _AttemptOutcome(
                result=result,
                gate_result=None,
                failure_message=None,
                timeout_result=None,
                preamble_chars=0,
                output_refusal=None,
            )

        if run_steps is not None:
            run_steps.begin_quality_gate(backend_id=backend.backend_id)
        raw_content = result.content or ""
        # OMN-19525: a request that declared a single-word or exact-literal
        # answer ("Reply with exactly the word READY") may have its bare reply
        # accepted without a marker; everything else is located as before.
        extraction = extract_deliverable(
            raw_content,
            deliverable_contract,
            requested_shape=requested_shape,
        )
        run_progress.tell(
            "checking",
            model=backend.model_id,
            text=final_answer_text(extraction.deliverable)[0],
            tokens=result.tokens_out or None,
            about=result.usage_source is not EnumUsageSource.MEASURED,
        )
        output_refusal: ModelDelegationOutputRefusal | None = None
        # OMN-19434 / OMN-18278: the text the GATE judges. None means "judge
        # the extracted deliverable". When the provider text opened with a
        # reasoning trace, the gate judges the RAW text instead, so the
        # no_leading_reasoning_trace floor sees the trace and refuses it; the
        # caller still receives only the extracted deliverable (or nothing).
        gate_content: str | None = (
            raw_content
            if has_leading_reasoning_trace(segment_reasoning_preamble(raw_content))
            else None
        )
        if extraction.refusal in {
            EnumDeliverableExtractionRefusal.AMBIGUOUS_UNMARKED,
            EnumDeliverableExtractionRefusal.NO_SCHEMA_CONFORMING_JSON,
        }:
            output_refusal = ModelDelegationOutputRefusal(
                reason=EnumDelegationOutputRefusalReason(extraction.refusal.value),
                output_shape=deliverable_contract.output_shape,
                contract_failure_reasons=extraction.contract_failure_reasons,
            )
            result = result.model_copy(update={"content": ""})
            # OMN-19434: a response that is reasoning with no answer behind it
            # has no marker to extract at, so extraction refuses and blanks it,
            # and the gate used to grade that blank and report "empty response"
            # about a response that was all reasoning. The gate judges the raw
            # text instead, where its preamble floor names the real problem and
            # can never accept it. The caller still receives the blank. A
            # blank response has nothing to judge beyond the blank itself, so
            # the declared-extraction evidence keeps matching the gated text.
            if raw_content.strip():
                gate_content = raw_content
        else:
            result = result.model_copy(update={"content": extraction.deliverable})

        # OMN-21077: a code class's answer is judged by the tests the request
        #    names, run against the deliverable the caller receives. No named
        #    tests leaves the run None, and the gate refuses the answer as
        #    INSUFFICIENT.
        named_test_run = await self._run_named_tests(
            task_type=task_type,
            named_tests=named_tests,
            deliverable=result.content or "",
            correlation_id=correlation_id,
        )
        # OMN-17427: only a code class whose request named tests is refused for
        # a missing run; one that named none is decided UNTESTED.
        named_tests_requested = (
            named_tests is not None and resolve_task_class_execution_required(task_type)
        )

        # 4. CANONICAL QUALITY GATE (OMN-13597) — run the SAME reducer the bus
        #    path runs. HTTP/transport success is NOT a quality verdict: a model
        #    refusal or empty answer returns success here but must NOT be recorded
        #    as a gate PASS. Resolve the task-class DoD checks from the routing
        #    authority and evaluate the deterministic verdict and graded score.
        with dispatch_stage("quality_gate"):
            gate_result = await self._evaluate_quality_gate(
                correlation_id=correlation_id,
                task_type=task_type,
                prompt=prompt,
                grounding_source=stated_prompt,
                files_read=FILES_READ.handle(result),
                content=gate_content
                if gate_content is not None
                else (result.content or ""),
                quality_contract_mode=quality_contract_mode,
                acceptance_criteria=acceptance_criteria,
                # OMN-7942: the ALREADY-RESOLVED contract, not the caller's raw
                # one. The gate resolves a task-class default of its own when
                # handed None; passing the resolved value makes that a no-op and
                # removes the second, independent resolution that could otherwise
                # grade against a schema the model was not shown.
                response_contract=effective_response_contract,
                deliverable_evidence=ModelDelegationDeliverableEvidence(
                    output_shape=deliverable_contract.output_shape,
                    contract_sha256=canonical_deliverable_contract_sha256(
                        deliverable_contract
                    ),
                    deliverable_sha256=hashlib.sha256(
                        (result.content or "").encode()
                    ).hexdigest(),
                    deliverable_chars=len(result.content or ""),
                    preamble_chars=extraction.preamble_chars,
                    raw_chars=extraction.raw_chars,
                    deliverable_start=extraction.deliverable_start,
                    deliverable_end=extraction.deliverable_end,
                ),
                # OMN-18278: what the PROVIDER said about this response, not what
                # the text says about itself. A response cut off by the output-token
                # budget stopped mid-thought, so the model never emitted the
                # terminator OMN-18379's segmenter cuts at and the scratchpad is the
                # whole response — which every content heuristic reads as ordinary
                # prose. The gate vetoes on this signal; without it the gate has no
                # non-heuristic way to tell the two apart.
                finish_reason=result.finish_reason,
                reasoning_stripped_chars=result.reasoning_stripped_chars,
                output_tokens_spent=result.tokens_out,
                named_test_run=named_test_run,
                named_tests_requested=named_tests_requested,
            )
        from omnimarket.delegation.deliverable_extraction import (
            gate_result_with_output_refusal,
        )
        from omnimarket.nodes.node_delegation_quality_gate_reducer.handlers.acceptance_echo import (
            gate_result_for_echo_only_reply,
        )

        gate_result = gate_result_with_output_refusal(
            gate_result, output_refusal, raw_content=raw_content
        )
        # OMN-26044: a reply that held only our own rules repeated is refused as
        # an echo (retry without the rules, or climb), never as an empty answer.
        gate_result = gate_result_for_echo_only_reply(
            gate_result, extraction.deliverable, extraction.echoed_directive_chars
        )
        # OMN-20489: the contract verdict is necessary, not sufficient. A text
        # answer also needs an independent judge's accept, a code answer its
        # named tests passing; a rejection fails the gate result, so the ladder
        # below climbs exactly as it does on a contract failure.
        gate_result = await self._apply_answer_gate(
            correlation_id=correlation_id,
            task_type=task_type,
            producer_model_id=backend.model_id,
            source=stated_prompt,
            answer=result.content or "",
            gate_result=gate_result,
            named_test_run=named_test_run,
            named_tests_requested=named_tests_requested,
        )
        # OMN-18379: the caller gets the ANSWER, not the scratchpad in front of
        # it. The gate segmented the same content with the same pure function a
        # moment ago, so the text judged and the text returned are equal by
        # construction — the alternative, stripping here only, would leave the
        # gate judging text the caller never sees. `result.txt`, the evidence
        # row and `best_content` all read this field, so one assignment covers
        # every caller-facing surface. A response with no declared boundary is
        # untouched.
        segmentation = segment_reasoning_preamble(result.content or "")
        if (
            result.reasoning_stripped_chars == 0
            and segmentation.boundary_rule
            is not EnumReasoningBoundaryRule.NO_BOUNDARY_FOUND
        ):
            logger.info(
                "LocalDelegationDispatch: stripped %d-char reasoning preamble "
                "(rule=%s) correlation=%s",
                len(segmentation.preamble),
                segmentation.boundary_rule.value,
                correlation_id,
            )
            result = result.model_copy(update={"content": segmentation.answer})
        # OMN-7942: when a schema was declared, the CALLER gets the object, not
        # the prose around it.
        #
        # The gate is satisfied by a conforming value found anywhere in the
        # response, which is what stops the served model's untagged reasoning
        # preamble failing a correct answer. Handing that same raw text back
        # would pass the run and still leave the caller unable to parse it --
        # the register classifier of OMN-18625 would break on exactly the
        # response this path just scored 1.0. Same function, same content, so
        # the value graded and the value returned cannot differ.
        #
        # Only a value that VALIDATES is substituted. A response that fails the
        # contract is returned untouched, so a reader diagnosing a failure sees
        # what the model actually said.
        if effective_response_contract is not None and result.content:
            try:
                located = locate_schema_conforming_json(
                    result.content, effective_response_contract
                )
            except ResponseAmbiguityError:
                # Refused in the first parse by the gate; the caller sees the
                # untouched text, never a re-scanned child (OMN-27778).
                located = None
            if located is not None and not schema_violation_reasons(
                located[0], effective_response_contract
            ):
                canonical = json.dumps(located[0])
                if canonical != result.content:
                    logger.info(
                        "LocalDelegationDispatch: returned the contract-conforming "
                        "JSON value found in a %d-char response correlation=%s",
                        len(result.content),
                        correlation_id,
                    )
                    result = result.model_copy(update={"content": canonical})
        return _AttemptOutcome(
            result=result,
            gate_result=gate_result,
            request_text=outbound_prompt,
            failure_message=None,
            timeout_result=None,
            thinking_was_off=thinking_is_off(provider_request_options),
            preamble_chars=extraction.preamble_chars,
            output_refusal=output_refusal,
            response_contract_governed=effective_response_contract is not None,
            response_contract_evidence=_response_contract_evidence_for_attempt(
                response_contract=effective_response_contract,
                deliverable_contract=deliverable_contract,
                outbound_system_prompt=outbound_system_prompt,
                validated=gate_result.passed,
                raw_response=result.raw_response,
            ),
        )

    async def _evaluate_quality_gate(
        self,
        *,
        correlation_id: UUID,
        task_type: str,
        prompt: str,
        content: str,
        quality_contract_mode: str,
        acceptance_criteria: tuple[str, ...],
        response_contract: dict[str, object] | None = None,
        deliverable_evidence: ModelDelegationDeliverableEvidence | None = None,
        finish_reason: EnumProviderFinishReason = EnumProviderFinishReason.ABSENT,
        reasoning_stripped_chars: int = 0,
        output_tokens_spent: int = 0,
        grounding_source: str | None = None,
        files_read: tuple[str, ...] = (),
        named_test_run: ModelNamedTestRun | None = None,
        named_tests_requested: bool = False,
    ) -> ModelQualityGateResult:
        """Run the canonical deterministic quality-gate reducer.

        Resolves the task-class DoD checks (``dod_deterministic`` /
        ``dod_heuristic``) from the routing authority — the SAME contract the bus
        routing reducer feeds into the gate — then evaluates the canonical
        ``delta`` reducer. When the task class declares no DoD, the reducer falls
        back to its legacy heuristic checks (refusal/empty/length), so a refusal
        still fails the gate.

        OMN-15196: when the CALLER passes no ``response_contract`` of its own,
        the task class's own DECLARED default (``response_contract_ref`` in
        task_class_contracts.v1.yaml, e.g. the per-role dispatch report contract
        for ``agent_delegation``) is resolved and used instead -- retiring the
        keyword heuristics (``sub_tasks_verified`` et al.) those migrated classes
        used to rely on. An explicit caller-declared ``response_contract`` always
        wins over the task-class default (unchanged precedence); a task class
        that declares no ``response_contract_ref`` resolves ``None`` here exactly
        as before, so this is additive -- unmigrated classes are unaffected.
        """
        effective_response_contract = response_contract
        if effective_response_contract is None:
            effective_response_contract = resolve_task_class_response_contract(
                task_type
            )

        # OMN-16932: the prompt is threaded in so this bus-less path resolves the
        # SAME request-scoped response shape the bus routing reducer resolves. A
        # prompt that declares its own answer shape selects the contract's
        # shape_overrides heuristic band; a prompt that declares nothing resolves
        # UNCONSTRAINED and gets the class DoD unchanged.
        dod_deterministic, dod_heuristic = resolve_task_class_dod_checks(
            task_type, prompt=prompt
        )
        gate_input = ModelQualityGateInput(
            correlation_id=correlation_id,
            task_type=task_type,
            llm_response_content=content,
            dod_deterministic=dod_deterministic,
            dod_heuristic=dod_heuristic,
            quality_contract_mode=cast(EnumQualityContractMode, quality_contract_mode),
            acceptance_criteria=acceptance_criteria,
            deliverable_evidence=deliverable_evidence,
        )

        # OMN-19432: ``grounding_source`` is the prompt as it was stated to the
        # model, facts included, when the task class states facts first. The
        # facts are computed from the prompt, so a count or line number the
        # model was given is grounded, and an identifier in them already occurs
        # in the prompt. ``None`` grounds on ``prompt`` as before.
        # OMN-18297: the prompt is the grounding source. The gate's declared
        # identifier classes are checked against it, so a response citing a
        # pull request, sha or run id that appears nowhere in its own input
        # fails and escalates instead of scoring 1.0. Absent on the bus path
        # (ModelQualityGateIntent carries no prompt), where the gate records
        # the check as skipped rather than passed.
        return evaluate_quality_gate(
            gate_input,
            response_contract=effective_response_contract,
            grounding_source=grounding_source
            if grounding_source is not None
            else prompt,
            files_read=files_read,
            finish_reason=finish_reason,
            reasoning_stripped_chars=reasoning_stripped_chars,
            output_tokens_spent=output_tokens_spent,
            named_test_run=named_test_run,
            named_tests_requested=named_tests_requested,
        )

    async def _apply_answer_gate(
        self,
        *,
        correlation_id: UUID,
        task_type: str,
        producer_model_id: str,
        source: str,
        answer: str,
        gate_result: ModelQualityGateResult,
        named_test_run: ModelNamedTestRun | None,
        named_tests_requested: bool = False,
    ) -> ModelQualityGateResult:
        """Apply node_delegation_answer_gate_compute to a contract pass (OMN-20489).

        Unchanged when the contract already failed (the judge is not paid for
        an answer that is refused anyway), for a class that keeps its contract
        verdict, or for a text class when no judge is wired. A code class needs
        no judge, so its test verdict is applied whenever the contract passed
        (OMN-17427): the receipt then says passed, failed or untested.
        """
        if not gate_result.passed:
            return gate_result
        kind = resolve_answer_gate_kind(task_type)
        if kind is EnumAnswerGateKind.CONTRACT_ONLY:
            return gate_result
        answer_judge = self._answer_judge_for(task_type)
        if kind is EnumAnswerGateKind.TEXT and answer_judge is None:
            return gate_result
        judge = (
            await self._independent_judge_verdict(
                producer_model_id=producer_model_id,
                source=source,
                answer=answer,
                task_type=task_type,
                answer_judge=answer_judge,
            )
            if kind is EnumAnswerGateKind.TEXT
            else None
        )
        gate = HandlerDelegationAnswerGate().handle(
            ModelAnswerGateRequest(
                correlation_id=correlation_id,
                task_type=task_type,
                gate_kind=kind,
                producer_model_id=producer_model_id,
                contract_gate=gate_result,
                judge=judge,
                named_test_run=named_test_run,
            ).retain_named_tests_requested(named_tests_requested)
        )
        logger.info(
            "LocalDelegationDispatch: answer gate kind=%s accepted=%s judge=%s "
            "judge_tokens_in=%s judge_tokens_out=%s tests_passed=%s correlation=%s",
            kind.value,
            gate.accepted,
            f"{judge.backend_id}:{judge.verdict.value}" if judge else "none",
            judge.tokens_in if judge else None,
            judge.tokens_out if judge else None,
            gate.tests_passed,
            correlation_id,
        )
        return gate_as_quality_gate_result(gate_result, gate)

    def _answer_judge_for(self, task_type: str) -> _AsyncAnswerJudge | None:
        """The judge call for ``task_type``: the injected one, else the armed default.

        OMN-20910: a class the answer gate contract arms
        (``independent_judge.armed_task_classes``) gets the routing-contract
        judge call when the caller supplied none. The list ships empty, so an
        unarmed class keeps its contract verdict as before.

        The injected sync judge runs in a worker thread; the routing judge is
        awaited on the running loop.
        """
        if self._answer_judge is not None:
            injected = self._answer_judge

            async def _injected_judge(
                call: ModelAnswerJudgeCall,
            ) -> ModelIndependentJudgeVerdict:
                return await asyncio.to_thread(injected, call)

            return _injected_judge
        if not independent_judge_armed(task_type):
            return None

        async def _routing_judge(
            call: ModelAnswerJudgeCall,
        ) -> ModelIndependentJudgeVerdict:
            return await routing_answer_judge(call, task_type=task_type)

        return _routing_judge

    async def _independent_judge_verdict(
        self,
        *,
        producer_model_id: str,
        source: str,
        answer: str,
        task_type: str,
        answer_judge: _AsyncAnswerJudge | None,
    ) -> ModelIndependentJudgeVerdict | None:
        """Ask the routing contract's judge of another family; ``None`` when none.

        The judge backend is the first routing-contract backend declaring the
        judge capability whose model family differs from the producer's. A
        judge call that raises is recorded as UNAVAILABLE, which the gate
        refuses: a judge that did not answer never accepts.
        """
        if answer_judge is None:
            return None
        selected = select_independent_judge(producer_model_id, load_bifrost_backends())
        if selected is None:
            return None
        system_prompt, user_prompt = with_measured_counts(
            render_judge_prompt(
                instruction="", source=source, answer=answer, task_type=task_type
            ),
            source=source,
            task_type=task_type,
        )
        call = ModelAnswerJudgeCall(
            backend_id=str(selected["backend_id"]),
            model_id=str(selected["model_name"]),
            system_prompt=system_prompt,
            user_prompt=user_prompt,
        )
        try:
            return await answer_judge(call)
        except Exception as exc:  # any judge failure refuses, never accepts
            logger.warning(
                "LocalDelegationDispatch: independent judge %s failed: %s",
                call.backend_id,
                type(exc).__name__,
            )
            return ModelIndependentJudgeVerdict(
                backend_id=call.backend_id,
                model_id=call.model_id,
                verdict=EnumIndependentJudgeVerdict.UNAVAILABLE,
                reason=type(exc).__name__,
            )

    async def _run_named_tests(
        self,
        *,
        task_type: str,
        named_tests: ModelNamedTestSpec | None,
        deliverable: str,
        correlation_id: UUID,
    ) -> ModelNamedTestRun | None:
        """Run the request's named tests against a code-class answer (OMN-21077).

        ``None`` when the class is not a code class, no tests were named, the
        answer is empty, or the run was refused. With tests named, the gate
        then refuses the code answer as INSUFFICIENT; with none named it is
        UNTESTED (OMN-17427).
        """
        if (
            named_tests is None
            or not resolve_task_class_execution_required(task_type)
            or not deliverable.strip()
        ):
            return None
        outcome = await asyncio.to_thread(
            self._named_test_runner,
            ModelNamedTestRunRequest(spec=named_tests, answer_content=deliverable),
        )
        logger.info(
            "LocalDelegationDispatch: named test run status=%s correlation=%s %s",
            outcome.status.value,
            correlation_id,
            outcome.detail.splitlines()[0] if outcome.detail else "",
        )
        return outcome.run

    def _project_evidence(
        self,
        *,
        correlation_id: UUID,
        task_type: str,
        endpoint_ref: str,
        model_id: str,
        result: ModelLlmDelegationCallResult,
        prompt: str,
        source_session_id: str | None,
        tenant_id: str | None,
        quality_passed: bool,
        failure_message: str,
        cost_usd: Decimal,
        baseline_savings: ModelBaselineSavings | None,
        escalation_count: int,
        attempts: Sequence[Mapping[str, object]],
        actual_score: float | None,
        required_bar: float | None,
        attribution: Mapping[str, str] | None = None,
        attempt_usage: Sequence[_AttemptUsage] = (),
        trace_id: UUID | None = None,
        queue_wait_ms: int | None = None,
        started_monotonic: float | None = None,
        provenance: ModelDelegationProvenance | None = None,
        rule_evaluations: tuple[ModelQualityRuleEvaluation, ...] = (),
    ) -> None:
        """Materialize a delegation_events row via the canonical projection.

        Builds the delegate-skill terminal payload and runs it through the SAME
        ``HandlerProjectionDelegation`` the bus runtime uses, against the local
        SQLite projection target. Best-effort: a projection failure is logged and
        swallowed so the delegation response is never broken by an evidence write.

        OMN-13849: ``cost_usd`` is the CUMULATIVE metered spend banked across every
        attempted tier (the final tier + every rejected escalation attempt), so the
        row's cost reflects each attempt's real metered cost and never drops a
        rejected metered attempt's spend. ``escalation_count`` records how many
        up-tier re-dispatches occurred.

        OMN-18889: ``attempts`` is the per-rung ladder the caller has already
        built. It is not decoration. ``reduce_delegation_attempts`` derives the
        terminal cause FROM the ladder when one exists and only falls back to
        sniffing ``failure_message`` for quota phrasing when it is empty -- so
        omitting it here did not merely leave ``attempt_history`` empty, it
        routed every local terminal through the text fallback, where a run
        whose rungs answered and were refused on quality could be recorded as
        a provider quota failure.

        OMN-20006: ``attempt_usage`` is what each banked call consumed, in
        order. It becomes one usage-by-model-day call per call that reached a
        provider, on that call's own model and with its own usage source, so an
        escalated run's cost splits per model and still sums to ``cost_usd``.
        Empty (the default, for callers that project no usage) writes none.
        """
        payload: dict[str, object] = {
            "status": "completed" if quality_passed else "failed",
            "correlation_id": str(correlation_id),
            "task_type": task_type,
            "provider": endpoint_ref,
            "model_name": model_id,
            "prompt_text": prompt,
            "response": result.content or failure_message or "",
            "quality_gate_passed": quality_passed,
            "quality_gates_failed": [] if quality_passed else [failure_message],
            "error_message": failure_message,
            "escalation_count": escalation_count,
            # OMN-21213: the typed ``transition`` stays in the in-process result;
            # the released wire record does not carry it yet, so the evidence
            # row reads it from ``acceptance_detail``.
            "attempts": stamp_attempt_lineage(
                [
                    {
                        key: value
                        for key, value in attempt.items()
                        if key != "transition"
                    }
                    for attempt in attempts
                ],
                correlation_id=correlation_id,
            ),
            # OMN-19448: the deciding inference result's stop reason.
            "finish_reason": result.finish_reason.value,
            "truncated": is_truncated_by_output_budget(result.finish_reason),
            # OMN-18889 (score half, plan row G2): the terminal attempt's graded
            # score and the class's declared bar. Keyword-only with no default,
            # so every call site states whether its terminal was scored; the
            # transport-failure terminal passes None for both, never 0.0.
            "actual_score": actual_score,
            "required_bar": required_bar,
            "metrics": {
                "input_tokens": result.tokens_in,
                "output_tokens": result.tokens_out,
                "total_tokens": result.tokens_in + result.tokens_out,
                "latency_ms": result.latency_ms,
                "cost_usd": float(cost_usd),
                "cost_measured": _RUN_PRICE_SOURCE.recorded_as_measured(
                    attempt_usage, result
                ),
                "cost_savings_usd": (
                    baseline_savings.savings_usd
                    if baseline_savings is not None
                    and baseline_savings.savings_usd is not None
                    else 0.0
                ),
                **(
                    {
                        "premium_counterfactual": (
                            baseline_savings.premium_counterfactual.model_dump(
                                mode="json"
                            )
                        )
                    }
                    if baseline_savings is not None
                    and baseline_savings.premium_counterfactual is not None
                    else {}
                ),
            },
        }
        if baseline_savings is not None:
            # OMN-17427: the row records the baseline its saving was stated
            # against, where it used to record a manifest version of 0.
            payload.update(
                {
                    "model_cloud_baseline": baseline_savings.baseline.model,
                    "baseline_source": baseline_savings.baseline.selection_case,
                    "baseline_state": baseline_savings.baseline.state,
                    "pricing_manifest_version": (
                        baseline_savings.baseline.pricing_manifest_version
                    ),
                }
            )
        # The terminal projection types session_id as UUID | None; only forward a
        # UUID-parseable value so a free-text local session id never fails the
        # evidence write (the row materializes either way).
        if source_session_id:
            try:
                payload["session_id"] = str(UUID(source_session_id))
            except ValueError:
                logger.debug(
                    "non-UUID session id %r omitted from evidence row",
                    source_session_id,
                )
        # OMN-20606: who issued the run and what it follows. The handler's own
        # terminal carries the caller lane and ticket, but on this in-process
        # path only THIS payload reaches the bus, and it named neither, so every
        # in-process fallback row on the dev lane had an empty caller_lane and
        # nothing linking it to the failed delegation it answered. The handler
        # has already validated each value; only the named keys are copied.
        for key, value in (attribution or {}).items():
            if key in _EVIDENCE_ATTRIBUTION_KEYS and value:
                payload[key] = value
        # OMN-26620 AC56: the projection types a synthetic run (a model check,
        # a probe) as experiment from this; without it the run counts as real.
        if provenance is not None:
            payload["provenance"] = provenance.model_dump(mode="json")
        # OMN-19448: accepted runs mirror the runtime's completed/usable pair.
        # OMN-19448: failed runs need gate-branch evidence this payload lacks.
        # OMN-28293: the row reads whether a code answer's tests ran.
        if rule_evaluations:
            payload["rule_evaluations"] = [
                e.model_dump(mode="json") for e in rule_evaluations
            ]
        if quality_passed:
            payload["operational_outcome"] = (
                EnumDelegationOperationalOutcome.COMPLETED.value
            )
            payload["content_verdict"] = EnumDelegationContentVerdict.USABLE.value
        # OMN-19448: only this terminal reaches the in-process projection and bus.
        # Preserve measured zero; absent inputs mean unmeasured, never zero.
        if trace_id is not None:
            payload["trace_id"] = str(trace_id)
        if queue_wait_ms is not None:
            payload["queue_wait_ms"] = max(0, queue_wait_ms)
        if started_monotonic is not None:
            payload["execution_duration_ms"] = max(
                0, int((time.monotonic() - started_monotonic) * 1000.0)
            )
        # OMN-14058 (OPERATOR-ACCEPTED INTERIM): forward the request-acceptance
        # tenant_id so the evidence row stamps a real tenant.
        #
        # OMN-16831 (operator ruling 2026-08-28, option D), item 4: this used to
        # be `if tenant_id:` -- when no tenant resolved, the key was OMITTED so
        # that the column's `DEFAULT 'omninode'` supplied one. That is a write
        # that depends on a specific isolation mechanism still being in force,
        # and it records nothing an OMN-15359 replay could route. The evidence
        # row now always carries an explicitly recorded value: the resolved
        # tenant when there is one, otherwise the house tenant slug.
        #
        # Deliberately the SLUG, not `house_tenant_write_stamp(table=...)`'s
        # table-resolved representation: this payload is not the final row.
        # It becomes `row_model.tenant_id` in
        # HandlerProjectionDelegation.project_delegate_skill_terminal, which
        # independently calls `resolve_tenant_uuid_or_none` on it to produce
        # `delegation_events`' UUID column value -- the same treatment a real
        # resolved tenant slug already receives there. Pre-resolving to the
        # UUID string here fed that UUID string back into
        # `resolve_tenant_uuid_or_none` as if it were a slug, which raises
        # (`_LEGACY_TENANT_UUID_MAP` keys are slugs, not UUID strings) --
        # caught by the full suite, not by this ticket's own narrower local
        # selection (tests/unit/nodes/node_delegate_skill_orchestrator/test_local_dispatch_evidence.py
        # and siblings, which exercise the no-configured-tenant fallback).
        #
        # OMN-18699 REPLACES the `or HOUSE_TENANT_SLUG` this line used to carry.
        # That fallback is what made 258 rows in this machine's own local store
        # indistinguishable from OmniNode's: every local run on an install with
        # no resolved tenant was recorded as the house one. `dispatch` now
        # refuses before reaching here when the install has minted no identity,
        # so `tenant_id` is a real, deployment-scoped value by the time it
        # arrives -- and the assertion below states that rather than quietly
        # re-substituting a constant if some future caller reaches this method
        # by another route. The value is the minted UUID, which
        # `resolve_registry_tenant_uuid` confirms against the local store's own
        # `tenant_registry_mirror` row (written by `onex local init`) exactly as
        # it confirms a cloud tenant against the deployed mirror.
        if not tenant_id:
            raise TenantContextMissingError(
                "OMN-18699: refusing to write a local evidence row with no "
                "tenant identity. This is unreachable through dispatch(), which "
                "refuses first; reaching it means a caller bypassed that seam. "
                "No identity will be invented or defaulted for it."
            )
        payload["tenant_id"] = tenant_id
        terminal_at: datetime | None = None
        try:
            # The projection confirms a UUID identity against the evidence
            # store's own tenant_registry_mirror. `onex local init` writes that
            # row into the install's store; this keeps a REDIRECTED local sqlite
            # target (an overlay, a test) consistent with the install it belongs
            # to. Bounded to this install's own minted identity and to a local
            # sqlite target -- see ensure_install_identity_mirrored. INSIDE the
            # best-effort guard with the projection it serves: an evidence
            # target that cannot be written is already handled below, and
            # hoisting this out would make an unwritable store break the
            # delegation RESPONSE, which is the one thing this method promises
            # never to do.
            ensure_install_identity_mirrored(self._evidence_db)
            from omnimarket.models.delegation.wire.model_delegate_skill_terminal_projection import (
                ModelDelegateSkillTerminalProjection,
            )

            terminal = ModelDelegateSkillTerminalProjection.from_payload(payload)
            # OMN-26690: a run no rung passed goes back to its caller, and the
            # receipt says so. The row must say the same: with no declared
            # cause the projection reads the ladder as quality_gate_refused.
            if ladder_is_handed_back(
                terminal.attempts,
                failed=not quality_passed,
                error_message=failure_message,
            ):
                payload["terminal_failure_cause"] = (
                    EnumDelegationTerminalFailureCause.RETURNED_TO_CALLER.value
                )
                payload["terminal_failure_reason"] = resolve_end_of_ladder_reason(
                    terminal.attempts
                ).value
                terminal = ModelDelegateSkillTerminalProjection.from_payload(payload)
            projected = self._projection_handler.project_delegate_skill_terminal(
                terminal,
                self._evidence_db,
                price=_RUN_PRICE_SOURCE.columns(attempt_usage, terminal),
            )
            if projected.rows_upserted > 0:
                # The row's created_at is this instant (OMN-13171).
                terminal_at = terminal.emitted_at
            try:
                call_event = ModelLlmCallCompletedEvent(
                    call_id=str(correlation_id),
                    model_name=model_id,
                    prompt_tokens=result.tokens_in,
                    completion_tokens=result.tokens_out,
                    total_tokens=result.tokens_in + result.tokens_out,
                    estimated_cost_usd=_RUN_PRICE_SOURCE.run_cost(
                        cost_usd, attempt_usage, self._evidence_db
                    ),
                    # Token telemetry; unknown pricing remains separate in the
                    # terminal's cost_measured and cost usage rollup below.
                    usage_source=result.usage_source,
                    # The per-call dedup key folds session_id and the tokens
                    # only, so a session-less run keys on its own correlation
                    # id: two runs with equal tokens are two rows.
                    session_id=(
                        f"{terminal.session_id}:{correlation_id}"
                        if terminal.session_id is not None
                        else str(correlation_id)
                    ),
                )
                HandlerProjectionLlmCost().project(call_event, self._evidence_db)
            except Exception:
                logger.warning(
                    "Failed to project local LLM call metrics for correlation_id=%s",
                    correlation_id,
                    exc_info=True,
                )
            # OMN-20006: the run's calls, each on its own model, folded into the
            # usage-by-model-day tables the Usage page reads.
            self._project_usage(
                correlation_id=correlation_id,
                tenant_id=tenant_id,
                emitted_at=terminal.emitted_at,
                attempt_usage=attempt_usage,
            )
        except Exception:
            logger.warning(
                "Failed to project local delegation evidence for correlation_id=%s",
                correlation_id,
                exc_info=True,
            )
        if terminal_at is not None:
            self._refresh_metering_summary(
                correlation_id=correlation_id,
                tenant_id=tenant_id,
                terminal_at=terminal_at,
            )
            self._record_credential_last_used(
                correlation_id=correlation_id, secret_ref=result.secret_ref
            )
        # OMN-20154: the SAME terminal the local row was projected from also
        # goes on the bus, on this node's own contract terminal topic, so the
        # platform's delegation_events (which the dashboards, quota tracking
        # and the DoD overlay read) holds this run too. Before this, every
        # in-process `onex delegate` a lane ran lived only in the machine's
        # local store. Idempotent downstream: the projection upserts on
        # correlation_id.
        self._publish_terminal(payload, quality_passed=quality_passed)

    def _record_credential_last_used(
        self, *, correlation_id: UUID, secret_ref: str | None
    ) -> None:
        """Stamp the run's key with the run's terminal time (OMN-19996).

        The time is the ``timestamp`` the evidence row was just stored with,
        read back rather than re-derived, so the Credentials page and the
        run's own row show one instant. No tenant predicate: this store is one
        install's own file, and its keys carry the tenant given to
        ``onex secret`` (for example ``dev``), not the install's minted
        identity the run is recorded under. A run that resolved no key, and a
        key with no catalog row, record nothing. Best-effort like the evidence
        write: a failure is logged and the delegation response is untouched.
        """
        if not secret_ref:
            return
        try:
            rows = self._evidence_db.query(
                "delegation_events", {"correlation_id": str(correlation_id)}
            )
            stored = rows[0].get("timestamp") if rows else None
            if stored is None:
                return
            used_at = (
                stored.isoformat() if isinstance(stored, datetime) else str(stored)
            )
            apply_credential_last_used(secret_ref, used_at, self._evidence_db)
        except Exception:
            logger.warning(
                "Failed to record credential last use for correlation_id=%s",
                correlation_id,
                exc_info=True,
            )

    def _project_refusal(
        self,
        *,
        correlation_id: UUID,
        task_type: str,
        endpoint_ref: str,
        model_id: str,
        prompt: str,
        source_session_id: str | None,
        tenant_id: str | None,
        failure_message: str,
        attribution: Mapping[str, str] | None = None,
        trace_id: UUID | None = None,
        queue_wait_ms: int | None = None,
        started_monotonic: float | None = None,
        returned_reason: EnumDelegationEndOfLadderReason | None = None,
    ) -> None:
        """Record a run refused before any rung was dispatched (OMN-21305).

        With ``returned_reason`` the run had no model it could call and went
        back to its caller (OMN-23165); the row says so instead of a refusal.

        The terminal carries no attempts and declares ``refused_before_dispatch``,
        the one cause the OMN-19004 construction guard allows with a zero count,
        so the row the projection writes is failed, typed and attributed to the
        run. No call was made, so unlike ``_project_evidence`` this writes no
        LLM call metric and no usage. Best-effort like the evidence write: a
        projection failure is logged and the refusal still reaches the caller.
        """
        payload: dict[str, object] = {
            "status": "failed",
            "correlation_id": str(correlation_id),
            "task_type": task_type,
            "provider": endpoint_ref,
            "model_name": model_id,
            "prompt_text": prompt,
            "response": failure_message,
            "quality_gate_passed": False,
            "quality_gates_failed": [failure_message],
            "error_message": failure_message,
            "escalation_count": 0,
            "attempts": [],
            # Stated, not derived: an omitted count keeps a floor of one, and
            # only a producer that knows nothing was attempted may state zero.
            "attempts_count": 0,
            "terminal_failure_cause": (
                EnumDelegationTerminalFailureCause.REFUSED_BEFORE_DISPATCH.value
                if returned_reason is None
                else EnumDelegationTerminalFailureCause.RETURNED_TO_CALLER.value
            ),
            **(
                {}
                if returned_reason is None
                else {"terminal_failure_reason": returned_reason.value}
            ),
            "metrics": {
                "input_tokens": 0,
                "output_tokens": 0,
                "total_tokens": 0,
                "latency_ms": 0,
                "cost_usd": 0.0,
                "cost_savings_usd": 0.0,
            },
        }
        if source_session_id:
            try:
                payload["session_id"] = str(UUID(source_session_id))
            except ValueError:
                logger.debug(
                    "non-UUID session id %r omitted from refusal row",
                    source_session_id,
                )
        for key, value in (attribution or {}).items():
            if key in _EVIDENCE_ATTRIBUTION_KEYS and value:
                payload[key] = value
        if trace_id is not None:
            payload["trace_id"] = str(trace_id)
        if queue_wait_ms is not None:
            payload["queue_wait_ms"] = max(0, queue_wait_ms)
        if started_monotonic is not None:
            payload["execution_duration_ms"] = max(
                0, int((time.monotonic() - started_monotonic) * 1000.0)
            )
        if not tenant_id:
            raise TenantContextMissingError(
                "OMN-18699: refusing to write a local refusal row with no tenant "
                "identity. dispatch() resolves the tenant before routing, so "
                "reaching this means a caller bypassed that seam."
            )
        payload["tenant_id"] = tenant_id
        terminal_at: datetime | None = None
        try:
            ensure_install_identity_mirrored(self._evidence_db)
            from omnimarket.models.delegation.wire.model_delegate_skill_terminal_projection import (
                ModelDelegateSkillTerminalProjection,
            )

            terminal = ModelDelegateSkillTerminalProjection.from_payload(payload)
            projected = self._projection_handler.project_delegate_skill_terminal(
                terminal, self._evidence_db
            )
            if projected.rows_upserted > 0:
                terminal_at = terminal.emitted_at
        except Exception:
            logger.warning(
                "Failed to project the refusal row for correlation_id=%s",
                correlation_id,
                exc_info=True,
            )
            return
        if terminal_at is not None:
            self._refresh_metering_summary(
                correlation_id=correlation_id,
                tenant_id=tenant_id,
                terminal_at=terminal_at,
            )
        self._publish_terminal(payload, quality_passed=False)

    def _project_usage(
        self,
        *,
        correlation_id: UUID,
        tenant_id: str,
        emitted_at: datetime,
        attempt_usage: Sequence[_AttemptUsage],
    ) -> None:
        """Fold each call into the usage-by-model-day tables (OMN-20006).

        One call per attempt that reached a provider, on the model that served
        it, with its own cost and usage source: an escalated run's spend is
        split per model, and an attempt whose cost was not measured is never
        booked as measured because a later one was. A call that carried no
        usage at all (refused before a provider answered) is not a usage call;
        its banked cost is zero, so the per-model sum still equals the run's
        cost. A single call keeps the run's correlation id as its key; several
        take ``<correlation id>:<n>`` in attempt order.

        Tokens follow the one definition ``onex metering`` reads: the deciding
        attempt's (the last one banked, whose tokens the delegation row
        records). Every earlier attempt's call carries 0 tokens, so the window's
        usage tokens equal metering's token totals (AC1). The columns are NOT
        NULL, so 0 here means "not counted under that definition", not a
        measured zero. Counting escalated-from attempts' tokens belongs in the
        metering summary, so the CLI and the page move together.

        Every call carries the run's tier, read from the delegation row the
        terminal has just written (OMN-20755's rule), so the tier joins the
        usage row key and one run never splits across tiers (OMN-21015 AC4,
        per the 2026-10-14 ruling). A row with no tier, or a failed read,
        books the calls under not_tier_routed, never under a guessed tier.

        Dated by the terminal's own emitted_at, so its UTC day is the
        delegation row's. Each call has its own guard: a failed usage write
        must neither break the response nor take the call-metrics row, or
        another attempt's usage, down with it.
        """
        run_cost_tier_name = self._recorded_run_tier(correlation_id)
        deciding = len(attempt_usage) - 1
        calls = [
            (index == deciding, usage)
            for index, usage in enumerate(attempt_usage)
            if usage.carries_usage
        ]
        for ordinal, (is_deciding, usage) in enumerate(calls, start=1):
            call_id = (
                str(correlation_id)
                if len(calls) == 1
                else f"{correlation_id}:{ordinal}"
            )
            try:
                usage_event = ModelUsageCallEvent(
                    call_id=call_id,
                    model_name=usage.model_id,
                    tenant_id=tenant_id,
                    prompt_tokens=usage.result.tokens_in if is_deciding else 0,
                    completion_tokens=usage.result.tokens_out if is_deciding else 0,
                    estimated_cost_usd=float(usage.result.actual_cost_usd),
                    usage_source=_RUN_PRICE_SOURCE.usage_source(
                        usage, self._evidence_db
                    ),
                    cost_tier_name=run_cost_tier_name,
                    backend=usage.backend,
                    timestamp=emitted_at,
                )
                apply_usage_call(
                    # OMN-28794: the projection handler the container holds,
                    # never one built at this call site (handler-di-gate K1).
                    USAGE_PROJECTION_BY_MODEL_DAY.handle(usage_event),
                    self._evidence_db,
                )
            except Exception:
                logger.warning(
                    "Failed to project local usage-by-model-day for "
                    "correlation_id=%s call_id=%s",
                    correlation_id,
                    call_id,
                    exc_info=True,
                )

    def _recorded_run_tier(self, correlation_id: UUID) -> str:
        """The routing tier the run's delegation row records, "" when it has none."""
        try:
            rows = self._evidence_db.query(
                _DELEGATION_EVENTS_TABLE, {"correlation_id": str(correlation_id)}
            )
        except Exception:
            logger.warning(
                "Failed to read the routing tier for correlation_id=%s",
                correlation_id,
                exc_info=True,
            )
            return ""
        tier = rows[0].get("cost_tier_name") if rows else None
        return tier if isinstance(tier, str) else ""

    def _refresh_metering_summary(
        self, *, correlation_id: UUID, tenant_id: str, terminal_at: datetime
    ) -> None:
        """End-of-delegate metering refresh (OMN-19977), after the terminal row.

        In mode 1 the metering fold runs in-process at the end of each
        ``onex delegate``: the run's UTC day and the all row, or every row for
        the tenant when the baseline or pricing manifest changed. It runs only
        once the terminal row is durable, and only on the local SQLite evidence
        store; a store bound by overlay to a shared database (OMN-14015) has its
        own lane writer, which this process must not fold local runs into.

        A failure never fails the delegation, and is never silent: it is logged
        and said on stderr, where ``onex delegate``'s caller sees it, and
        ``onex metering`` then reports the row as stale until the next run.
        """
        if not isinstance(self._evidence_db, SqliteDatabaseAdapter):
            logger.debug(
                "metering summary refresh skipped for correlation_id=%s: the "
                "evidence store is not the local SQLite file",
                correlation_id,
            )
            return
        store = self._evidence_db.db_path
        try:
            refresh_metering_after_terminal(
                store,
                tenant_id=tenant_id,
                terminal_at=terminal_at,
                # OMN-20557: folded under the baseline this run resolved.
                baseline_model=resolve_baseline_model(
                    overlay={}, store={}, session_model=current_session_model.get()
                ).model,
                publisher=self._metering_refresh_publisher
                or InProcessMeteringRefreshPublisher(store),
            )
        except Exception as exc:
            logger.warning(
                "metering summary refresh failed for correlation_id=%s",
                correlation_id,
                exc_info=True,
            )
            sys.stderr.write(
                f"onex: delegation {correlation_id} finished, but its metering "
                f"summary was not refreshed ({type(exc).__name__}: {exc}). "
                "`onex metering` reports the row as stale until the next "
                "delegation refreshes it.\n"
            )

    def _publish_terminal(
        self, payload: Mapping[str, object], *, quality_passed: bool
    ) -> None:
        # OMN-28794: the declared terminal topic comes from the handler the
        # container holds, never from this module reading its own contract.
        topic = TERMINAL_TOPICS.handle(success=quality_passed)
        if topic is None:
            return
        correlation = str(payload.get("correlation_id") or "")
        self._terminal_publisher.publish(
            topic=topic,
            event_type=(
                "delegate_skill.completed"
                if quality_passed
                else "delegate_skill.failed"
            ),
            payload=payload,
            event_id=f"delegate-skill-terminal-{correlation}",
            correlation_id=correlation or None,
            partition_key=correlation or None,
        )


#: The attribution keys the in-process evidence terminal carries (OMN-20606):
#: the caller lane, the ticket, and the delegation lineage. Each key is the
#: terminal key and the delegation_events column of the same name.
_EVIDENCE_ATTRIBUTION_KEYS: frozenset[str] = frozenset(
    {DELEGATION_CALLER_LANE_METADATA_KEY, DELEGATION_TICKET_METADATA_KEY} | LINEAGE_KEYS
)


@dataclass(frozen=True, slots=True)
class _AttemptUsage:
    """What one banked effect call consumed, on the model that served it."""

    model_id: str
    # OMN-26688 AC3: the model the call was priced as, which the provider need not serve.
    asked_model_id: str
    # OMN-25861: the alias the attempt reached its model through: the backend_id of a
    # customer's own BYOK route (byok-reflection, a registered named connection), else
    # the model itself, which the usage row counts as direct and lists nothing for (D1).
    # Required, so no build site can leave it out; None when the route could not be
    # classified, which the row serves as unknown, never as direct (JG-19).
    backend: str | None
    # OMN-26688 AC3: the tier it ran in and the call's own result, which names where its
    # price came from. The projection reads both; neither goes on the wire.
    tier: str
    result: ModelLlmDelegationCallResult

    @classmethod
    def of(
        cls,
        result: ModelLlmDelegationCallResult,
        *,
        backend: ModelResolvedDelegationBackend,
    ) -> _AttemptUsage:
        model_id = result.served_model_id or backend.model_id
        # The provider has answered and its cost is banked by now: classifying the route
        # (which may read the credential store) must not break the run (OMN-25861).
        alias: str | None
        try:
            alias = backend.backend_id if _is_customer_byok_route(backend) else model_id
        except Exception:
            logger.warning(
                "could not tell whether backend %s is a customer BYOK route; its usage "
                "call books no backend",
                backend.backend_id,
                exc_info=True,
            )
            alias = None
        return cls(
            model_id=model_id,
            asked_model_id=backend.model_id,
            backend=alias,
            tier=_routing_tier_name(backend),
            result=result,
        )

    @property
    def carries_usage(self) -> bool:
        """A provider answered, or the call still recorded tokens or cost."""
        call = self.result
        return call.success or any(
            (call.actual_cost_usd, call.tokens_in, call.tokens_out)
        )


class _AttemptOutcome:
    """Outcome of one dispatch attempt (effect + gate) for the escalation loop.

    Exactly one of these shapes holds:
      * ``result`` set + ``gate_result`` set — the effect succeeded and the gate
        ran; the loop inspects ``gate_result.passed`` to accept or escalate.
      * ``result`` set + ``gate_result`` None — the effect returned a transport
        failure (``result.success`` is False); the loop terminates FAILED.
      * ``result`` None + ``failure_message`` + ``timeout_result`` set — the effect
        timed out; the loop projects ``timeout_result`` and terminates FAILED.
    """

    __slots__ = (
        "failure_message",
        "gate_result",
        "output_refusal",
        "preamble_chars",
        "request_text",
        "response_contract_evidence",
        "response_contract_governed",
        "result",
        "thinking_was_off",
        "timeout_result",
    )

    def __init__(
        self,
        *,
        result: ModelLlmDelegationCallResult | None,
        gate_result: ModelQualityGateResult | None,
        failure_message: str | None,
        timeout_result: ModelLlmDelegationCallResult | None,
        preamble_chars: int,
        output_refusal: ModelDelegationOutputRefusal | None,
        response_contract_evidence: ModelDelegationContractEvidence | None = None,
        request_text: str | None = None,
        response_contract_governed: bool = False,
        thinking_was_off: bool = False,
    ) -> None:
        self.thinking_was_off = thinking_was_off
        self.result = result
        self.gate_result = gate_result
        self.failure_message = failure_message
        self.timeout_result = timeout_result
        self.preamble_chars = preamble_chars
        self.output_refusal = output_refusal
        self.response_contract_evidence = response_contract_evidence
        self.request_text = request_text
        # OMN-21077: the gate validated a response contract in place of the
        # class DoD, so the executed-test rule is not the check set in force.
        self.response_contract_governed = response_contract_governed

    def recorded_backend(
        self, backend: ModelResolvedDelegationBackend
    ) -> ModelResolvedDelegationBackend:
        if self.result is not None and self.result.local_output_ceiling is not None:
            return backend.model_copy(
                update={"max_tokens": self.result.local_output_ceiling}
            )
        return backend


_SPLIT_BANDS: dict[str, EnumDelegationSizeBand] = {
    "S": EnumDelegationSizeBand.SMALL,
    "M": EnumDelegationSizeBand.MEDIUM,
    "L": EnumDelegationSizeBand.LARGE,
}


class _LocalShrinkPorts:
    """The model calls of the shrink path, made through this port's own attempt (OMN-20172).

    Units run on the backend that failed, with the request's own acceptance
    criteria, system prompt and response format, and each answer is gated and
    checked against the class rubric at unit level. A failed unit escalated alone
    goes to the next responder in the class chain through the same single-attempt
    path. The whole is checked once, with the whole-level criteria.
    """

    def __init__(
        self,
        *,
        run_attempt: Callable[..., Awaitable[_AttemptOutcome]],
        is_accepted: Callable[..., bool],
        next_backend: Callable[..., ModelResolvedDelegationBackend | None],
        may_not_get: Callable[[ModelResolvedDelegationBackend], str | None],
        evaluate_gate: Callable[..., Awaitable[ModelQualityGateResult]],
        caps: ModelShrinkRetryCaps,
        backend: ModelResolvedDelegationBackend,
        task_type: str,
        prompt: str,
        correlation_id: UUID,
        max_tokens: int | None,
        temperature: float | None,
        quality_contract_mode: str,
        acceptance_criteria: tuple[str, ...],
        system_prompt: str | None,
        response_format: dict[str, object] | None,
        size_band: str | None,
    ) -> None:
        self._run_attempt = run_attempt
        self._is_accepted = is_accepted
        self._next_backend = next_backend
        self._may_not_get = may_not_get
        self._evaluate_gate = evaluate_gate
        self._caps = caps
        self._backend = backend
        self._task_type = task_type
        self._prompt = prompt
        self._correlation_id = correlation_id
        self._max_tokens = max_tokens
        self._temperature = temperature
        self._quality_contract_mode = quality_contract_mode
        self._acceptance_criteria = acceptance_criteria
        self._system_prompt = system_prompt
        self._response_format = response_format
        self._size_band = size_band
        self.whole_gate_result: ModelQualityGateResult | None = None
        # OMN-28676: the files read for the unit answers that are in the whole.
        self._files_read: tuple[str, ...] = ()

    async def _run(
        self,
        backend: ModelResolvedDelegationBackend,
        unit: ModelDelegationSplitUnit,
        *,
        stands_if_refused: bool = False,
    ) -> ModelShrinkUnitOutcome:
        unit_prompt = self._caps.prompt_for(unit_slice_text(unit))
        outcome = await self._run_attempt(
            backend=backend,
            prompt=unit_prompt,
            task_type=self._task_type,
            correlation_id=self._correlation_id,
            max_tokens=self._max_tokens,
            quality_contract_mode=self._quality_contract_mode,
            acceptance_criteria=self._acceptance_criteria,
            system_prompt=self._system_prompt,
            temperature=self._temperature,
            response_format=self._response_format,
        )
        backend = outcome.recorded_backend(backend)
        attempt: dict[str, object] = {
            "tier": _routing_tier_name(backend),
            "backend_id": backend.backend_id,
            "model_id": backend.model_id,
            "host": endpoint_host(backend.endpoint_ref),
            "configuration": _attempt_configuration(
                backend, max_tokens=self._max_tokens, temperature=self._temperature
            ),
            "size_band": unit.size_band.value,
            "quality_gate_passed": False,
        }
        result, gate = outcome.result, outcome.gate_result
        if result is None or gate is None:
            attempt["error_message"] = outcome.failure_message or "no answer"
            _record_endpoint_source(attempt, backend)
            return ModelShrinkUnitOutcome(answer="", passed=False, attempt=attempt)
        verdict = record_attempt_rubric_verdict(
            task_class=self._task_type,
            request_text=unit_slice_text(unit),
            answer_text=result.content or "",
        )
        gate = apply_measured_rubric(gate, verdict, task_class=self._task_type)
        passed = self._is_accepted(self._task_type, gate)
        if (passed or stands_if_refused) and (result.content or "").strip():
            self._files_read += FILES_READ.handle(result)
        attempt.update(
            {
                "quality_gate_passed": passed,
                "quality_score": gate.quality_score,
                "cost_usd": float(result.actual_cost_usd),
                "duration_ms": result.latency_ms,
                "error_message": "; ".join(gate.failure_reasons),
                "failure_class": (
                    None
                    if passed
                    else EnumDelegationFailureClass.RUBRIC_FAILED.value
                    if gate.fail_category == "rubric_failed"
                    else EnumDelegationFailureClass.QUALITY_GATE_FAILED.value
                ),
                "rubric_verdict": verdict.model_dump(mode="json"),
            }
        )
        _record_endpoint_source(attempt, backend)
        return ModelShrinkUnitOutcome(
            answer=result.content or "", passed=passed, attempt=attempt
        )

    async def run_unit(self, unit: ModelDelegationSplitUnit) -> ModelShrinkUnitOutcome:
        return await self._run(self._backend, unit)

    async def escalate_unit(
        self, unit: ModelDelegationSplitUnit
    ) -> ModelShrinkUnitOutcome:
        """The failed unit alone, on the next responder in the class chain."""
        current = _routing_tier_name(self._backend)
        next_backend = self._next_backend(
            current_tier=current,
            task_type=self._task_type,
            excluded_tiers=frozenset({current}),
            excluded_backend_refs=frozenset({self._backend.backend_id}),
            spread_key=str(self._correlation_id),
        )
        if next_backend is None or self._may_not_get(next_backend):
            # No other responder may be asked: the unit's answer from this model
            # stands unaccepted and the whole check below decides. A part keeps to
            # the same rules as the whole task (OMN-26620 AC201).
            return await self._run(self._backend, unit, stands_if_refused=True)
        return await self._run(next_backend, unit, stands_if_refused=True)

    async def check_whole(self, answer: str) -> ModelShrinkWholeCheck:
        gate = await self._evaluate_gate(
            correlation_id=self._correlation_id,
            task_type=self._task_type,
            prompt=self._prompt,
            content=answer,
            files_read=self._files_read,
            quality_contract_mode=self._quality_contract_mode,
            acceptance_criteria=self._acceptance_criteria,
        )
        verdict = record_attempt_rubric_verdict(
            task_class=self._task_type,
            request_text=self._prompt,
            answer_text=answer,
        )
        gate = apply_measured_rubric(gate, verdict, task_class=self._task_type)
        passed = self._is_accepted(self._task_type, gate)
        if passed:
            self.whole_gate_result = gate
        return ModelShrinkWholeCheck(
            passed=passed,
            attempt={
                "tier": _routing_tier_name(self._backend),
                "backend_id": self._backend.backend_id,
                "model_id": self._backend.model_id,
                "configuration": _attempt_configuration(
                    self._backend,
                    max_tokens=self._max_tokens,
                    temperature=self._temperature,
                ),
                "size_band": self._size_band,
                "quality_gate_passed": passed,
                "quality_score": gate.quality_score,
                "error_message": "; ".join(gate.failure_reasons),
                "failure_class": (
                    None
                    if passed
                    else EnumDelegationFailureClass.RUBRIC_FAILED.value
                    if gate.fail_category == "rubric_failed"
                    else EnumDelegationFailureClass.QUALITY_GATE_FAILED.value
                ),
                "rubric_verdict": verdict.model_dump(mode="json"),
            },
        )


__all__ = ["LocalDelegationDispatchPort"]
