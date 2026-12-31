# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

# Copyright (c) 2026 OmniNode Team
"""Delegation orchestrator handler with correlation_id-keyed FSM.

Coordinates the full delegation workflow:
1. Receive ModelDelegationRequest -> state RECEIVED
2. Invoke routing reducer -> state ROUTED
3. Invoke LLM inference effect -> state INFERENCE_COMPLETED
4. Invoke quality gate reducer -> state GATE_EVALUATED
5. Emit delegation-completed or delegation-failed -> COMPLETED | FAILED

The FSM is replay-safe: duplicate events for the same correlation_id
are rejected if the workflow is already in or past that state.

Related:
    - OMN-7040: Node-based delegation pipeline
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from collections.abc import Callable, Mapping, MutableMapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, ClassVar, Final, Literal, cast
from urllib.parse import urlparse
from uuid import UUID, uuid4, uuid5

import yaml
from omnibase_core.enums.enum_agent_task_lifecycle_type import (
    EnumAgentTaskLifecycleType,
)
from omnibase_core.enums.enum_delegation_failure_class import (
    EnumDelegationFailureClass as CoreDelegationFailureClass,
)
from omnibase_core.enums.enum_tier_cost_type import EnumTierCostType
from omnibase_core.models.contracts.subcontracts.model_fsm_state_transition import (
    ModelFSMStateTransition,
)
from omnibase_core.models.contracts.subcontracts.model_fsm_subcontract import (
    ModelFSMSubcontract,
)
from omnibase_core.models.delegation.model_agent_task_lifecycle_event import (
    ModelAgentTaskLifecycleEvent,
)
from omnibase_core.models.delegation.model_invocation_command import (
    ModelInvocationCommand,
)
from omnibase_core.models.delegation.wire import (
    EnumCredentialSource,
    EnumDelegationContentVerdict,
    EnumDelegationOperationalOutcome,
    EnumDelegationOutputRefusalReason,
    EnumDelegationOutputShape,
    EnumDelegationRoutingDisposition,
    EnumDelegationTerminalFailureCause,
    EnumDelegationTerminalOutcome,
    EnumDelegationUnroutedReason,
    EnumQualityScoreComparison,
    ModelDelegationContractEvidence,
    ModelDelegationDeliverableEvidence,
    ModelDelegationNamedTestRun,
    ModelDelegationNamedTests,
    ModelDelegationOutputRefusal,
    ModelDelegationProvenance,
    ModelPremiumCounterfactual,
    ModelQualityRuleEvaluation,
)
from omnibase_core.models.dispatch.model_handler_output import ModelHandlerOutput

# OMN-17397: the typed terminal omnibase_infra's auto-wired consume boundary
# publishes when it fails a record for good (OMN-16812,
# handler_wiring._emit_boundary_failure_terminal). Imported rather than
# re-declared locally: it is the WIRE contract between the boundary that emits
# it and this FSM, and a repo-local copy of the shape is precisely the drift
# that would let a field rename re-open the stall silently. omnimarket already
# depends on omnibase-infra (>=0.38.15), which is a downward dependency under
# the compat -> core -> spi -> infra layering.
from omnibase_infra.runtime.boundary_failure_terminal import (
    ModelBoundaryFailureTerminal,
)
from pydantic import BaseModel, ValidationError

from omnimarket.cloud.completion_bound import read_declared_completion_bound
from omnimarket.config import get_settings
from omnimarket.delegation.acceptance_directives import (
    acceptance_rule_names,
    compose_user_prompt_with_output_directives,
    render_acceptance_directives,
    state_prompt_for_task_class,
)
from omnimarket.delegation.deciding_cause import ladder_is_gate_decided
from omnimarket.delegation.deliverable_extraction import (
    EnumDeliverableExtractionRefusal,
    ModelDeliverableContract,
    canonical_deliverable_contract_sha256,
    extract_deliverable,
    resolve_task_class_deliverable_contract,
)
from omnimarket.delegation.reasoning_preamble import (
    LEADING_REASONING_TRACE_CHECK_NAME,
    RESIDUAL_REASONING_TAG_CHECK_NAME,
    UNRESOLVED_PREAMBLE_CHECK_NAME,
    EnumReasoningBoundaryRule,
    has_leading_reasoning_trace,
    segment_reasoning_preamble,
)
from omnimarket.delegation.response_contract_instruction import (
    compose_system_prompt_with_response_contract_instruction,
    render_extraction_marker_instruction,
    render_response_contract_instruction,
)
from omnimarket.delegation.rubric.attempt_verdict import (
    apply_measured_rubric,
    record_attempt_rubric_verdict,
    rubric_check_error_verdict,
)
from omnimarket.enums.enum_chosen_model_failure import EnumChosenModelFailure
from omnimarket.enums.enum_delegation_acceptance import (
    EnumDelegationAcceptanceDecision,
    EnumDelegationAcceptanceReason,
)
from omnimarket.enums.enum_delegation_failure_class import EnumDelegationFailureClass
from omnimarket.enums.enum_provider_finish_reason import EnumProviderFinishReason
from omnimarket.enums.enum_requested_response_shape import EnumRequestedResponseShape
from omnimarket.enums.enum_usage_source import EnumUsageSource
from omnimarket.events.provider_quota import (
    EnumProviderQuotaSource,
    ModelProviderQuotaObserved,
)
from omnimarket.handlers.delegation_sampling_reader import (
    read_model_sampling_settings,
)
from omnimarket.handlers.delegation_thinking_control import (
    REASONING_ONLY_TRUNCATION_ERROR_MESSAGE,
    SELF_SERVED_TIER,
    apply_class_sampling,
    thinking_is_off,
    with_thinking_off,
)
from omnimarket.handlers.hosted_model_retry import next_customer_retry
from omnimarket.handlers.routing.backend_placement import (
    load_bound_bifrost_placements,
    placement_digest,
)
from omnimarket.handlers.routing.byok_provider_backends import (
    byok_backend_max_retries,
    byok_declared_price_per_1m,
    resolve_byok_backend_by_id,
)
from omnimarket.handlers.routing.customer_key_terminus import (
    CUSTOMER_PROVIDER_KEY_ABSENT_ONEX_CODE,
    CUSTOMER_PROVIDER_KEY_REJECTED_MESSAGE,
    EnumCustomerKeyRefusalReason,
)
from omnimarket.handlers.routing.delegation_backend_resolution import (
    read_backend_row_reasoning_effort,
    with_backend_reasoning_effort,
)
from omnimarket.handlers.routing.measured_correct_ceiling import (
    refuse_above_measured_correct_ceiling,
)
from omnimarket.handlers.routing.pin_refusal import PIN_REFUSED_CODE
from omnimarket.handlers.routing.repeated_floor import (
    backend_refs_serving_model,
    second_model_confirms_floor,
)
from omnimarket.handlers.routing.routing_tiers_path import resolve_routing_tiers_path
from omnimarket.handlers.routing.task_class_contract_path import (
    TASK_CLASS_CONTRACT_PACKAGED_DEFAULT_PATH,
    TASK_CLASS_CONTRACT_PATH_ENV_KEY,
)
from omnimarket.inference import provider_quota_state
from omnimarket.inference.delegation_config_provenance import resolve_path_config
from omnimarket.inference.protocol_config import (
    apply_inference_protocol,
    resolve_inference_protocol_default_temperature,
)
from omnimarket.inference.provider_finish_reason import (
    TRUNCATED_RESPONSE_FAILURE_MARKER,
    TRUNCATION_CHECK_NAME,
    parse_finish_reason,
)
from omnimarket.inference.provider_quota_observation import (
    build_quota_observation,
    observe_failed_call,
    parse_provider_error_message,
)
from omnimarket.inference.provider_quota_state import (
    ProtocolProviderQuotaReader,
    quota_block_for_backend,
    quota_domain_for_endpoint,
    read_provider_quota_snapshot,
)
from omnimarket.inference.provider_response_error import (
    NO_RETRY_MARKER,
    provider_failure_class_from_error_message,
)
from omnimarket.inference.task_class_authority import (
    resolve_task_class_execution_required,
)
from omnimarket.models.delegation.delegation_attempt_lineage import endpoint_host
from omnimarket.models.delegation.delegation_failed_check_names import (
    failed_check_names,
)
from omnimarket.models.delegation.llm_cost_routing.model_llm_delegation_escalation_triggered_event import (
    ModelLlmDelegationEscalationTriggeredEvent,
)
from omnimarket.models.delegation.model_escalation_transitions import (
    EnumEscalationCause,
    EnumTransitionKind,
)
from omnimarket.models.delegation.model_handback_request import (
    load_handback_request,
)
from omnimarket.models.delegation.model_secret_request_refusal import (
    load_secret_request_refusal,
)
from omnimarket.models.delegation.model_transition_decision import (
    ModelTransitionDecisionRequest,
)
from omnimarket.models.delegation.quality_bar_evidence import (
    format_quality_bar_labels,
)
from omnimarket.models.delegation.wire.model_delegate_skill_response import (
    names_unanswered_settings_store,
)
from omnimarket.models.delegation.wire.model_delegation_cancel_request import (
    ModelDelegationCancelRequest,
)
from omnimarket.models.delegation.wire.model_named_test_run_request import (
    EnumNamedTestRunStatus,
    ModelNamedTestFile,
    ModelNamedTestRunRequest,
    ModelNamedTestRunResult,
    ModelNamedTestSpec,
)
from omnimarket.models.model_own_machine import (
    ERROR_OFFLINE,
)
from omnimarket.models.model_tenant_machine_model import (
    OWN_MACHINE_AWAY_MARKER,
    OWN_MACHINE_AWAY_RULE,
    OWN_MACHINE_ROUTE,
)
from omnimarket.models.model_tenant_routing_overlay_backend import (
    TENANT_OVERLAY_TIER_NAME,
)
from omnimarket.models.model_usage_call_event import ModelUsageCallEvent
from omnimarket.models.routing.model_escalation_decision_request import (
    ModelEscalationDecisionRequest,
)
from omnimarket.models.routing.model_escalation_decision_result import (
    ModelEscalationDecisionResult,
)
from omnimarket.nodes.contract_topics import contract_publish_topics
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_named_test_run import (
    HandlerNamedTestRun,
)
from omnimarket.nodes.node_delegation_escalation_decision_compute.handlers.handler_escalation_decision import (
    HandlerEscalationDecision,
)
from omnimarket.nodes.node_delegation_orchestrator.container.container_customer_model_list import (
    CUSTOMER_MODEL_LIST,
)
from omnimarket.nodes.node_delegation_orchestrator.container.container_terminal_evidence import (
    TERMINAL_EVIDENCE,
)
from omnimarket.nodes.node_delegation_orchestrator.enums import (
    EnumDelegationState,
)
from omnimarket.nodes.node_delegation_orchestrator.lifecycle_reactor import (
    next_state_from_lifecycle,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_answered_draft import (
    ModelAnsweredDraft,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_cloud_usage_call import (
    ModelCloudUsageCall,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_escalation_attempt import (
    ModelDelegationEscalationAttempt,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_result import (
    ModelDelegationCompleted,
    ModelDelegationFailed,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_terminal_v2 import (
    ModelDelegationProviderFailureCause,
    ModelDelegationQualityGateRejection,
    ModelDelegationTerminalCompletedV2,
    ModelDelegationTerminalFailedRoutedV2,
    ModelDelegationTerminalFailedUnroutedV2,
    ModelQualityBarEvaluation,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_expired_delegation_request import (
    ModelExpiredDelegationRequest,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_expired_inference_response import (
    ModelExpiredInferenceResponse,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_expired_quality_gate_result import (
    ModelExpiredQualityGateResult,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_inference_intent import (
    ModelInferenceIntent,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_inference_response_data import (
    ModelInferenceResponseData,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_quality_gate_intent import (
    ModelQualityGateIntent,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_routing_intent import (
    ModelRoutingIntent,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_stale_inference_response_rejection import (
    ModelStaleInferenceResponseRejection,
)
from omnimarket.nodes.node_delegation_orchestrator.quality_bar_authority import (
    RequiredBarAuthority,
    RequiredBarAuthorityError,
    checks_in_force_under_response_contract,
    is_quality_accepted,
    resolve_required_bar_authority,
    with_executed_check_verdict,
    zero_refused_score_at_bar,
)
from omnimarket.nodes.node_delegation_orchestrator.run_steps import (
    run_steps_for_terminal,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.models.model_quality_gate_input import (
    ModelQualityGateInput,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.models.model_quality_gate_result import (
    ModelQualityGateResult,
)
from omnimarket.nodes.node_delegation_routing_reducer.handlers.handler_delegation_routing import (
    NO_HIGHER_TIER_REASON_TOKEN,
    describe_no_higher_tier_available,
    first_eligible_tier,
    is_free_tier,
    lead_backend_refs,
    next_eligible_tier,
    quota_blocked_backend_refs,
    resolve_task_class_max_escalations,
    resolve_task_class_response_contract,
    resolve_task_class_transitions,
    sibling_backend_available_in_tier,
    tier_max_retries,
    tiers_declaring_backend,
)
from omnimarket.nodes.node_delegation_routing_reducer.models.model_routing_decision import (
    ModelRoutingDecision,
)
from omnimarket.nodes.node_llm_delegation_call_effect.customer_reserved_slots import (
    is_self_hosted_endpoint,
)
from omnimarket.pricing import (
    ModelActualCostMeasurement,
    build_premium_counterfactual,
    get_manifest_version_int,
    recompute_actual_cost_and_savings,
)
from omnimarket.routing.tenant_overlay_resolver import HOUSE_OVERLAY_COST_TIER
from omnimarket.tenant_credential_ref import is_tenant_credential_ref

# A request id or byte count containing 429 was misread as a rate limit.
_HTTP_429_TOKEN_PATTERN = re.compile(r"(?<![\w.-])429(?![\w-]|\.\d)")

# OMN-13215: the shelled ``cli_agents`` tier was removed. Every tier — including
# the ceiling (claude) — now executes through the canonical HTTP inference path, so
# no tier is excluded from inference-error escalation.
_INFERENCE_ERROR_EXCLUDED_TIERS: frozenset[str] = frozenset()
# No-answer markers identify a provider failure in the final receipt. They do
# not veto escalation: a later responder may still produce an answer.
_EMPTY_INFERENCE_RESPONSE_MARKERS: frozenset[str] = frozenset(
    {"empty message content", "empty choices array", "empty content array"}
)

# OMN-18278 (bus half). The truncation marker is now BOUND to the constant the
# inference effect builds its refusal message from, rather than a second copy of
# the same literal typed here. The two ends must agree exactly: the effect
# raises, the wire DTO that carries a failed inference back has no typed field
# for a stop reason, so this substring is the whole channel. A hand-typed copy
# is a classifier that reports CONTEXT_TOO_LARGE until somebody rewords the
# message, and UNKNOWN — which also stops the escalation — from then on, with
# nothing failing in between. The name is imported above and used verbatim by
# ``_inference_error_failure_class``.

# OMN-19016: the terminal_failure_reason for a run the ladder stopped because
# the deciding veto is a deterministic function of the response's SHAPE. It is a
# distinct token from ``non_retryable_quality_result`` on purpose: that one says
# the result could not be retried, this one says retrying was measured to be
# pointless, which is what a reader triaging four identical rungs needs to be
# told. The rule that vetoed is carried beside it in the terminal's failure
# reasons, which the gate composes.
_NO_RUNG_CAN_SATISFY_REASON = "quality_veto_no_rung_can_satisfy"

# Temperature by task type (Task 10, OMN-7040)
_TASK_TEMPERATURE: dict[str, float] = {
    "test": 0.3,
    "document": 0.5,
    "research": 0.7,
}

_logger = logging.getLogger(__name__)


def _resolve_call_temperature(
    *, request_temperature: float | None, model: str, task_type: str
) -> float:
    """The outbound sampling temperature: caller, else profile, else task class.

    OMN-19432. `temperature` is a reserved wire key with one producer, so an
    inference profile cannot write it through its request options. A profile
    may instead prescribe a `default_temperature`, which applies only when the
    caller sent none (the glm-5.3 profile prescribes the vendor-documented 1.0).
    """
    if request_temperature is not None:
        return request_temperature
    profile_temperature = resolve_inference_protocol_default_temperature(
        model=model, task_type=task_type
    )
    if profile_temperature is not None:
        return profile_temperature
    return _TASK_TEMPERATURE.get(task_type, 0.3)


# OMN-13140: resolve the escalation topic from THIS node's contract rather than
# hardcoding it — the publish topic is contract-declared (event_bus.publish_topics
# + published_events), so the runtime DispatchResultApplier routes the typed
# escalation event returned from the escalation branches to it.
_CONTRACT_PATH = Path(__file__).parent.parent / "contract.yaml"
_DELEGATION_ESCALATION_TRIGGERED_SUFFIX = "delegation-escalation-triggered.v1"  # onex-topic-allow: suffix used for contract lookup


def _resolve_escalation_topic() -> str:
    """Return the single escalation publish topic declared by the contract."""
    matches = tuple(
        topic
        for topic in contract_publish_topics(_CONTRACT_PATH)
        if topic.endswith(_DELEGATION_ESCALATION_TRIGGERED_SUFFIX)
    )
    if len(matches) != 1:
        raise RuntimeError(
            f"Contract {_CONTRACT_PATH} must declare exactly one "
            f"event_bus.publish_topics topic ending with "
            f"{_DELEGATION_ESCALATION_TRIGGERED_SUFFIX!r}; found {matches!r}."
        )
    return matches[0]


TOPIC_DELEGATION_ESCALATION_TRIGGERED = _resolve_escalation_topic()


# OMN-13474 (W2 of the OMN-13471 delegation decomposition): the FSM transition
# table is no longer a hardcoded Python literal. It is loaded from this node's
# ``contract.yaml`` ``state_machine.transitions`` block (the typed form since
# OMN-19547; the untyped ``fsm:`` block before it) — reconciled in W1 (OMN-13473) to be
# the single source of truth — and built into the typed, executor-bound
# ``ModelFSMSubcontract`` (OMN-12835 typed contract-side workflow surface).
#
# OMN-13477 (W5): state advancement is driven directly off that typed FSM via
# ``_advance`` (the sole advance surface), resolving the declared
# ``(from, to)`` transition object from ``_DECLARED_TRANSITIONS`` — the same
# typed transitions the canonical core executor consumes. The imperative
# ``_transition`` guard and its parallel ``_VALID_TRANSITIONS`` set are gone; the
# contract FSM is the runtime advance authority and the per-call-site
# ``_transition(...)`` invocation count is zero.
#
# Note: the ``ROUTED -> ROUTED`` self-loop (OMN-10794) supports the
# schema-compliance loop's repair re-prompts; it is a declared contract edge.


def _load_fsm_subcontract() -> ModelFSMSubcontract:
    """Load the typed, executor-bound FSM from this node's contract.yaml.

    OMN-19547 (golden-chain validation layer, plan r4 Phase -1): the contract
    declares its machine as a typed ``state_machine:`` block in the exact shape
    ``ModelFSMSubcontract`` defines (versions, state types, transition names,
    symbolic triggers, ``error_states``), so it is loaded with
    ``ModelFSMSubcontract.model_validate`` and nothing is synthesised here. The
    earlier untyped ``fsm:`` dialect (keys ``from``/``to``, prose triggers) had
    to be hand-built into the model by this function (OMN-13474); the edge set
    is unchanged. Construction still validates initial/terminal membership,
    transition-state membership, structural uniqueness and no-outgoing-from-
    terminal at import time, and fails fast on any drift.
    """
    contract_path = Path(__file__).parent.parent / "contract.yaml"
    with contract_path.open(encoding="utf-8") as handle:
        contract_data = yaml.safe_load(handle)

    fsm = ModelFSMSubcontract.model_validate(contract_data["state_machine"])

    # Validate every declared state is a known EnumDelegationState — fail fast
    # rather than silently dropping an unmapped edge (Operating Rule #8).
    enum_names = {state.value for state in EnumDelegationState}
    unknown_states = {state.state_name for state in fsm.states} - enum_names
    if unknown_states:
        msg = (
            f"contract.yaml state_machine.states declares states with no "
            f"EnumDelegationState member: {sorted(unknown_states)}"
        )
        raise ValueError(msg)
    return fsm


def _build_declared_transitions(
    fsm: ModelFSMSubcontract,
) -> dict[tuple[EnumDelegationState, EnumDelegationState], ModelFSMStateTransition]:
    """Project the typed FSM's declared edges into a ``(from, to)`` lookup.

    OMN-13477 (W5): the runtime no longer hand-drives the FSM through an
    imperative ``_transition`` guard backed by a separate ``from -> {to,...}``
    set. State advancement is driven directly off the typed, executor-bound
    ``ModelFSMSubcontract`` (the W2/OMN-13474 contract binding) — the *same*
    typed transition objects the canonical core executor
    (``omnibase_core.utils.util_fsm_executor.execute_transition``) consumes.

    ``(from_state, to_state)`` is the lookup key: every declared delegation edge
    is unique by that pair (verified against the contract), so a target-keyed
    ``_advance(workflow, target)`` resolves to exactly one declared transition
    — preserving the prior call-site ergonomics (which named the target state)
    while making the contract FSM, not a parallel guard dict, the advance
    authority. Building over the typed transitions also keeps the declared
    ``trigger`` available, so the resolved edge is the contract's own
    executor-bound transition object.
    """
    return {
        (
            EnumDelegationState(transition.from_state),
            EnumDelegationState(transition.to_state),
        ): transition
        for transition in fsm.transitions
    }


# Typed, executor-bound FSM built once at import from the contract (the single
# source of truth, OMN-13474). ``_DECLARED_TRANSITIONS`` is a ``(from, to)``
# projection of its typed transition objects — the runtime advance authority
# (OMN-13477). There is no parallel hand-maintained guard table.
_FSM_SUBCONTRACT: ModelFSMSubcontract = _load_fsm_subcontract()
_DECLARED_TRANSITIONS: dict[
    tuple[EnumDelegationState, EnumDelegationState], ModelFSMStateTransition
] = _build_declared_transitions(_FSM_SUBCONTRACT)


# OMN-13477 (W5): declarative per-step dispatch table. One entry per
# ``handler_routing`` event_model the contract declares (routing_strategy
# ``payload_type_match``), mapping the payload model class to its thin per-step
# FSM handler. ``HandlerDelegationWorkflow.handle`` routes off this table instead
# of a hand-maintained isinstance ladder — each payload type resolves to exactly
# one per-step handler, with no catch-all branch (undeclared types fail closed).
# OMN-26043: the named-test step runs in a worker thread; a runner that never
# returns would hold the inference-response step open and leave the workflow
# published forever. The step is bounded by its tests' own timeouts plus this
# grace; past it the run reads as no run (not_run).
_NAMED_TEST_GRACE_SECONDS: float = 30.0

_PER_STEP_DISPATCH: dict[type, str] = {
    ModelDelegationRequest: "handle_delegation_request",
    ModelInvocationCommand: "handle_invocation_command",
    ModelRoutingDecision: "handle_routing_decision",
    ModelInferenceResponseData: "handle_inference_response",
    ModelQualityGateResult: "handle_gate_result",
    ModelAgentTaskLifecycleEvent: "handle_agent_task_lifecycle",
    # OMN-17397 / OMN-17445: the FAILURE answer from ANY of the three legs this
    # orchestrator dispatches to. All three publish the same class on their own
    # topics, so one entry here resolves all three to one method -- which is the
    # point: a second copy of the idempotency refusals would be free to disagree
    # with the first about what "already answered" means, and a double terminal
    # for one correlation is made of exactly that disagreement. Without an entry
    # here ``handle`` fails closed with ValueError, which at the consume boundary
    # is just a second raise -- the record would be DLQ'd again and the caller
    # would still never be told.
    ModelBoundaryFailureTerminal: "handle_boundary_failure_terminal",
    ModelDelegationCancelRequest: "handle_cancel_request",
}

# OMN-17445: the three command topics this orchestrator dispatches legs to,
# resolved from its OWN contract rather than written twice. A literal here would
# be free to drift from the topic the contract publishes to, and the drift would
# be silent: an unrecognized origin is refused, so a renamed topic would turn
# every terminal on that leg back into the stall this closes.
_ROUTING_REQUEST_SUFFIX = "delegation-routing-request.v1"  # onex-topic-allow: suffix used only for contract lookup
_INFERENCE_REQUEST_SUFFIX = "delegation-inference-request.v1"  # onex-topic-allow: suffix used only for contract lookup
_QUALITY_GATE_REQUEST_SUFFIX = "delegation-quality-gate-request.v1"  # onex-topic-allow: suffix used only for contract lookup


def _resolve_leg_command_topic(suffix: str) -> str:
    """Return the single contract-declared publish topic ending with ``suffix``."""
    matches = tuple(
        topic
        for topic in contract_publish_topics(_CONTRACT_PATH)
        if topic.endswith(suffix)
    )
    if len(matches) != 1:
        raise RuntimeError(
            f"Contract {_CONTRACT_PATH} must declare exactly one "
            f"event_bus.publish_topics topic ending with {suffix!r}; "
            f"found {matches!r}."
        )
    return matches[0]


@dataclass(frozen=True)
class _BoundaryFailureLeg:
    """What a consume-boundary failure on ONE delegation leg is a verdict about.

    OMN-17445. The three legs answer with the same
    :class:`ModelBoundaryFailureTerminal` payload on three different topics, and
    ``origin_topic`` -- stamped by the boundary from the topic it was consuming,
    never supplied by a caller -- is the only un-forgeable way to tell them
    apart. Each leg fails while the workflow is waiting in a DIFFERENT state, so
    "is this terminal a verdict about this workflow" has a different answer per
    leg and that answer is declared here rather than inferred at the call site.

    ``awaiting_states`` and ``routing_decision_present`` together express the
    wait exactly: a routing failure is a verdict only while no decision is in
    hand, an inference failure only once one is, and a gate failure only after a
    response has been folded. Every ``awaiting_state`` has a declared
    ``-> FAILED`` edge in the contract FSM; ``_advance`` rejects anything else,
    so a leg added here without its edge fails loudly rather than silently.
    """

    origin_topic: str
    awaiting_states: frozenset[EnumDelegationState]
    routing_decision_present: bool
    reports_recorded_inference: bool
    waiting_for: str


# OMN-17445. ``reports_recorded_inference`` decides what the terminal says about
# tokens, and it is not cosmetic: the delegation and savings projections are
# built from these numbers. A routing- or inference-leg failure means the
# CURRENT attempt returned nothing; ``workflow.inference_*`` may still hold an
# earlier attempt's counts, already banked into ``cumulative_attempt_*``.
# Such a failure retains the last served attempt and subtracts its usage from
# the banked totals before terminal pricing. A gate-leg failure instead reports
# the current response plus all banked usage.
_BOUNDARY_FAILURE_LEGS: Mapping[str, _BoundaryFailureLeg] = {
    leg.origin_topic: leg
    for leg in (
        _BoundaryFailureLeg(
            origin_topic=_resolve_leg_command_topic(_ROUTING_REQUEST_SUFFIX),
            # ``RECEIVED`` is the initial dispatch (the OMN-17397 staging
            # incident's shape); ``ROUTED`` with ``routing_decision`` reset to
            # None is every escalation / retry-local re-entry waiting on a fresh
            # decision.
            awaiting_states=frozenset(
                {EnumDelegationState.RECEIVED, EnumDelegationState.ROUTED}
            ),
            routing_decision_present=False,
            reports_recorded_inference=False,
            waiting_for="a routing decision",
        ),
        _BoundaryFailureLeg(
            origin_topic=_resolve_leg_command_topic(_INFERENCE_REQUEST_SUFFIX),
            awaiting_states=frozenset({EnumDelegationState.ROUTED}),
            routing_decision_present=True,
            reports_recorded_inference=False,
            waiting_for="an inference response",
        ),
        _BoundaryFailureLeg(
            origin_topic=_resolve_leg_command_topic(_QUALITY_GATE_REQUEST_SUFFIX),
            awaiting_states=frozenset({EnumDelegationState.INFERENCE_COMPLETED}),
            routing_decision_present=True,
            reports_recorded_inference=True,
            waiting_for="a quality-gate verdict",
        ),
    )
}

# OMN-17397: read from the contract FSM, never hand-listed — the same single
# source of truth ``_DECLARED_TRANSITIONS`` projects. A parallel literal set
# here would be free to disagree with the contract about what "already
# answered" means, which is the disagreement a double terminal is made of.
_TERMINAL_STATES: frozenset[EnumDelegationState] = frozenset(
    EnumDelegationState(state) for state in _FSM_SUBCONTRACT.terminal_states
)


# OMN-14771 (S8 PR1): the typed def-B input union — exactly the six
# handler_routing event_models the contract declares (routing_strategy
# "payload_type_match"). handle() dispatches off type(request) through
# _PER_STEP_DISPATCH; the event-envelope boundary lives in the shared
# runtime adapter, never in this core handler (definition B, C-core: the
# envelope type is deliberately absent from this module).
type DelegationWorkflowInput = (
    ModelDelegationRequest
    | ModelInvocationCommand
    | ModelRoutingDecision
    | ModelInferenceResponseData
    | ModelQualityGateResult
    | ModelAgentTaskLifecycleEvent
    | ModelBoundaryFailureTerminal
    | ModelDelegationCancelRequest
)


def _segmented_inference_response(
    response: ModelInferenceResponseData,
) -> ModelInferenceResponseData:
    """Cut a leaked reasoning scratchpad off the front of a bus response.

    OMN-18278, the message-bus half of criterion 1. OMN-18379 declared the
    boundary in ``task_class_contracts.v1.yaml`` and put ONE pure segmenter
    behind it, then applied it at two seams: the VERIFICATION seam, inside the
    quality gate's ``delta``, and the RESPONSE seam, where the caller's text is
    decided. The bus path had only the first. ``delta`` segmented a copy and
    judged the answer, while ``workflow.inference_content`` — the field
    ``_terminal_quality_inputs`` builds the terminal's ``content`` from, and so
    the only text that ever reaches a caller — kept the whole raw response. The
    gate graded one thing and the customer received another.

    That is why this is applied at INGEST rather than beside the terminal. Every
    downstream reader of a bus response takes it from here: the gate intent, the
    compliance loop's candidate output, the recorded workflow content, and
    through that the terminal and the projection. Segmenting at one of those and
    not the others is how the two seams came apart in the first place.

    Reusing the shared function is the point, not an economy. A second regex in
    this module would be a second definition of where an answer begins, free to
    disagree with the contract — and ``test_the_orchestrator_uses_the_shared_
    segmenter_by_identity`` fails if one appears. The function is idempotent by
    declaration, so this seam cannot compound with the gate's, and it cuts
    nothing when no declared boundary resolves: ``no_boundary_found`` means the
    whole response IS the answer, which is a verdict rather than a fallback.
    """
    if not response.content:
        return response
    segmentation = segment_reasoning_preamble(response.content)
    if segmentation.boundary_rule is EnumReasoningBoundaryRule.NO_BOUNDARY_FOUND:
        return response
    _logger.info(
        "OMN-18278: stripped %d-char reasoning preamble from a bus inference "
        "response (rule=%s offset=%d) correlation_id=%s",
        len(segmentation.preamble),
        segmentation.boundary_rule.value,
        segmentation.boundary_offset,
        response.correlation_id,
    )
    return response.model_copy(update={"content": segmentation.answer})


def _bind_attempt_intent_ref(
    workflow: DelegationWorkflowState, api_key_ref: str | None
) -> None:
    """Bind the new attempt's key reference to its id (OMN-19996).

    Called right after ``current_inference_attempt_id`` is minted, at every
    place it is minted, so the binding always names the attempt in flight. It
    never drops a proof already recorded: a compliance repair mints a new
    attempt inside the same rung before that rung's row is written, and the
    key the earlier call proved must still reach the row.
    """
    attempt_id = workflow.current_inference_attempt_id
    workflow.current_attempt_intent_ref = (
        (attempt_id, api_key_ref) if attempt_id is not None and api_key_ref else None
    )


def _attempt_customer_key_ref(
    binding: tuple[UUID, str] | None,
    current_attempt_id: UUID | None,
    response: ModelInferenceResponseData,
) -> str | None:
    """The key reference a response proves its own attempt used, or None (OMN-19996).

    Its own identity check, independent of ``_stale_response_rejection``, which
    deliberately admits a legacy response with no attempt id, and any id while
    the workflow has none. Neither can name a key: the response must carry an
    attempt id, the workflow must have a current one, and both must equal the
    id the key was bound under. The effect must also have reported the
    credential as the customer's own key, and the reference must have the
    minted tenant-key shape, so a house credential is never named.
    """
    response_id = getattr(response, "inference_attempt_id", None)
    if response_id is None or binding is None or current_attempt_id is None:
        return None
    bound_id, ref = binding
    if not bound_id == current_attempt_id == response_id:
        return None
    if (
        getattr(response, "credential_source", None)
        is not EnumCredentialSource.CUSTOMER_KEY
    ):
        return None
    return ref if is_tenant_credential_ref(ref) else None


def _attempt_finish_reason(
    result: ModelQualityGateResult, workflow: DelegationWorkflowState
) -> EnumProviderFinishReason:
    """The finish reason an attempt records: the gate's, else the model-call step's.

    OMN-27474 AC39. On the bus path the gate is told no finish reason (its verdict says
    ABSENT), while the model-call step read the provider's. A reason the gate was told
    always wins; ABSENT from both stays ABSENT, never a guessed "stop".
    """
    if result.finish_reason is not EnumProviderFinishReason.ABSENT:
        return result.finish_reason
    return workflow.inference_finish_reason


def _record_inference_response(
    workflow: DelegationWorkflowState,
    response: ModelInferenceResponseData,
) -> None:
    """Persist a single inference attempt's data onto the workflow.

    OMN-13365: ``ModelInferenceResponseData`` carries the three token counts the
    provider reported with no sum constraint between them. The single canonical
    terminal event the orchestrator emits (``ModelDelegationResult`` on the
    completed / failed / all-tiers-exhausted paths) is built from these fields,
    and the canonical ``ModelDelegationResult`` wire DTO enforces
    ``total_tokens == prompt_tokens + completion_tokens``. Reasoning-model
    providers (e.g. ``gemini-2.5-flash``) report a ``total_tokens`` that bundles
    thinking/reasoning tokens NOT split into prompt+completion, so a verbatim
    copy makes ``total != prompt + completion`` and the terminal model
    construction raises ``ValidationError``, crashing the dispatcher with no
    terminal event emitted (silent loss of the outcome).

    Reconcile at this boundary: keep ``prompt_tokens`` and ``completion_tokens``
    exactly as reported (they drive cost estimation independently) and derive
    ``total_tokens`` from their sum so the wire invariant always holds. The
    provider's bundled reasoning-token total is not separately modeled anywhere
    downstream, and every projection consumer already assumes this invariant.
    """
    workflow.inference_intent_in_flight = False
    workflow.inference_content = response.content
    workflow.inference_model_used = response.model_used
    workflow.inference_latency_ms = response.latency_ms
    workflow.inference_prompt_tokens = response.prompt_tokens
    workflow.inference_completion_tokens = response.completion_tokens
    workflow.inference_total_tokens = (
        response.prompt_tokens + response.completion_tokens
    )
    workflow.inference_llm_call_id = response.llm_call_id
    # OMN-18196: copied verbatim from the effect's own report. The orchestrator
    # never derives these -- it has no way to know which credential the boundary
    # resolved, and a value it reconstructed from the routing decision would be
    # a claim about a call it did not make.
    workflow.inference_route = getattr(response, "route", None)
    workflow.inference_provider = getattr(response, "provider", None)
    workflow.inference_credential_source = getattr(response, "credential_source", None)
    workflow.inference_provider_reported_cost_usd = getattr(
        response, "provider_reported_cost_usd", None
    )
    # OMN-27474 AC39: absent on an omnibase_core that does not carry it (ABSENT, unchanged).
    workflow.inference_finish_reason = parse_finish_reason(
        getattr(response, "finish_reason", None)
    )
    workflow.response_contract_evidence = response.response_contract_evidence


def _stale_response_rejection(
    workflow: DelegationWorkflowState,
    response: ModelInferenceResponseData,
    decision: ModelRoutingDecision,
) -> ModelStaleInferenceResponseRejection | None:
    """Return durable evidence when a response cannot bind to the live route.

    A response carrying an attempt ID retains the existing exact identity rule:
    it is accepted when it matches the attempt in flight (or a legacy workflow
    has no current attempt ID). A legacy response without an attempt ID has no
    such identity, so AC3 accepts it only when its nonempty ``model_used``
    exactly equals the frozen ``routing_decision.selected_model`` for the live
    route. ``selected_model`` is the configured route identity, not a
    provider-reported identity.

    Every rejection is appended by the caller as typed, durable audit evidence
    before any workflow-state, cost, gate-input, or terminal mutation. For an
    ID-less rejection, ``rejected_attempt_id`` is ``None`` honestly rather than
    fabricating an identity that was absent on the wire. A workflow persisted
    before this change can likewise be in flight with no attempt identity of its
    own, so ``current_attempt_id`` is honestly ``None`` there too.

    ``decision`` is the live route, passed in rather than re-read: the caller
    has already refused to process a response for a workflow with no routing
    decision, and this signature keeps that precondition explicit.
    """
    expected = workflow.current_inference_attempt_id
    observed = getattr(response, "inference_attempt_id", None)

    if observed is None:
        if response.model_used and response.model_used == decision.selected_model:
            return None
    elif expected is None or observed == expected:
        return None

    return ModelStaleInferenceResponseRejection(
        correlation_id=response.correlation_id,
        rejected_attempt_id=observed,
        current_attempt_id=expected,
        response_model_used=response.model_used,
        response_was_error=bool(response.error_message),
        current_tier_name=workflow.current_tier_name,
        current_endpoint_url=decision.endpoint_url,
        current_selected_model=decision.selected_model,
        rejected_at=datetime.now(UTC),
    )


def inference_error_cause(
    failure_class: EnumDelegationFailureClass | None, *, error_retryable: bool
) -> EnumEscalationCause:
    """Classify a failed provider call on the bus path (OMN-21213).

    The bus has no same-rung retry at this point, so a transient error spends a
    retry budget of zero and the declared lists decide its move.
    """
    if not error_retryable:
        return EnumEscalationCause.NON_RETRYABLE_FAILURE
    if failure_class is EnumDelegationFailureClass.TIMEOUT:
        return EnumEscalationCause.RUNG_TIMEOUT
    if failure_class is EnumDelegationFailureClass.RATE_LIMITED:
        return EnumEscalationCause.RATE_LIMITED
    return EnumEscalationCause.TRANSIENT_PROVIDER_ERROR


def quality_result_cause(
    *,
    no_rung_can_satisfy: bool,
    fail_category: str | None,
    policy_refusal: bool = False,
) -> EnumEscalationCause:
    """Classify a refused answer on the bus path (OMN-21213).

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


_PROVIDER_KEY_REJECTED_REASON = EnumCustomerKeyRefusalReason.PROVIDER_KEY_REJECTED.value


def _is_customer_key_refused(
    workflow: DelegationWorkflowState,
    failure_class: EnumDelegationFailureClass | None,
) -> bool:
    """A customer's own key answered 401 or 403 at the provider (OMN-25506).

    Only a rejected credential on a customer-credentialed route: the BYOK
    catalogue's own backends and any tenant-overlay row that is not the house
    tenant's. A house route's 401 keeps climbing the ladder (OMN-25827).
    """
    decision = workflow.routing_decision
    if failure_class is not EnumDelegationFailureClass.PROVIDER_AUTH_FAILED:
        return False
    if decision is None or _is_house_overlay_route(workflow):
        return False
    return (
        resolve_byok_backend_by_id(decision.selected_backend_ref) is not None
        or expected_credential_source_for(decision) is EnumCredentialSource.CUSTOMER_KEY
    )


def _should_escalate_inference_error(error_message: str) -> bool:
    """A reported inference failure can move to another eligible responder.

    Empty content and empty choices are no-answer failures, just like a
    timeout. The decision node still enforces pins, the class's attempt budget
    and ladder exhaustion; customer routes retain their own retry budget.
    """
    return bool(error_message.strip())


def _finish_reason_of_failed_call(
    error_message: str,
) -> EnumProviderFinishReason | None:
    """The stop reason a FAILED inference call's rung records (OMN-19436).

    The bus effect refuses a ``finish_reason=length`` response by raising, and
    the error text is the only channel back (see
    ``TRUNCATED_RESPONSE_FAILURE_MARKER``), so that marker is read as the stop
    reason it names. Any other failure produced no response and therefore no
    stop reason: ``None``, which is a different fact from a response whose
    stop reason did not reach the record.
    """
    if TRUNCATED_RESPONSE_FAILURE_MARKER in error_message.lower():
        return EnumProviderFinishReason.LENGTH
    return None


# The code ``CredentialUnresolvedError`` (node_llm_delegation_call_effect) leads
# its message with; spelled here because a node does not import another node's
# handler.
_CREDENTIAL_UNRESOLVED_ERROR_CODE = "ONEX_MARKET_EFFECT_CREDENTIAL_UNRESOLVED"


def _inference_error_failure_class(
    error_message: str, *, typed: CoreDelegationFailureClass | None = None
) -> EnumDelegationFailureClass:
    """Classify a retryable inference error into a failure class for the escalation
    event (OMN-13140). The classification is derived from the error text the
    inference effect raised — never a blanket UNKNOWN — so the emitted
    ModelLlmDelegationEscalationTriggeredEvent carries an honest failure_class.

    OMN-20612: ``typed`` is the class the effect put on the inference response;
    when present it is the answer. The message is not searched for a billing class.
    OMN-28736: nor for a refused key. A number or a word in the provider's text can
    stand there by chance, and a proxy can write one before the provider is reached;
    only the status that the call step says the provider answered names one.
    """
    if typed is not None:
        return EnumDelegationFailureClass(typed.value)
    provider_class = provider_failure_class_from_error_message(error_message)
    if provider_class is not None:
        return provider_class
    normalized = error_message.lower()
    # OMN-18925: matched at the start only, before any marker that a URL or a
    # server body could also contain.
    if normalized.startswith(
        f"{EnumDelegationFailureClass.UNEXPECTED_TOOL_FORMAT.value}:"
    ):
        return EnumDelegationFailureClass.UNEXPECTED_TOOL_FORMAT
    # OMN-25827: the inference effect refused the call locally because no
    # credential resolved for the route (``CredentialUnresolvedError``). No
    # provider answered, so this is never a rejected credential; its sentence
    # names the "Authorization header" and so is matched before every marker
    # below.
    if _CREDENTIAL_UNRESOLVED_ERROR_CODE.lower() in normalized:
        return EnumDelegationFailureClass.PROVIDER_CREDENTIAL_MISSING
    # OMN-20157: a typed provider refusal about the account or the model leads
    # its message with the class value (``describe_provider_refusal``), and is
    # matched before every generic marker below, since a refusal or not-found
    # sentence can contain "unavailable" or a status number.
    if EnumDelegationFailureClass.PROVIDER_ACCOUNT_REFUSED.value in normalized:
        return EnumDelegationFailureClass.PROVIDER_ACCOUNT_REFUSED
    if EnumDelegationFailureClass.PROVIDER_MODEL_NOT_FOUND.value in normalized:
        return EnumDelegationFailureClass.PROVIDER_MODEL_NOT_FOUND
    # OMN-20154: a status the provider actually answered outranks any word in
    # its body. The runtime bounds the body it carries and marks the cut with
    # "[truncated]", so a Gemini 429 read as CONTEXT_TOO_LARGE through the
    # "truncat" match below (lab dev lane, 2026-09-30, correlation
    # af9f024f-8aa9-4531-85f7-624d77b6d77e).
    if "provider http 429" in normalized:
        return EnumDelegationFailureClass.RATE_LIMITED
    # OMN-19450: the same rule for a rejected credential. The message carries the
    # call's URL, whose correlation query value can contain "429" by chance and
    # read as a rate limit through the generic marker below, so the status the
    # provider answered is matched first.
    if "provider http 401" in normalized or "provider http 403" in normalized:
        return EnumDelegationFailureClass.PROVIDER_AUTH_FAILED
    # OMN-20712: the same rule for an unavailable provider. The call's URL can
    # carry "401" in its port (127.0.0.1:44011) and read a 503 as a rejected
    # credential through the generic marker below.
    if "provider http 503" in normalized:
        return EnumDelegationFailureClass.MODEL_UNAVAILABLE
    # OMN-28107: the tenant's own machine is no longer attached.
    if ERROR_OFFLINE in normalized:
        return EnumDelegationFailureClass.MODEL_UNAVAILABLE
    # OMN-16419: matched first — the fail-closed model-attribution guard's
    # error text embeds this literal marker (HandlerLlmDelegationCall,
    # node_llm_delegation_call_effect) — before the generic markers below,
    # since a served-ids mismatch message could otherwise false-match
    # "unavailable"/"connection" style substrings.
    if "model_attribution_mismatch" in normalized:
        return EnumDelegationFailureClass.MODEL_ATTRIBUTION_MISMATCH
    # Match the call effect's class for an unusable provider response shape.
    if any(marker in normalized for marker in _EMPTY_INFERENCE_RESPONSE_MARKERS):
        return EnumDelegationFailureClass.INVALID_JSON
    if TRUNCATED_RESPONSE_FAILURE_MARKER in normalized or "truncat" in normalized:
        return EnumDelegationFailureClass.CONTEXT_TOO_LARGE
    if "timed out" in normalized or "timeout" in normalized:
        return EnumDelegationFailureClass.TIMEOUT
    if "rate limit" in normalized or _HTTP_429_TOKEN_PATTERN.search(normalized):
        return EnumDelegationFailureClass.RATE_LIMITED
    if "unavailable" in normalized or "connection" in normalized or "503" in normalized:
        return EnumDelegationFailureClass.MODEL_UNAVAILABLE
    return EnumDelegationFailureClass.UNKNOWN


def _operational_outcome_for_inference_failure(
    failure_class: EnumDelegationFailureClass,
    terminal_failure_cause: EnumDelegationTerminalFailureCause | None = None,
) -> EnumDelegationOperationalOutcome:
    """The runtime disposition of a provider call that returned no response.

    OMN-18928 (K1). Mapped from the failure class this module already derived,
    never by re-reading the error text. Only an observed class names a specific
    outcome; everything else is the generic ``inference_failed``, which claims
    nothing about the provider it cannot support.
    """
    if failure_class is EnumDelegationFailureClass.RATE_LIMITED:
        # OMN-19004: when the quality gate decided the run, a final 429 is not
        # the run's cause, and core refuses a quota outcome without the quota
        # cause. The last call still failed, so the outcome is the generic one.
        if (
            terminal_failure_cause is not None
            and terminal_failure_cause
            is not EnumDelegationTerminalFailureCause.PROVIDER_QUOTA_EXHAUSTED
        ):
            return EnumDelegationOperationalOutcome.INFERENCE_FAILED
        return EnumDelegationOperationalOutcome.PROVIDER_QUOTA
    if failure_class is EnumDelegationFailureClass.MODEL_UNAVAILABLE:
        return EnumDelegationOperationalOutcome.PROVIDER_UNAVAILABLE
    if failure_class is EnumDelegationFailureClass.TIMEOUT:
        return EnumDelegationOperationalOutcome.TIMEOUT
    if failure_class is EnumDelegationFailureClass.RUNTIME_RESTART_DURING_DELEGATION:
        return EnumDelegationOperationalOutcome.CANCELLED
    return EnumDelegationOperationalOutcome.INFERENCE_FAILED


def _a2a_operational_outcome(
    lifecycle: EnumAgentTaskLifecycleType,
) -> EnumDelegationOperationalOutcome:
    """The runtime disposition a terminal remote-agent lifecycle event names.

    OMN-18928 (K1). The remote agent reports its own terminal kind, so the
    outcome is read from it rather than collapsed to a single failure.
    """
    if lifecycle is EnumAgentTaskLifecycleType.COMPLETED:
        return EnumDelegationOperationalOutcome.COMPLETED
    if lifecycle is EnumAgentTaskLifecycleType.TIMED_OUT:
        return EnumDelegationOperationalOutcome.TIMEOUT
    if lifecycle is EnumAgentTaskLifecycleType.CANCELED:
        return EnumDelegationOperationalOutcome.CANCELLED
    return EnumDelegationOperationalOutcome.INFERENCE_FAILED


# OMN-18928 (K1), OMN-18278. The class-independent gate floors that fail a response
# because it holds no finished deliverable: the provider cut it off, or it is
# a reasoning lead-in with no answer behind it, or residual reasoning tags.
# These are content verdicts on
# text the provider did return, so they are quality rejections, not refusals
# and not response-contract failures, whatever contract was in force.
_CONTENT_FLOOR_CHECKS: frozenset[str] = frozenset(
    {
        TRUNCATION_CHECK_NAME,
        UNRESOLVED_PREAMBLE_CHECK_NAME,
        RESIDUAL_REASONING_TAG_CHECK_NAME,
        LEADING_REASONING_TRACE_CHECK_NAME,
    }
)

# The verdict-category prefix the gate stamps on a refusal (OMN-13140).
_REFUSAL_VERDICT_PREFIX = "REFUSAL"


def _gate_outcome_pair(
    result: ModelQualityGateResult,
    *,
    completed: bool,
    response_contract_declared: bool,
) -> tuple[EnumDelegationOperationalOutcome, EnumDelegationContentVerdict]:
    """The operational outcome and content verdict of a graded response.

    OMN-18928 (K1). Derived here, from fields the released gate result already
    carries, rather than added to ``ModelQualityGateResult``: that model is a
    graded wire model under the OMN-18868 consumer-first gate, and the value is
    not independent information -- it is a function of the verdict's own
    evidence, exactly as ``no_rung_can_satisfy`` is (OMN-19056).

    The order is the gate's own branch order. A content floor names the
    failure first. With a response contract in force the schema is the sole
    acceptance authority (OMN-15193), so any other failure is a schema
    rejection. Otherwise a refusal is a response that declined the task and has
    no deliverable to judge, and everything else is a quality rejection.
    """
    if completed:
        return (
            EnumDelegationOperationalOutcome.COMPLETED,
            EnumDelegationContentVerdict.USABLE,
        )
    if any(
        evaluation.rule in _CONTENT_FLOOR_CHECKS and not evaluation.passed
        for evaluation in result.rule_evaluations
    ):
        return (
            EnumDelegationOperationalOutcome.QUALITY_REJECTED,
            EnumDelegationContentVerdict.UNUSABLE,
        )
    if response_contract_declared:
        return (
            EnumDelegationOperationalOutcome.SCHEMA_REJECTED,
            EnumDelegationContentVerdict.UNUSABLE,
        )
    if any(
        reason.startswith(_REFUSAL_VERDICT_PREFIX) for reason in result.failure_reasons
    ):
        return (
            EnumDelegationOperationalOutcome.REFUSED,
            EnumDelegationContentVerdict.NOT_APPLICABLE,
        )
    return (
        EnumDelegationOperationalOutcome.QUALITY_REJECTED,
        EnumDelegationContentVerdict.UNUSABLE,
    )


def _require_task_class_max_escalations(task_type: str) -> int:
    """Return the task contract's escalation ceiling or fail closed."""
    max_escalations = resolve_task_class_max_escalations(task_type)
    if max_escalations is None:
        msg = (
            "task class must declare escalation_policy.max_escalations: "
            f"task_type={task_type!r}"
        )
        raise ValueError(msg)
    return max_escalations


def _request_seconds_left(request: ModelDelegationRequest | None) -> float | None:
    """Seconds left of the request's own time limit; None when it declares none.

    Counted from ``emitted_at``, when the caller started waiting, so time spent
    queued or on earlier attempts is already spent (OMN-18925).
    """
    if request is None or request.requested_timeout_seconds is None:
        return None
    elapsed_ns = time.time_ns() - int(request.emitted_at.timestamp() * 1_000_000_000)
    return request.requested_timeout_seconds - elapsed_ns / 1_000_000_000


def _request_time_passed(request: ModelDelegationRequest | None) -> bool:
    """Whether no provider call can still fit inside the request's time limit.

    A provider call is bounded at one second or more, so less than that left
    cannot hold one (OMN-18925).
    """
    seconds_left = _request_seconds_left(request)
    return seconds_left is not None and seconds_left < 1.0


def _naming_the_request_limit(
    reason: str,
    failure_class: EnumDelegationFailureClass,
    request: ModelDelegationRequest,
) -> str:
    """``reason``, naming the request's time limit when that limit cut the call."""
    if failure_class is not EnumDelegationFailureClass.TIMEOUT or not (
        _request_time_passed(request)
    ):
        return reason
    return (
        f"{reason} (the request time limit of "
        f"{request.requested_timeout_seconds}s passed)"
    )


def _inference_timeout_seconds(workflow: DelegationWorkflowState) -> float:
    """Return the selected backend timeout in seconds, within wire-model bounds.

    Never longer than what is left of the request's time limit (OMN-18925).
    """
    if workflow.routing_decision is None:
        return 30.0
    timeout = workflow.routing_decision.timeout_ms / 1000.0
    seconds_left = _request_seconds_left(workflow.request)
    if seconds_left is not None:
        timeout = min(timeout, seconds_left)
    # ModelInferenceIntent.timeout_seconds is bounded at 600 by the core wire
    # model; a longer routed timeout is clamped here, not at routing.
    return max(1.0, min(600.0, timeout))


def _resolve_tenant_id(workflow: DelegationWorkflowState) -> str | None:
    """Resolve tenant identity for a terminal emission (OMN-14208).

    Under durable per-request state, ``workflow.tenant_id`` is persisted and
    reloaded fresh on every leg (proven by the state_codec round-trip golden
    test), so this recovery is normally a no-op — the acceptance-time pin
    survives unchanged. It exists as a defensive fallback for a durably-stored
    row whose tenant pin comes back unset (e.g. a pre-existing row from before
    this field, or any decode path that yields ``None``): legs 2-5 carry no
    tenant_id on their own wire payload, so without this fallback a lost pin
    would silently degrade to the shared 'omninode' projection column default
    — the exact OMN-14058 failure mode this design closes. Mirrors the
    acceptance-time precedence in ``handle_delegation_request``: the workflow's
    own pin wins, then the pinned request's tenant_id, then the single
    process-wide ``ONEX_TENANT_ID`` read.
    """
    if workflow.tenant_id:
        return workflow.tenant_id
    if workflow.request is not None and workflow.request.tenant_id:
        return workflow.request.tenant_id
    return get_settings().onex_tenant_id or None


def _route_identity(
    workflow: DelegationWorkflowState,
) -> tuple[str | None, int | None]:
    """Resolve the ROUTE-TIME identity a v2 routed terminal is stamped from.

    OMN-17802. Returns the backend reference the routing authority selected and
    the pricing-manifest version pinned when that route was accepted, or
    ``(None, None)`` when this workflow holds no accepted route carrying a
    backend identity.

    The pair is resolved together and returned together on purpose: a routed v2
    terminal requires BOTH, so half a pair is not a partially-stamped terminal,
    it is a run with no routed identity to state. The alternative -- deriving a
    reference from ``endpoint_url`` or ``model_used`` -- is the reconstruction
    the v2 family exists to retire, and the released class refuses a URL-shaped
    value rather than accepting it.
    """
    decision = workflow.routing_decision
    if decision is None or not decision.selected_backend_ref:
        return (None, None)
    return (decision.selected_backend_ref, workflow.pricing_manifest_version)


INFERENCE_INTENT_CREDENTIAL_LOST_ONEX_CODE: Final[
    Literal["ONEX_MARKET_INFERENCE_INTENT_CREDENTIAL_LOST"]
] = "ONEX_MARKET_INFERENCE_INTENT_CREDENTIAL_LOST"


def _provider_generation_id(llm_call_id: str | None) -> str | None:
    """The provider's response id out of the effect's ``llm_call_id``, or None.

    OMN-25856: the inference effect reports the provider's response id as
    ``llm_call_id`` and substitutes its own ``uuid4`` when the provider sent
    none (and on every failure return). A UUID-shaped value is that
    substitute, not a provider id, so it is not carried onto the terminal.
    """
    if not llm_call_id or not llm_call_id.strip():
        return None
    value = llm_call_id.strip()
    try:
        UUID(value)
    except ValueError:
        return value
    return None


def _provider_generation_id_field(
    terminal_cls: type[BaseModel], provider_generation_id: str | None
) -> dict[str, str]:
    """Terminal kwarg for the id, only where the core terminal declares it.

    Guarded on the field existing, like the other core-gated stamps in this
    module: a core older than the one carrying ``provider_generation_id`` would
    raise on ``extra="forbid"`` during a coordinated release window.
    """
    if provider_generation_id is None:
        return {}
    if "provider_generation_id" not in terminal_cls.model_fields:
        return {}
    return {"provider_generation_id": provider_generation_id}


def _boundary_failure_credential_source(
    workflow: DelegationWorkflowState,
    terminal: ModelBoundaryFailureTerminal,
    *,
    routing_leg: bool,
) -> EnumCredentialSource | None:
    """The credential fact a boundary-failure terminal can state.

    OMN-18196 criterion 2: a delegation refused for want of a credential records
    ``none``. The refusal is raised in the routing reducer, before the effect
    boundary resolves anything, so the routing leg is the one place this
    orchestrator learns of it, and ``CustomerKeyRefusedError`` carries the wire
    code ``CUSTOMER_PROVIDER_KEY_ABSENT_ONEX_CODE`` for every refusal reason. No
    call reached a provider, so ``none`` is the true credential source. A fact
    the effect boundary already recorded on an earlier rung is kept as it is, and
    any other routing failure claims nothing.
    """
    if workflow.inference_credential_source is not None:
        return workflow.inference_credential_source
    if routing_leg and terminal.failure_code == CUSTOMER_PROVIDER_KEY_ABSENT_ONEX_CODE:
        return EnumCredentialSource.NONE
    return None


def _routing_refusal_code(terminal: ModelBoundaryFailureTerminal) -> str | None:
    """The code of a refusal routing decided before any provider call, else None.

    A refusal is not a failed call: its terminal states no attempt and names the
    code (OMN-18925). Any other routing failure is left as it was.
    """
    if terminal.failure_code == CUSTOMER_PROVIDER_KEY_ABSENT_ONEX_CODE:
        return CUSTOMER_PROVIDER_KEY_ABSENT_ONEX_CODE
    if f"{PIN_REFUSED_CODE}:" in terminal.failure_reason:
        return PIN_REFUSED_CODE
    return None


class InferenceIntentCredentialLostError(Exception):
    """The built intent dropped a credential reference the decision named.

    OMN-18201. Raised instead of dispatching, on the same reasoning as
    ``CustomerKeyRefusedError``: every caller downstream of intent construction
    treats an intent as dispatchable, so a sentinel would need each of them to
    remember to check it, while an exception cannot be ignored into an
    unauthenticated provider call.

    ``error_code`` is read by the ``omnibase_infra`` boundary-failure terminal
    when the exception object survives to the boundary, and leads the message for
    the flattened path.
    """

    error_code: str

    def __init__(self, declared_ref: str, carried_ref: str | None) -> None:
        self.declared_ref = declared_ref
        self.carried_ref = carried_ref
        self.error_code = INFERENCE_INTENT_CREDENTIAL_LOST_ONEX_CODE
        super().__init__(
            f"[{INFERENCE_INTENT_CREDENTIAL_LOST_ONEX_CODE}] "
            "inference intent lost the credential reference the routing "
            f"decision named (declared {declared_ref!r}, intent carries "
            f"{carried_ref!r}); refusing to dispatch a call that would reach "
            "the provider unauthenticated"
        )


def expected_credential_source_for(
    decision: ModelRoutingDecision,
) -> EnumCredentialSource:
    """Classify what the effect boundary must authenticate this route with.

    OMN-18201. The routing decision is the last place this is knowable. Once an
    inference intent is on the wire, an absent ``api_key_ref`` is ambiguous: it
    is what a genuinely auth-free backend looks like, and it is also what a
    customer route looks like after its reference has gone missing. The effect
    boundary resolved that ambiguity the only way an absent reference permits --
    it called the provider with no Authorization header. Stamping the
    expectation here is what lets the boundary refuse instead.

    The tenant-overlay TIER decides first, before the reference is consulted at
    all. A decision resolved from a tenant overlay row is a customer route
    whether or not it still carries a usable reference (the house tenant's own
    row, stamped ``house_overlay`` by the reducer, is the one exception and is
    read by its reference like a platform rung), and a route whose
    reference has already gone missing is exactly the case that must not read as
    an auth-free backend. Keying on the reference alone would classify that
    ``NONE`` and license the headerless call this exists to refuse.

    Below the tier check the reference shape is the discriminator, and it is
    un-spoofable: ``is_tenant_credential_ref`` anchors on the minted ``cred_``
    prefix and uuid4 suffix (OMN-16944), so a house ``secret_ref`` cannot be
    mistaken for a customer one or the reverse.

    ``NONE`` is returned only for a decision that declares no reference on a
    non-customer tier -- a platform rung pointed at an auth-free endpoint, such
    as a local model. That is the one shape under which a call with no
    credential is correct, and saying so positively is what distinguishes it
    from a producer that predates this field and makes no claim.
    """
    # OMN-28107: the tenant's own machine takes no credential from the platform.
    if decision.route == OWN_MACHINE_ROUTE:
        return EnumCredentialSource.NONE
    # OMN-26365: the house tenant's own overlay row is not a customer route; the
    # reducer stamps its owner as ``cost_tier`` and it falls to the reference check.
    if (
        (decision.tier_name or "").strip() == TENANT_OVERLAY_TIER_NAME
        and decision.cost_tier != HOUSE_OVERLAY_COST_TIER
    ):
        return EnumCredentialSource.CUSTOMER_KEY
    ref = (decision.api_key_ref or "").strip()
    if not ref:
        return EnumCredentialSource.NONE
    if is_tenant_credential_ref(ref):
        return EnumCredentialSource.CUSTOMER_KEY
    return EnumCredentialSource.HOUSE


def _response_contract_metadata(
    task_class: str,
    response_contract: dict[str, object] | None,
) -> tuple[ModelDeliverableContract, str, EnumDelegationOutputShape, str]:
    """Return the one declared-contract identity used by every inference attempt."""
    deliverable_contract = resolve_task_class_deliverable_contract(
        task_class, response_contract
    )
    return (
        deliverable_contract,
        canonical_deliverable_contract_sha256(deliverable_contract),
        deliverable_contract.output_shape,
        render_response_contract_instruction(
            response_contract,
            output_shape=deliverable_contract.output_shape.value,
            render_start_marker=deliverable_contract.render_start_marker,
        ),
    )


def _extract_effective_deliverable(
    workflow: DelegationWorkflowState,
    response: ModelInferenceResponseData,
) -> tuple[
    ModelInferenceResponseData,
    ModelDelegationOutputRefusal | None,
    ModelDelegationDeliverableEvidence | None,
]:
    """Replace raw provider text with the single authority-located deliverable."""
    workflow.gate_content_override = None
    if response.error_message:
        return response, None, None
    if has_leading_reasoning_trace(segment_reasoning_preamble(response.content)):
        # OMN-18278: the gate judges the raw provider text, so the
        # no_leading_reasoning_trace floor sees the trace and refuses it; the
        # caller still receives only the extracted deliverable.
        workflow.gate_content_override = response.content
    assert workflow.effective_deliverable_contract is not None
    assert workflow.response_contract_sha256 is not None
    # OMN-19525: the routing decision carries the shape the prompt declared.
    # A declared single-word or exact-literal answer may arrive bare, with no
    # marker to locate; everything else is located as before.
    extraction = extract_deliverable(
        response.content,
        workflow.effective_deliverable_contract,
        requested_shape=(
            workflow.routing_decision.requested_shape
            if workflow.routing_decision is not None
            else EnumRequestedResponseShape.UNCONSTRAINED
        ),
    )
    workflow.preamble_chars = extraction.preamble_chars
    deliverable_evidence = ModelDelegationDeliverableEvidence(
        output_shape=workflow.effective_deliverable_contract.output_shape,
        contract_sha256=workflow.response_contract_sha256,
        deliverable_sha256=hashlib.sha256(extraction.deliverable.encode()).hexdigest(),
        deliverable_chars=len(extraction.deliverable),
        preamble_chars=extraction.preamble_chars,
        raw_chars=extraction.raw_chars,
        deliverable_start=extraction.deliverable_start,
        deliverable_end=extraction.deliverable_end,
    )
    refusal_reason = extraction.refusal
    if refusal_reason is None or (
        refusal_reason is EnumDeliverableExtractionRefusal.BELOW_SHARE_FLOOR
    ):
        workflow.output_refusal = None
        return (
            response.model_copy(update={"content": extraction.deliverable}),
            None,
            deliverable_evidence,
        )
    mapped_reason = {
        EnumDeliverableExtractionRefusal.AMBIGUOUS_UNMARKED: (
            EnumDelegationOutputRefusalReason.AMBIGUOUS_UNMARKED_DELIVERABLE
        ),
        EnumDeliverableExtractionRefusal.NO_SCHEMA_CONFORMING_JSON: (
            EnumDelegationOutputRefusalReason.NO_SCHEMA_CONFORMING_JSON
        ),
    }[refusal_reason]
    # OMN-17427: retain the provider's actual output for the gate, including
    # meaningful prose that omitted the required boundary. Grading a fabricated
    # blank misreports that case as empty. Extraction still withholds the caller's
    # output, and _gate_result_with_output_refusal enforces its deterministic
    # refusal even if the raw prose satisfies the content checks.
    if response.content.strip():
        workflow.gate_content_override = response.content
    return (
        response.model_copy(update={"content": ""}),
        ModelDelegationOutputRefusal(
            reason=mapped_reason,
            output_shape=workflow.effective_deliverable_contract.output_shape,
            contract_failure_reasons=extraction.contract_failure_reasons,
        ),
        deliverable_evidence,
    )


def _gate_content(
    workflow: DelegationWorkflowState, response: ModelInferenceResponseData
) -> str:
    """The text the quality gate judges for this attempt (OMN-19434)."""
    if workflow.gate_content_override is not None:
        return workflow.gate_content_override
    return response.content


def _gate_result_with_output_refusal(
    workflow: DelegationWorkflowState, result: ModelQualityGateResult
) -> ModelQualityGateResult:
    """Keep extraction's deterministic refusal in the verdict about raw text."""
    from omnimarket.delegation.deliverable_extraction import (
        gate_result_with_output_refusal,
    )

    return gate_result_with_output_refusal(
        result,
        workflow.output_refusal,
        raw_content=workflow.gate_content_override or "",
    )


_UNSET_REQUEST_MAX_TOKENS: Final[int] = int(
    ModelDelegationRequest.model_fields["max_tokens"].default
)


def _provider_max_tokens(
    request_max_tokens: int, backend_ceiling: int, *, budget_lifted: bool = False
) -> int:
    """The output limit the provider call carries.

    The routing decision's contract-declared ceiling (cloud-glm: 65536) is the
    bound. A request limit below the request model's own default is a deliberate cut by the
    caller (a job payload asking for 3 tokens) and is passed through, never
    above the ceiling. A request at or above that default is the unset value and posts the
    ceiling, as OMN-13345 requires.

    OMN-26566: once a call under the caller's cut ended ``finish_reason=length``
    the cut is lifted for the rest of the run (``budget_lifted``) and the call
    carries the route's own ceiling, which the overlay row or the settings
    store declares, never a literal here.
    """
    if budget_lifted:
        return backend_ceiling
    if request_max_tokens != _UNSET_REQUEST_MAX_TOKENS:
        return min(request_max_tokens, backend_ceiling)
    return backend_ceiling


def _apply_attempt_thinking_settings(
    workflow: DelegationWorkflowState,
    provider_request_options: dict[str, Any],
    prompt: str,
    model: str,
    backend_ref: str,
) -> tuple[dict[str, Any], str]:
    """The settings store's values for this task class on this model, over the profile's (OMN-28277).

    Only an entry scoped to the model is read, so nothing reaches a provider no
    entry names. After the thinking-off re-ask every later call of the run keeps
    thinking off.
    """
    assert workflow.request is not None
    scoped = read_model_sampling_settings(
        workflow.request.task_type, model, class_wide=False, files=False
    )
    if scoped is not None:
        provider_request_options, prompt = apply_class_sampling(
            provider_request_options, prompt, scoped
        )
    # OMN-18925: the backend row's own reasoning effort, as the local path sends
    # it (OMN-26365); thinking off still removes it.
    provider_request_options = with_backend_reasoning_effort(
        provider_request_options, read_backend_row_reasoning_effort(backend_ref)
    )
    if workflow.thinking_off_retry:
        provider_request_options = with_thinking_off(provider_request_options)
    workflow.sent_thinking_off = thinking_is_off(provider_request_options)
    return provider_request_options, prompt


def _build_model_inference_intent(
    *,
    base_url: str,
    model: str,
    system_prompt: str,
    prompt: str,
    max_tokens: int,
    temperature: float,
    timeout_seconds: float,
    correlation_id: UUID,
    inference_attempt_id: UUID,
    api_key_ref: str | None,
    extra_headers: dict[str, str] | None,
    provider_request_options: dict[str, Any],
    response_format: dict[str, object] | None,
    response_contract_sha256: str | None,
    response_contract_output_shape: EnumDelegationOutputShape | None,
    response_contract_instruction: str | None,
    tenant_id: str | None,
    route: str | None,
    provider: str | None,
    expected_credential_source: EnumCredentialSource,
    task_type: str | None = None,
) -> ModelInferenceIntent:
    # OMN-12815: base_url carries the COMPLETE endpoint URL from the routing
    # authority (decision.endpoint_url); the inference effect posts it verbatim.
    payload: dict[str, Any] = {
        "base_url": base_url,
        "model": model,
        "system_prompt": system_prompt,
        "prompt": prompt,
        "max_tokens": max_tokens,
        "temperature": temperature,
        "timeout_seconds": timeout_seconds,
        "correlation_id": correlation_id,
        "api_key_ref": api_key_ref,
        "extra_headers": extra_headers,
        "response_format": response_format,
        "response_contract_sha256": response_contract_sha256,
        "response_contract_output_shape": response_contract_output_shape,
        "response_contract_instruction": response_contract_instruction,
        "route": route,
        "provider": provider,
    }
    model_fields = getattr(ModelInferenceIntent, "model_fields", {})
    # OMN-15542: per-attempt identity. ``correlation_id`` addresses the WORKFLOW,
    # which outlives any single inference attempt — after an escalation resets the
    # route, a delayed response from the prior attempt still matches it and used to
    # be accepted against the NEW endpoint/tier (the live Qwen-model-on-Gemini-route
    # terminal). This id addresses the ATTEMPT, so the orchestrator can bind a
    # response to the route that actually produced it. Guarded on the model exposing
    # the field (same shape as tenant_id below) so a core older than the 0.46.11
    # release that carries it degrades to the pre-OMN-15542 behavior instead of
    # raising on ``extra="forbid"``.
    if "inference_attempt_id" in model_fields:
        payload["inference_attempt_id"] = inference_attempt_id
    if provider_request_options and "provider_request_options" in model_fields:
        payload["provider_request_options"] = provider_request_options
    # OMN-14280 (OMN-14208 slice-2 A-now): stamp the workflow tenant onto the
    # inference intent so the inference effect independently attributes its own
    # side effects to the owning tenant. Guarded on the model exposing the field
    # (mirrors provider_request_options above) so the producer degrades to the
    # slice-1 correlation_id -> tenant attribution against a pre-0.46.8 core
    # during the coordinated release window instead of raising extra="forbid".
    if "tenant_id" in model_fields:
        payload["tenant_id"] = tenant_id
    # OMN-18196: declare the route and its provider on the intent so the effect
    # can echo back what it actually called. OMN-18079 added these fields to the
    # intent and the response; read live on 2026-09-11, no producer had ever set
    # them, so every terminal carried None for both. They are a validated pair --
    # stamp both or neither. ``provider`` is None for a platform rung, which
    # declares no provider identity today; that absence is deliberate and must
    # not be filled in by parsing a backend id or a model name.
    if route and provider and "route" in model_fields and "provider" in model_fields:
        payload["route"] = route
        payload["provider"] = provider
    # OMN-18201: declare what the boundary must authenticate with. Guarded on the
    # field existing for the same reason as its neighbours above -- a core older
    # than 0.47.12 would raise on ``extra="forbid"`` for every call during a
    # coordinated release window. Absent on the wire means the boundary keeps its
    # pre-OMN-18201 behaviour, which is why the field is a tri-state enum rather
    # than a bool: a bool default would read as "no credential needed", making a
    # producer that forgot to stamp it indistinguishable from one declaring an
    # auth-free backend, and that is the fail-open shape being removed.
    if "expected_credential_source" in model_fields:
        payload["expected_credential_source"] = expected_credential_source
    # OMN-24039: stamp the task class so the inference effect resolves this call's
    # time ceiling from the code budget overlay budget of that class. Guarded on
    # the field existing, like its neighbours above: a core older than the
    # release that carries it would raise on ``extra="forbid"``. The effect reads
    # an intent that names no class against the overlay's own ``ceiling_s``.
    if task_type is not None and "task_type" in model_fields:
        payload["task_type"] = task_type
    intent = ModelInferenceIntent.model_validate(payload)
    # OMN-18201: the seam invariant, asserted at the only place that holds both
    # sides. A reference the routing decision named and the built intent does not
    # carry would be the 307bb78f failure in progress; raising converts a silent
    # loss into an attributable one.
    #
    # Measured lossless today, twice and by different methods: every
    # ``model_dump`` posture preserves the field locally, and the live intent for
    # 307bb78f was read off the broker still carrying its reference. So this is a
    # ratchet, not a repair -- and a ratchet is the point, because the loss was
    # never reproduced and the only honest guard is one that fires if it happens.
    if api_key_ref and not intent.api_key_ref:
        raise InferenceIntentCredentialLostError(api_key_ref, intent.api_key_ref)
    return intent


def _normalized_context_pack(request: ModelDelegationRequest) -> str:
    return (getattr(request, "context_pack", "") or "").strip()


def _context_pack_hash_for_event(request: ModelDelegationRequest) -> str:
    if not _normalized_context_pack(request):
        return ""
    return (getattr(request, "context_pack_hash", "") or "").strip()


def _prompt_with_context_pack(request: ModelDelegationRequest, prompt: str) -> str:
    context_pack = _normalized_context_pack(request)
    if not context_pack:
        return prompt
    return f"{context_pack}\n\n{prompt}"


_TEXT_OUTPUT_SHAPES = frozenset(
    {EnumDelegationOutputShape.MARKDOWN, EnumDelegationOutputShape.PLAIN_TEXT}
)


def _load_reask_mapping(key: str) -> Mapping[str, str]:
    """One of the contract's per-rule re-ask declarations (OMN-18925)."""
    with _CONTRACT_PATH.open(encoding="utf-8") as handle:
        return dict(yaml.safe_load(handle)[key])


_REASK_DIRECTIVES = _load_reask_mapping("reask_directives")
_REASK_LIMIT_DIRECTIVES = _load_reask_mapping("reask_limit_directives")
_REASK_COUNT_DIRECTIVES = _load_reask_mapping("reask_count_directives")
# The count the gate measured, as each of its length refusals words it.
_COUNT_IN_DETAIL_RE = re.compile(r"(?:response has |\()(\d+) (?:words|sentences)\b")
# The gate's refusal of a count the prompt states ends "... allows at most N".
_PROMPT_LIMIT_IN_DETAIL_RE = re.compile(r"allows at most (\d+)")


def _broken_length_limits(
    result: ModelQualityGateResult,
) -> dict[str, tuple[int, int | None]]:
    """The limit and count of each length rule that refused this answer (OMN-18925).

    The count is the one the refusal names, else unknown. A rule's own threshold where the verdict records one, else the count the
    refusal names. A blocking rule refuses by failing. A scored rule refused
    the answer only where the verdict passed it and the score bar did not.
    """
    broken: dict[str, tuple[int, int | None]] = {}
    for evaluation in result.rule_evaluations:
        if (
            evaluation.passed
            or evaluation.rule not in _REASK_LIMIT_DIRECTIVES
            or (evaluation.enforcement != "blocking" and not result.passed)
        ):
            continue
        detail = evaluation.detail or ""
        counted = _COUNT_IN_DETAIL_RE.search(detail)
        count = int(counted.group(1)) if counted else None
        if evaluation.threshold is not None:
            broken[evaluation.rule] = (evaluation.threshold, count)
        elif named := _PROMPT_LIMIT_IN_DETAIL_RE.search(detail):
            broken[evaluation.rule] = (int(named.group(1)), count)
    return broken


def _with_reask_directives(workflow: DelegationWorkflowState, prompt: str) -> str:
    """Append the text of each rule an earlier attempt of this run failed.

    OMN-18925. Read from the attempt history's rule names and the thresholds
    the last refused answer broke, never from that answer. A first ask has
    neither and is returned unchanged.
    """
    failed = {
        rule
        for attempt in workflow.escalation_history
        for rule in attempt.deterministic_failure_rules
    }
    texts = [text for rule, text in _REASK_DIRECTIVES.items() if rule in failed]
    for rule, text in _REASK_LIMIT_DIRECTIVES.items():
        if rule not in workflow.reask_limits:
            continue
        limit, count = workflow.reask_limits[rule]
        texts.append(text.format(limit=limit))
        if count is not None:
            texts.append(_REASK_COUNT_DIRECTIVES[rule].format(count=count))
    return "\n\n".join([prompt, *texts])


def _outbound_user_prompt(
    workflow: DelegationWorkflowState,
    decision: ModelRoutingDecision,
    prompt: str,
) -> str:
    """The user turn one inference attempt sends (OMN-18349).

    For a text deliverable the exact extraction-marker sentence first, then
    the caller's prompt (with its context pack), then the blocking rules the
    gate will grade this answer on. Both were previously only implied (the
    rules) or only in the system prompt (the marker), and on the lab a correct
    local answer was refused for each. Only the marker sentence is restated,
    and before the prompt: restated after it, a vague code request came back
    as a bullet list (``compose_user_prompt_with_output_directives`` records
    the measurement). The system prompt keeps its full copy of the contract
    instruction, so contract evidence still reads it as conveyed.

    A caller-declared or class-default JSON response contract replaces the
    task-class DoD in the gate, so no DoD rule is stated for one.
    """
    assert workflow.request is not None
    acceptance = (
        render_acceptance_directives(
            acceptance_rule_names(
                dod_deterministic=decision.dod_deterministic,
                dod_heuristic=decision.dod_heuristic,
                acceptance_criteria=workflow.request.acceptance_criteria,
                quality_contract_mode=workflow.request.quality_contract_mode,
            )
        )
        if workflow.effective_response_contract is None
        else None
    )
    deliverable_contract = workflow.effective_deliverable_contract
    text_shape_instruction = (
        render_extraction_marker_instruction(deliverable_contract.render_start_marker)
        if deliverable_contract is not None
        and deliverable_contract.output_shape in _TEXT_OUTPUT_SHAPES
        and deliverable_contract.render_start_marker is not None
        # OMN-26044: a prompt that states no task is not led by the marker
        # sentence; its bare reply is accepted without one.
        and decision.requested_shape is not EnumRequestedResponseShape.CONVERSATIONAL
        else None
    )
    user_prompt = compose_user_prompt_with_output_directives(
        # OMN-19432: a class that declares ``prompt_shape: facts_first`` states
        # the facts computed from the prompt before it; the prompt follows
        # unchanged, and a class that declares nothing gets it byte-identical.
        # OMN-21119: the facts are the caller's prompt's alone and follow the
        # pack, so nothing per-request precedes the pack's stable blocks.
        prompt=_prompt_with_context_pack(
            workflow.request,
            state_prompt_for_task_class(
                prompt=prompt, task_class=workflow.request.task_type
            ),
        ),
        acceptance_directives=acceptance,
        text_shape_instruction=text_shape_instruction,
    )
    return _with_reask_directives(workflow, user_prompt)


def _evaluate_compliance(
    workflow: DelegationWorkflowState,
    response: ModelInferenceResponseData,
    advance: Callable[
        [DelegationWorkflowState, EnumDelegationState], ModelFSMStateTransition
    ],
) -> list[BaseModel]:
    """Run one compliance-loop iteration; emit repair intent or accept (OMN-10794).

    Pre: workflow.state == ROUTED and workflow.request.output_schema_key
    is not None and workflow.request.compliance_budget is not None.
    """
    # Local import to keep the cold path off the legacy boot path.
    from omnimarket.nodes.node_delegation_orchestrator.handlers.handler_compliance_loop import (
        HandlerComplianceLoop,
    )

    assert workflow.request is not None
    assert workflow.request.output_schema_key is not None
    assert workflow.request.compliance_budget is not None
    assert workflow.routing_decision is not None

    loop = HandlerComplianceLoop()
    result = loop.evaluate(
        candidate_output=response.content,
        schema_key=workflow.request.output_schema_key,
        original_prompt=workflow.request.prompt,
        attempt_number=workflow.compliance_attempts,
        cumulative_tokens=workflow.accumulated_tokens,
        attempt_tokens=response.total_tokens,
        budget_limits=workflow.request.compliance_budget,
        run_id=str(workflow.correlation_id),
    )

    # Always update the running token total.
    workflow.accumulated_tokens = result.tokens_to_compliance

    if (
        result.compliant
        or result.repair_prompt == ""
        # OMN-18925: a repair is another provider call; past the request's time
        # limit none starts, and the answer in hand goes to the gate.
        or _request_time_passed(workflow.request)
    ):
        # Compliant or budget ABORT — record this attempt and forward to gate.
        advance(workflow, EnumDelegationState.INFERENCE_COMPLETED)
        _record_inference_response(workflow, response)
        return [
            ModelQualityGateIntent(
                payload=ModelQualityGateInput(
                    correlation_id=response.correlation_id,
                    task_type=workflow.request.task_type,
                    llm_response_content=_gate_content(workflow, response),
                    dod_deterministic=workflow.routing_decision.dod_deterministic,
                    dod_heuristic=workflow.routing_decision.dod_heuristic,
                    quality_contract_mode=workflow.request.quality_contract_mode,
                    acceptance_criteria=workflow.request.acceptance_criteria,
                    deliverable_evidence=workflow.deliverable_evidence,
                    response_contract=workflow.effective_response_contract,
                    grounding_source=workflow.request.prompt,
                )
            )
        ]

    # Non-compliant, budget allows another attempt — emit repair prompt.
    # ROUTED -> ROUTED self-loop: stay in ROUTED, increment attempt counter.
    advance(workflow, EnumDelegationState.ROUTED)
    workflow.compliance_attempts += 1
    workflow.inference_intent_in_flight = True
    # OMN-15542: the repair self-loop is a NEW attempt on the same route — mint a
    # fresh identity so the superseded attempt's response cannot be re-accepted.
    workflow.inference_attempt_ordinal += 1
    workflow.current_inference_attempt_id = uuid5(
        workflow.correlation_id,
        f"inference-attempt:{workflow.inference_attempt_ordinal}",
    )
    _bind_attempt_intent_ref(workflow, workflow.routing_decision.api_key_ref)
    temperature = _resolve_call_temperature(
        request_temperature=workflow.request.temperature,
        model=workflow.routing_decision.selected_model,
        task_type=workflow.request.task_type,
    )
    request_system_prompt = (
        workflow.request.system_prompt
        if workflow.request.system_prompt is not None
        else workflow.routing_decision.system_prompt
    )
    system_prompt, prompt, provider_request_options = apply_inference_protocol(
        system_prompt=compose_system_prompt_with_response_contract_instruction(
            system_prompt=request_system_prompt,
            instruction=workflow.response_contract_instruction,
        ),
        prompt=_outbound_user_prompt(
            workflow, workflow.routing_decision, result.repair_prompt
        ),
        model=workflow.routing_decision.selected_model,
        task_type=workflow.request.task_type,
    )
    provider_request_options, prompt = _apply_attempt_thinking_settings(
        workflow,
        provider_request_options,
        prompt,
        workflow.routing_decision.selected_model,
        workflow.routing_decision.selected_backend_ref,
    )
    return [
        _build_model_inference_intent(
            base_url=workflow.routing_decision.endpoint_url,
            model=workflow.routing_decision.selected_model,
            system_prompt=system_prompt,
            prompt=prompt,
            # OMN-13345: post the contract-declared per-backend output ceiling
            # resolved onto the routing decision (cloud-glm: 65536), NOT the
            # delegation request's max_tokens — that is the 8192
            # request default when unset and would truncate cloud
            # GLM (finish_reason=length), tanking the quality gate. Same defect
            # class as OMN-13342/#1282 (generation path).
            max_tokens=_provider_max_tokens(
                workflow.request.max_tokens,
                workflow.routing_decision.max_tokens,
                budget_lifted=workflow.output_budget_lifted,
            ),
            temperature=temperature,
            timeout_seconds=_inference_timeout_seconds(workflow),
            correlation_id=workflow.correlation_id,
            inference_attempt_id=workflow.current_inference_attempt_id,
            api_key_ref=workflow.routing_decision.api_key_ref,
            extra_headers=workflow.routing_decision.extra_headers,
            provider_request_options=provider_request_options,
            response_format=workflow.request.response_format,
            response_contract_sha256=workflow.response_contract_sha256,
            response_contract_output_shape=workflow.response_contract_output_shape,
            response_contract_instruction=workflow.response_contract_instruction,
            # OMN-14280: stamp the workflow tenant onto the repair-attempt intent
            # (same precedence as slice-1 terminal attribution via _resolve_tenant_id).
            tenant_id=_resolve_tenant_id(workflow),
            # OMN-18196: a compliance-repair attempt is a NEW call on the SAME
            # route, so it declares the same route. Omitting it here would make a
            # repaired delegation's terminal lose the provenance its first
            # attempt had -- and the repair path is the one that produces the
            # final content, so the terminal would be the one record with
            # nothing to say about who served it.
            route=workflow.routing_decision.route,
            provider=workflow.routing_decision.provider,
            # OMN-18201: a repair attempt is a new call on the SAME route, so it
            # declares the same expectation. Omitting it would leave the repair
            # path -- the one that produces the final content -- as the only
            # dispatch the boundary cannot refuse.
            expected_credential_source=expected_credential_source_for(
                workflow.routing_decision
            ),
            task_type=workflow.request.task_type,
        )
    ]


def _recorded_call_charge(
    workflow: DelegationWorkflowState | None, inputs: TerminalEmissionInputs
) -> Decimal | None:
    """The provider-stated charge of the call this terminal prices, or None.

    OMN-27474 r6: the charge is the recorded call's; it prices the terminal only when the terminal
    names that same call (model and served tokens), never a hoisted or re-issued attempt's.
    """
    if workflow is None:
        return None
    if (
        workflow.inference_model_used != inputs.model_used
        or workflow.inference_prompt_tokens != inputs.prompt_tokens
        or workflow.inference_completion_tokens != inputs.completion_tokens
    ):
        return None
    return workflow.inference_provider_reported_cost_usd


# OMN-27474 r6 G5: two sums of float costs are the same spend within this.
_USAGE_COST_TOLERANCE_USD = 1e-9


def _usage_source(
    measurement: ModelActualCostMeasurement, *, served_tokens: int, model_id: str
) -> EnumUsageSource:
    """MEASURED when the call was priced, UNKNOWN when it was not (the local rule, OMN-21260).

    A zero is measured on a route declared free or local that served tokens (TI6),
    and on a model id ending ":free" that served tokens when a cost model priced
    it (OMN-27474 AC38): the rule ``priced_spend`` applies to the runs row, which
    stores a ``no_cost_model`` zero as no cost. Any other zero is an unpriced call,
    never a measured $0.
    """
    if measurement.cash_cost_usd > 0:
        return EnumUsageSource.MEASURED
    if (
        measurement.cost_tier_type == EnumTierCostType.FREE_LOCAL.value
        and served_tokens > 0
    ):
        return EnumUsageSource.MEASURED
    if (
        served_tokens > 0
        and measurement.cost_measurement_source != "no_cost_model"
        and model_id.strip().casefold().endswith(":free")
    ):
        return EnumUsageSource.MEASURED
    return EnumUsageSource.UNKNOWN


def _usage_backend(
    backend_ref: object, model_id: str, tier_name: str | None
) -> str | None:
    """The backend a usage call was reached through (the local rule, OMN-25861).

    A customer-key route (the tenant overlay tier, or a BYOK catalogue backend)
    is the call's backend; any other route is a direct call, booked as the model
    itself; an unknown route is None, never direct.
    """
    ref = backend_ref.strip() if isinstance(backend_ref, str) else ""
    if not ref:
        return None
    if tier_name == TENANT_OVERLAY_TIER_NAME or resolve_byok_backend_by_id(ref):
        return ref
    return model_id


def _usage_call_events(
    workflow: DelegationWorkflowState | None,
    inputs: TerminalEmissionInputs,
    *,
    cost: ModelActualCostMeasurement,
    served_prompt_tokens: int,
    served_completion_tokens: int,
    backend_ref: object,
    hoisted: _HoistedTierCost | None,
) -> list[ModelUsageCallEvent]:
    """The terminal's model calls as usage calls, by the local rule (OMN-27474 r6 G5, OMN-20006).

    One call per attempt that reached a provider, on the model that served it,
    with its own cost, so an escalated run's spend splits per model and the
    calls sum to the run's ``cumulative_attempt_cost``. Tokens ride on the
    deciding (final) call only, so the usage tokens equal the runs row's. One
    call keeps the correlation id as its key; several take
    ``<correlation id>:<n>``, so a replay dedupes. Every call carries the run's
    tier. The usage projection reads them off llm-call-completed.
    """
    model_id = (
        hoisted.model_used if hoisted is not None else None
    ) or inputs.model_used
    final = ModelCloudUsageCall(
        model_id=model_id or "unknown",
        backend=_usage_backend(backend_ref, model_id, cost.cost_tier_name),
        prompt_tokens=served_prompt_tokens,
        completion_tokens=served_completion_tokens,
        cost_usd=cost.cash_cost_usd,
        usage_source=_usage_source(
            cost,
            served_tokens=served_prompt_tokens + served_completion_tokens,
            model_id=model_id or "",
        ),
    )
    # The hoist replaced the top level with one history tier and nothing else.
    prior = (
        list(workflow.banked_usage_calls)
        if workflow is not None and hoisted is None
        else []
    )

    def spent(calls: list[ModelCloudUsageCall]) -> float:
        return sum(call.cost_usd for call in calls)

    if (
        prior
        and abs(spent(prior) - inputs.prior_attempt_cost_usd)
        > _USAGE_COST_TOLERANCE_USD
    ):
        # A terminal that re-serves the last banked attempt has taken that
        # attempt's cost out of the prior spend: it is the final call.
        if (
            abs(spent(prior[:-1]) - inputs.prior_attempt_cost_usd)
            <= _USAGE_COST_TOLERANCE_USD
        ):
            prior = prior[:-1]
        else:
            _logger.warning(
                "metric_name=delegation_usage_calls_unreconciled correlation_id=%s "
                "banked_usd=%s prior_attempt_cost_usd=%s",
                inputs.correlation_id,
                spent(prior),
                inputs.prior_attempt_cost_usd,
            )
            prior = []
    calls = [call for call in (*prior, final) if call.carries_usage]
    if not calls:
        return []
    emitted_at = datetime.now(UTC)
    deciding = calls[-1]
    events: list[ModelUsageCallEvent] = []
    for ordinal, call in enumerate(calls, start=1):
        is_deciding = call is deciding
        events.append(
            ModelUsageCallEvent(
                call_id=(
                    str(inputs.correlation_id)
                    if len(calls) == 1
                    else f"{inputs.correlation_id}:{ordinal}"
                ),
                model_name=call.model_id,
                tenant_id=inputs.tenant_id,
                prompt_tokens=call.prompt_tokens if is_deciding else 0,
                completion_tokens=call.completion_tokens if is_deciding else 0,
                estimated_cost_usd=call.cost_usd,
                usage_source=call.usage_source,
                cost_tier_name=cost.cost_tier_name,
                backend=call.backend,
                timestamp=emitted_at,
            )
        )
    return events


_RUN_FACT_FIELDS = ("execution_duration_ms", "queue_wait_ms", "backend_id", "host")


def _terminal_run_facts(
    workflow: DelegationWorkflowState | None, inputs: TerminalEmissionInputs
) -> dict[str, object]:
    """The run facts a cloud terminal names, as the local terminal does (OMN-27474 r6, OMN-19448).

    Run time is the workflow's start to this terminal; queue wait is the request's emission to the
    workflow's start, clamped at 0 for clock skew as the local path clamps it; backend and host are the
    serving route's. Absent workflow state names none of them, and an omnibase_core that does not
    declare them is sent none (unchanged bytes).
    """
    declared = ModelDelegationCompleted.model_fields
    if workflow is None or not all(name in declared for name in _RUN_FACT_FIELDS):
        return {}
    now_ns = time.time_ns()
    facts: dict[str, object] = {
        # OMN-14208: wall-clock epoch subtraction -- see started_at_ns docstring.
        "execution_duration_ms": max(0, (now_ns - workflow.started_at_ns) // 1_000_000),
    }
    if workflow.request is not None:
        emitted_ns = int(workflow.request.emitted_at.timestamp() * 1_000_000_000)
        facts["queue_wait_ms"] = max(
            0, (workflow.started_at_ns - emitted_ns) // 1_000_000
        )
    decision = workflow.routing_decision
    backend = (
        (decision.selected_backend_ref or "").strip() if decision is not None else ""
    )
    if backend:
        facts["backend_id"] = backend
    host = endpoint_host(inputs.endpoint_url) if inputs.endpoint_url else None
    if host:
        facts["host"] = host
    return facts


@dataclass(frozen=True)
class TerminalEmissionInputs:
    """Single source of truth for a delegation terminal emission (OMN-13475).

    Every terminal site resolves its outcome into ONE of these and hands it to
    ``HandlerDelegationWorkflow._emit_terminal``. That builder is the *only*
    construction site for the canonical ``ModelDelegationResult``: it measures
    cost ONCE and reads the served tokens ONCE. OMN-13629 (WS-F Phase 1)
    collapsed the terminal to a SINGLE canonical event — the legacy compat
    ``ModelTaskDelegatedEvent`` co-writer was deleted, so the OMN-13408
    token/cost-zeroing divergence (two co-writers of one row) is structurally
    impossible: there is now exactly one writer.

    ``premium_counterfactual`` is supplied only when a saving should be banked
    (the accepted/completed path); on failure/agent paths it is ``None`` so the
    derived saving is 0.0 by construction.
    """

    completed: bool
    correlation_id: UUID
    task_type: str
    model_used: str
    endpoint_url: str
    content: str
    quality_passed: bool
    # OMN-18928 (K1): ``None`` when no final provider response was graded. A
    # quota, outage, timeout, cancellation or boundary failure is operational
    # evidence and never a model-quality score of zero.
    quality_score: float | None
    # OMN-18928 (K1): the runtime disposition and the verdict on the final
    # returned content, stated independently on every terminal. Neither has a
    # default, so a producer that forgets one fails at its construction site.
    operational_outcome: EnumDelegationOperationalOutcome
    content_verdict: EnumDelegationContentVerdict
    latency_ms: int
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    fallback_to_claude: bool
    failure_reason: str
    tokens_to_compliance: int
    compliance_attempts: int
    # Cost-measurement inputs (priced once inside _emit_terminal).
    cost_tier_name: str
    premium_counterfactual: ModelPremiumCounterfactual | None
    # Escalation / audit metadata (carried on the canonical terminal).
    escalation_count: int
    escalation_history: tuple[dict[str, object], ...]
    terminal_failure_reason: str | None
    routing_tiers_hash: str | None
    escalation_config_hash: str | None
    attempts_count: int
    # Compat-event-only descriptive fields.
    model_name: str
    session_id: UUID | None
    quality_gates_checked: list[str]
    quality_gates_failed: list[str]
    llm_call_id: str
    context_pack_hash: str
    # OMN-25856: the provider's own response id (an OpenRouter ``gen-...``),
    # carried onto the terminal so a receipt can be matched to the provider's
    # record. Never the effect's own fallback call id; see
    # ``_provider_generation_id``. None is "no provider id known".
    provider_generation_id: str | None = None
    # OMN-13535: metered spend already banked on PRIOR attempted tiers (rejected /
    # failed inference attempts that escalated). The terminal adds this to the
    # final tier's measured cost so cost_usd reflects the TOTAL metered spend
    # across every attempted tier — a metered tier that was attempted-but-rejected
    # (escalated to a free tier) still contributes its real cost to the row.
    # Defaulted so the A2A / non-escalating call sites are unaffected.
    prior_attempt_cost_usd: float = 0.0
    prior_attempt_prompt_tokens: int = 0
    prior_attempt_completion_tokens: int = 0
    # OMN-14058 (OPERATOR-ACCEPTED INTERIM): tenant identity pinned onto the
    # workflow at request-acceptance (ONEX_TENANT_ID fallback), carried onto
    # every terminal so delegation/savings projections can stamp a real tenant
    # instead of the shared 'omninode' column default. The durable per-tenant
    # identity design is OMN-14107.
    tenant_id: str | None = None
    # OMN-15464: structured quality evidence carried directly from the gate
    # result/bar authority. These stay empty for pre-gate inference failures and
    # remote-agent lifecycle terminals, where no quality bar was evaluated.
    required_quality_bar: float | None = None
    score_vs_required_bar: EnumQualityScoreComparison | None = None
    failed_acceptance_criteria: tuple[str, ...] = ()
    # OMN-18295: the gate's PER-RULE record -- each declared check's own verdict,
    # the threshold it applied, and whether it was entitled to veto. Carried for
    # passing rules too, so a reader can tell a rule that passed from one that
    # never ran. Empty for pre-gate inference failures and remote-agent
    # lifecycle terminals, where no quality rule was evaluated at all.
    rule_evaluations: tuple[ModelQualityRuleEvaluation, ...] = ()
    terminal_failure_cause: EnumDelegationTerminalFailureCause | None = None
    # OMN-18196: provenance of the call that produced this terminal, as reported
    # by the effect boundary. ``route``/``provider`` are a validated pair on the
    # terminal model -- both or neither. ``credential_source`` is deliberately
    # NOT paired with them: a call refused for want of a credential has a
    # credential source and no route at all. All three default to None so a
    # terminal whose workflow never ran an inference claims nothing.
    #
    # OMN-18223: the default is a fallback, NOT a per-site opt-out. Every
    # construction site in this module forwards all three from the workflow
    # state ``_record_inference_response`` wrote, and
    # ``test_omn18223_credential_source_survives_every_terminal`` fails the build
    # for any site that does not. Treating the default as an opt-out is what made
    # the inference-failure terminal report no credential for runs whose
    # credential the effect boundary had already resolved and recorded.
    route: str | None = None
    provider: str | None = None
    credential_source: EnumCredentialSource | None = None
    response_contract_evidence: ModelDelegationContractEvidence | None = None
    output_refusal: ModelDelegationOutputRefusal | None = None
    preamble_chars: int | None = None
    # OMN-18172: the request's canonical origin/classification, carried byte-for-
    # byte through durable state and every terminal construction site. None is
    # explicit legacy/unclassified provenance and must never imply synthetic.
    provenance: ModelDelegationProvenance | None = None
    # OMN-17802: the ROUTE-TIME identity the concrete v2 terminal is stamped
    # from. ``backend_ref`` is the backend the routing authority selected, read
    # off the accepted routing decision -- never reconstructed from
    # ``endpoint_url`` or ``model_used``, which stay diagnostics and are the
    # exact reconstruction the v2 family exists to retire (the released class
    # refuses a URL-shaped value outright). ``pricing_manifest_version`` is the
    # manifest version pinned onto the workflow when THAT route was accepted,
    # never re-read from whatever manifest happens to be current at
    # terminal-build time. Both are None together on a run that selected no
    # backend, and a run in that state carries ``unrouted_reason`` instead --
    # the two are mutually exclusive, which is what makes the disposition a
    # decision the call site OWNS rather than one this builder infers.
    backend_ref: str | None = None
    pricing_manifest_version: int | None = None
    unrouted_reason: EnumDelegationUnroutedReason | None = None


def _mark_response_source(
    history: tuple[dict[str, object], ...],
    attempt_index: int | None,
) -> tuple[dict[str, object], ...]:
    """Mark only the history entry that supplied the terminal's answer."""
    history_dicts = tuple(dict(attempt) for attempt in history)
    for index, attempt in enumerate(history_dicts):
        attempt.pop("supplied_response", None)
        if index == attempt_index:
            attempt["supplied_response"] = True
    return history_dicts


def _retained_response_fields(
    content: str,
    history: tuple[dict[str, object], ...],
    best_answered_draft: ModelAnsweredDraft | None,
) -> tuple[str, tuple[dict[str, object], ...]]:
    """Use the banked answer only when the terminal has no current text."""
    if content or best_answered_draft is None:
        return content, history
    return best_answered_draft.content, _mark_response_source(
        history, best_answered_draft.attempt_index
    )


def _terminal_response_fields(
    workflow: DelegationWorkflowState,
    content: str,
    *,
    current_answer_recorded: bool = False,
    retain_best: bool = True,
) -> tuple[str, tuple[dict[str, object], ...]]:
    """Serialize answer provenance without changing the attempt wire model."""
    history = tuple(
        attempt.model_dump(mode="json") for attempt in workflow.escalation_history
    )
    source_index = (
        len(history) - 1 if content and current_answer_recorded and history else None
    )
    history = _mark_response_source(history, source_index)
    return _retained_response_fields(
        content, history, workflow.best_answered_draft if retain_best else None
    )


@dataclass(frozen=True)
class _TerminalV2Facts:
    """The already-measured facts a concrete v2 terminal is built from.

    OMN-17802. ``_emit_terminal`` measures cost once and reconciles the served
    token counts once; both the v1 terminal and the v2 terminal are built from
    THOSE values, never from a second measurement. Passing them through one
    frozen record is what keeps that single-measurement property visible at the
    call site instead of resting on argument discipline.
    """

    cost_tier_name: str
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    cumulative_attempt_cost: float
    cumulative_input_tokens: int
    cumulative_output_tokens: int
    final_attempt_cost: float
    routing_tiers_hash: str | None
    escalation_config_hash: str | None


#: The word this producer already puts on the wire for "not applicable" on a
#: terminal that never got that far -- ``_terminal_failed_fields`` has used it
#: for ``model_used`` and ``endpoint_url`` since OMN-13470, and the gateway
#: renders it. The v2 base requires every field non-empty, so an UNROUTED
#: terminal, which by definition selected no tier, states the absence in the
#: established vocabulary rather than being unstatable over a field whose real
#: value is "there was none". The cost itself is 0.0 and is proven by the cost
#: model, not asserted here. Routed terminals get no such substitution: a routed
#: run that lost its tier is a producer defect and is reported as a gap.
_V2_NO_COST_TIER_SENTINEL: Final[str] = "none"


def _v2_common_fields(
    inputs: TerminalEmissionInputs,
    facts: _TerminalV2Facts,
) -> dict[str, object]:
    """Render the fields every concrete v2 terminal state shares."""
    return {
        "correlation_id": inputs.correlation_id,
        "task_type": inputs.task_type,
        "model_used": inputs.model_used,
        "endpoint_url": inputs.endpoint_url,
        "content": inputs.content,
        "latency_ms": inputs.latency_ms,
        "prompt_tokens": facts.prompt_tokens,
        "completion_tokens": facts.completion_tokens,
        "total_tokens": facts.total_tokens,
        "fallback_to_claude": inputs.fallback_to_claude,
        "failure_reason": inputs.failure_reason,
        "tokens_to_compliance": inputs.tokens_to_compliance,
        "compliance_attempts": inputs.compliance_attempts,
        "escalation_count": inputs.escalation_count,
        "escalation_history": inputs.escalation_history,
        "routing_tiers_hash": facts.routing_tiers_hash,
        "escalation_config_hash": facts.escalation_config_hash,
        "attempts_count": inputs.attempts_count,
        "cumulative_attempt_cost": facts.cumulative_attempt_cost,
        "cumulative_input_tokens": facts.cumulative_input_tokens,
        "cumulative_output_tokens": facts.cumulative_output_tokens,
        "final_attempt_cost": facts.final_attempt_cost,
        "context_pack_hash": inputs.context_pack_hash,
        "cost_tier_name": _v2_cost_tier_name(inputs, facts),
        "tenant_id": inputs.tenant_id,
    }


def _v2_cost_tier_name(
    inputs: TerminalEmissionInputs,
    facts: _TerminalV2Facts,
) -> str:
    """Resolve the cost tier the v2 terminal reports.

    The measured tier verbatim wherever the run had one. On an UNROUTED
    terminal, where no tier was ever selected, the established absence sentinel
    -- see :data:`_V2_NO_COST_TIER_SENTINEL`.
    """
    if facts.cost_tier_name:
        return facts.cost_tier_name
    if inputs.unrouted_reason is not None:
        return _V2_NO_COST_TIER_SENTINEL
    return ""


def _v2_common_gaps(
    inputs: TerminalEmissionInputs,
    facts: _TerminalV2Facts,
) -> tuple[str, ...]:
    """Name the shared-base facts this run cannot state, if any.

    Every field the v2 base declares is REQUIRED and non-empty by construction:
    the family exists so a consumer never has to read a null as a fact. A run
    that genuinely lacks one of them therefore cannot be stated as a v2
    terminal, and the honest answer is to name what is missing -- not to
    substitute a placeholder, which would put an invented value on the wire
    under a contract that promises there are none.

    Returning the gaps rather than raising is deliberate: the v1 terminal in the
    same fan-out is the run's answer to its caller, and losing it to a
    ValidationError raised on the v2 half would be the OMN-14600 silent-loss
    class over again -- a strictly worse outcome than a recorded, counted gap.
    """
    required_text: dict[str, str | None] = {
        "model_used": inputs.model_used,
        "endpoint_url": inputs.endpoint_url,
        "task_type": inputs.task_type,
        "cost_tier_name": _v2_cost_tier_name(inputs, facts),
        "tenant_id": inputs.tenant_id,
        "routing_tiers_hash": facts.routing_tiers_hash,
        "escalation_config_hash": facts.escalation_config_hash,
    }
    gaps = [name for name, value in required_text.items() if not value]
    if inputs.compliance_attempts < 1:
        gaps.append("compliance_attempts")
    if inputs.attempts_count < 1:
        gaps.append("attempts_count")
    return tuple(gaps)


def _v2_quality_bar_evaluation(
    inputs: TerminalEmissionInputs,
) -> ModelQualityBarEvaluation | None:
    """Restate the run's OWN quality verdict as the typed v2 sub-model.

    Built only from values the v1 terminal already publishes for this same run
    -- the gate's score, the bar the required-bar authority applied, and the
    comparison the orchestrator already derived from those two. Nothing is
    recomputed and no bar is invented: when the run carries no applied bar (a
    pre-gate failure, or the OMN-15539 judge-unavailable deterministic-floor
    completion that deliberately omits the unapplied bar) this returns ``None``
    and the caller records a gap.
    """
    if (
        inputs.required_quality_bar is None
        or inputs.score_vs_required_bar is None
        or inputs.quality_score is None
    ):
        return None
    return ModelQualityBarEvaluation(
        quality_score=inputs.quality_score,
        required_quality_bar=inputs.required_quality_bar,
        score_vs_required_bar=inputs.score_vs_required_bar,
    )


def _inference_failure_cause(
    workflow: DelegationWorkflowState,
    failure_class: EnumDelegationFailureClass | None,
    error_message: str,
) -> EnumDelegationTerminalFailureCause | None:
    """The cause of a run whose LAST rung's inference call failed.

    OMN-19004. The last rung's error is the last thing that went wrong, not
    necessarily what decided the run. Measured on ``6ce51f77``: three rungs
    answered and were refused by the quality gate, the fourth hit a real HTTP
    429, and the whole run was reported quota-exhausted. When the escalation
    history already records the gate refusing an answer, the gate decided the
    run; the final 429 only stopped the ladder collecting another answer, and
    it stays legible in that rung's own failure reason.

    OMN-19450: a final failure the provider's own signal classifies names that
    cause instead of none, so the terminal the projection copies agrees with
    the one the caller reads. A rejected credential is ``auth_failed``, an
    exceeded call budget is ``timeout``, and a response the provider cut off at
    ``finish_reason=length`` is ``quality_gate_refused``: the output-budget rule
    refused an answer the provider did give, and the rung records the stop
    reason and the truncated flag that tell it apart from a rule's veto. An
    empty body or choices is ``provider_error``. Any other final failure
    states no cause rather than inventing one.
    """
    if ladder_is_gate_decided(
        [
            (attempt.acceptance_decision, attempt.acceptance_reason)
            for attempt in workflow.escalation_history
        ]
    ):
        return EnumDelegationTerminalFailureCause.QUALITY_GATE_REFUSED
    if workflow.escalation_history and workflow.escalation_history[-1].truncated:
        return EnumDelegationTerminalFailureCause.QUALITY_GATE_REFUSED
    # OMN-21370: the effect could not read its settings; no provider failed.
    if names_unanswered_settings_store(error_message):
        return EnumDelegationTerminalFailureCause.SETTINGS_STORE_UNAVAILABLE
    if failure_class is EnumDelegationFailureClass.RATE_LIMITED:
        return EnumDelegationTerminalFailureCause.PROVIDER_QUOTA_EXHAUSTED
    if failure_class is EnumDelegationFailureClass.PROVIDER_AUTH_FAILED:
        return EnumDelegationTerminalFailureCause.AUTH_FAILED
    if failure_class is EnumDelegationFailureClass.TIMEOUT:
        return EnumDelegationTerminalFailureCause.TIMEOUT
    if workflow.escalation_history and any(
        marker in reason.lower()
        for reason in workflow.escalation_history[-1].failure_reasons
        for marker in _EMPTY_INFERENCE_RESPONSE_MARKERS
    ):
        return EnumDelegationTerminalFailureCause.PROVIDER_ERROR
    return None


# Held by name: the inventory script reads the class's module path in a node's
# source as that node reading a settings table, which this one does not.
_SETTINGS_STORE_UNANSWERED_CLASS = "NodeOverlayStoreUnansweredError"


def _boundary_failure_cause(
    terminal: ModelBoundaryFailureTerminal,
) -> EnumDelegationTerminalFailureCause | None:
    """The cause a leg's boundary failure states, or ``None`` (OMN-21370).

    The boundary names the raised class; a wrapped raise keeps only the words.
    """
    if (
        terminal.failure_class == _SETTINGS_STORE_UNANSWERED_CLASS
        or names_unanswered_settings_store(terminal.failure_reason)
    ):
        return EnumDelegationTerminalFailureCause.SETTINGS_STORE_UNAVAILABLE
    return None


def _v2_routed_failure_cause(
    inputs: TerminalEmissionInputs,
    evaluation: ModelQualityBarEvaluation,
) -> ModelDelegationProviderFailureCause | ModelDelegationQualityGateRejection | None:
    """Resolve the ONE closed cause arm a routed failure carries.

    A routed failure has exactly one cause, and the two arms are not
    interchangeable. An observed provider classification wins, because it is a
    fact the provider itself reported. Absent one, a verdict below the required
    bar is a quality-gate rejection -- the arm the plan adds precisely so a
    gate rejection is not forced to invent a provider cause. A routed failure
    that observed neither has no cause to state, and is reported as a gap.

    OMN-19004: ``QUALITY_GATE_REFUSED`` is a cause the GATE decided, so it
    selects the gate-rejection arm and never the provider arm, which core
    refuses to carry it. The gate arm requires a below-bar verdict; a
    gate-decided run at or above its bar (a veto on a scored answer) has no
    truthful v2 arm yet, and is reported as a gap rather than forced into one.
    """
    if (
        inputs.terminal_failure_cause
        is EnumDelegationTerminalFailureCause.QUALITY_GATE_REFUSED
    ):
        if evaluation.score_vs_required_bar is EnumQualityScoreComparison.BELOW_BAR:
            return ModelDelegationQualityGateRejection(kind="quality_gate_rejection")
        return None
    if inputs.terminal_failure_cause is not None:
        return ModelDelegationProviderFailureCause(
            kind="provider", cause=inputs.terminal_failure_cause
        )
    if evaluation.score_vs_required_bar is EnumQualityScoreComparison.BELOW_BAR:
        return ModelDelegationQualityGateRejection(kind="quality_gate_rejection")
    return None


INVALID_REQUEST_FAILURE_REASON = (
    "DelegationRequestInvalidError: ONEX_DELEGATION_REQUEST_INVALID"
)
"""The ``terminal_failure_reason`` of a request refused by the wire model (OMN-26043)."""

TERMINAL_CONSTRUCTION_FAILED_REASON = "terminal_construction_failed"
"""The ``terminal_failure_reason`` a degraded terminal carries (OMN-18978).

A stable token so a reader, a projection or a sweep can count these without
parsing the validation message appended after it.
"""


def _unconstructible_terminal(
    inputs: TerminalEmissionInputs,
    error: ValidationError,
) -> ModelDelegationFailed:
    """The terminal a run gets when its own terminal will not validate.

    OMN-18978. Every field below is either required by the wire DTO or is the
    explanation of what happened; everything optional is dropped, because an
    optional field is exactly where the rejected value came from and carrying
    it forward would fail the same way. What survives is the run's identity,
    its answer, and a reason naming the validation error and the workflow this
    happened to.

    **This is a degraded record and it says so.** It is emitted on the FAILED
    topic even when the run had been decided COMPLETED, and the typed pair
    ``TERMINAL_CONSTRUCTION_FAILED`` / ``UNDETERMINED`` says the content was
    never graded by a terminal that survived construction (OMN-19013). The
    gate's own ``quality_passed`` is kept as it was decided, not rewritten by the
    delivery failure. The answer itself is not thrown away -- ``content`` is
    carried -- so a caller reading the receipt still has the text, with the
    reason it arrived stripped of its evidence.

    **It never invents a cause.** ``terminal_failure_cause`` stays ``None``
    rather than borrowing one of the three provider-side enum members, none of
    which is true here: nothing about the provider failed. The free-text reason
    is the honest carrier.

    **Honest limit.** This closes ``ValidationError``, the measured failure and
    the one the wire DTOs raise. A construction failure of another class -- an
    ``AssertionError`` from an invariant below, say -- still propagates, and the
    caller still waits out its budget. Widening the catch to ``Exception``
    would turn every programming error in this builder into a degraded terminal
    that looks like a data problem, which buys silence rather than removing it.
    """
    _logger.error(
        "metric_name=delegation_terminal_unconstructible "
        "correlation_id=%s completed=%s error=%s",
        inputs.correlation_id,
        inputs.completed,
        _one_line(str(error)),
    )
    return ModelDelegationFailed(
        correlation_id=inputs.correlation_id,
        task_type=inputs.task_type,
        # OMN-22221: attribution is not optional evidence. The projection writer
        # refuses a terminal with no tenant (OMN-20651).
        tenant_id=inputs.tenant_id,
        model_used=inputs.model_used,
        endpoint_url=inputs.endpoint_url,
        content=inputs.content,
        # OMN-19013: this is the original gate fact. The failed topic states that
        # delivery failed; it must not rewrite a gate decision already made. Core
        # admits quality_passed=True on a failed terminal only for the
        # construction pair below.
        quality_passed=inputs.quality_passed,
        # OMN-18928 (K1): the one pair Core reserves for this case. The content
        # was never graded by a terminal that survived construction, so the
        # verdict is undetermined and the score, whose evidence fields are what
        # failed to validate, is not carried forward.
        operational_outcome=EnumDelegationOperationalOutcome.TERMINAL_CONSTRUCTION_FAILED,
        content_verdict=EnumDelegationContentVerdict.UNDETERMINED,
        quality_score=None,
        latency_ms=inputs.latency_ms,
        fallback_to_claude=inputs.fallback_to_claude,
        failure_reason=(
            f"{TERMINAL_CONSTRUCTION_FAILED_REASON}: the terminal for workflow "
            f"{inputs.correlation_id} did not validate -- {_one_line(str(error))}"
        ),
        terminal_failure_reason=TERMINAL_CONSTRUCTION_FAILED_REASON,
    )


def _seconds_since(moment: datetime) -> int:
    """Whole wall seconds from ``moment`` to now; a naive ``moment`` is UTC (OMN-22822)."""
    aware = moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)
    return (time.time_ns() - int(aware.timestamp() * 1_000_000_000)) // 1_000_000_000


def _one_line(text: str) -> str:
    """A multi-line validation message flattened for one log line and one field."""
    return " ".join(text.split())


def _build_v2_terminal(
    inputs: TerminalEmissionInputs,
    facts: _TerminalV2Facts,
) -> tuple[BaseModel | None, tuple[str, ...]]:
    """Select and construct the ONE concrete v2 terminal this run's facts name.

    OMN-17802. The disposition is not inferred here: the call site states it, as
    a routed identity pair or a closed ``unrouted_reason``, and the two are
    mutually exclusive. The outcome is ``inputs.completed``. Those two choose
    exactly one of the three released classes.

    Returns the terminal and an empty gap tuple, or ``(None, gaps)`` naming
    every fact this run cannot state. Every construction below is guarded by a
    predicate that mirrors the released class's own invariants, so a returned
    terminal cannot raise at construction and a run that would violate one is
    reported as a gap instead of crashing the terminal the caller is waiting on.
    """
    gaps = list(_v2_common_gaps(inputs, facts))
    routed = (
        inputs.backend_ref is not None and inputs.pricing_manifest_version is not None
    )
    if routed and inputs.unrouted_reason is not None:
        gaps.append("routing_disposition_ambiguous")
    if not routed and inputs.unrouted_reason is None:
        gaps.append("routing_disposition_unresolved")
    if gaps:
        return (None, tuple(gaps))

    common = _v2_common_fields(inputs, facts)

    if not routed:
        assert inputs.unrouted_reason is not None
        if not inputs.terminal_failure_reason:
            return (None, ("terminal_failure_reason",))
        if inputs.completed:
            # A run that selected no backend cannot have completed one. This is
            # a contradiction in the caller's own inputs, not a missing fact.
            return (None, ("unrouted_terminal_claims_completion",))
        return (
            ModelDelegationTerminalFailedUnroutedV2(
                **common,
                routing_disposition=EnumDelegationRoutingDisposition.UNROUTED,
                terminal_outcome=EnumDelegationTerminalOutcome.FAILED,
                unrouted_reason=inputs.unrouted_reason,
                terminal_failure_reason=inputs.terminal_failure_reason,
            ),
            (),
        )

    assert inputs.backend_ref is not None
    assert inputs.pricing_manifest_version is not None
    if inputs.pricing_manifest_version < 1:
        return (None, ("pricing_manifest_version",))
    if urlparse(inputs.backend_ref).scheme or urlparse(inputs.backend_ref).netloc:
        # The released class refuses this outright. Catching it here names the
        # producer defect instead of losing the v1 terminal to a ValidationError.
        return (None, ("backend_ref_is_url_shaped",))
    evaluation = _v2_quality_bar_evaluation(inputs)
    if evaluation is None:
        return (None, ("quality_bar_evaluation",))
    if any(not criterion.strip() for criterion in inputs.failed_acceptance_criteria):
        return (None, ("failed_acceptance_criteria_blank_entry",))

    routed_fields: dict[str, object] = {
        "backend_ref": inputs.backend_ref,
        "pricing_manifest_version": inputs.pricing_manifest_version,
    }

    # OMN-28794: pass the measured evidence through unchanged, only on a
    # routed terminal whose Core version supports it. Older readers forbid extras.
    terminal_type = (
        ModelDelegationTerminalCompletedV2
        if inputs.completed
        else ModelDelegationTerminalFailedRoutedV2
    )
    if (
        inputs.response_contract_evidence is not None
        and "response_contract_evidence" in terminal_type.model_fields
    ):
        routed_fields["response_contract_evidence"] = inputs.response_contract_evidence

    if inputs.completed:
        if not inputs.quality_passed:
            return (None, ("completed_terminal_did_not_pass_quality",))
        if evaluation.score_vs_required_bar is EnumQualityScoreComparison.BELOW_BAR:
            return (None, ("completed_terminal_below_required_bar",))
        if inputs.failed_acceptance_criteria:
            return (None, ("completed_terminal_carries_failed_criteria",))
        return (
            ModelDelegationTerminalCompletedV2(
                **common,
                **routed_fields,
                routing_disposition=EnumDelegationRoutingDisposition.ROUTED,
                terminal_outcome=EnumDelegationTerminalOutcome.COMPLETED,
                quality_passed=True,
                quality_bar_evaluation=evaluation,
                failed_acceptance_criteria=(),
            ),
            (),
        )

    if inputs.quality_passed:
        return (None, ("failed_terminal_claims_quality_passed",))
    if not inputs.terminal_failure_reason:
        return (None, ("terminal_failure_reason",))
    cause = _v2_routed_failure_cause(inputs, evaluation)
    if cause is None:
        return (None, ("routed_failure_cause",))
    if (
        evaluation.score_vs_required_bar is EnumQualityScoreComparison.AT_OR_ABOVE_BAR
        and not inputs.failed_acceptance_criteria
    ):
        # The released class refuses a quality-failed verdict at or above the
        # bar that names no criterion: it would assert a failure with nothing
        # that failed.
        return (None, ("failed_acceptance_criteria",))
    return (
        ModelDelegationTerminalFailedRoutedV2(
            **common,
            **routed_fields,
            routing_disposition=EnumDelegationRoutingDisposition.ROUTED,
            terminal_outcome=EnumDelegationTerminalOutcome.FAILED,
            quality_passed=False,
            quality_bar_evaluation=evaluation,
            failed_acceptance_criteria=inputs.failed_acceptance_criteria,
            terminal_failure_reason=inputs.terminal_failure_reason,
            routed_failure_cause=cause,
        ),
        (),
    )


@dataclass(frozen=True)
class _HoistedTierCost:
    """The metered ``escalation_history`` tier hoisted onto a residual
    null-top-level FAILED terminal (OMN-13408 emitter hoist).

    ``measurement`` is re-derived from the tier name + served tokens through the
    SAME ``recompute_actual_cost_and_savings`` the completed/projection paths use
    — the per-attempt ``cost_usd`` stamped in history is the audit copy, but the
    authoritative top-level cost is re-priced here so a single canonical formula
    owns it (no trust of a stale stamped value).
    """

    measurement: ModelActualCostMeasurement
    prompt_tokens: int
    completion_tokens: int
    # OMN-27474 r6 G5: the hoisted tier's model, for the usage call; None when
    # the history entry names none.
    model_used: str | None = None


@dataclass(frozen=True)
class _AttemptProviderFacts:
    """Provider facts of one attempt (OMN-20154)."""

    provider_id: str | None
    host: str | None
    http_status: int | None
    provider_code: str | None
    failure_class: str | None


@dataclass
class DelegationWorkflowState:
    """Mutable workflow state for a single delegation correlation_id."""

    correlation_id: UUID
    state: EnumDelegationState = EnumDelegationState.RECEIVED
    request: ModelDelegationRequest | None = None
    # The response contract is resolved exactly once, at request acceptance.
    # An explicit caller declaration has precedence over the task-class default;
    # every inference attempt and the quality gate consume this pinned value.
    effective_response_contract: dict[str, object] | None = None
    effective_deliverable_contract: ModelDeliverableContract | None = None
    response_contract_sha256: str | None = None
    response_contract_output_shape: EnumDelegationOutputShape | None = None
    response_contract_instruction: str | None = None
    # The inference adapter records this only after serializing an outbound
    # provider request. The workflow carries that first-hand evidence forward.
    response_contract_evidence: ModelDelegationContractEvidence | None = None
    deliverable_evidence: ModelDelegationDeliverableEvidence | None = None
    output_refusal: ModelDelegationOutputRefusal | None = None
    preamble_chars: int | None = None
    # OMN-19434: the text the quality gate judges for the current attempt when
    # it is NOT the deliverable handed to the caller. Set only when extraction
    # refused a response that is reasoning with no answer behind it; ``None``
    # means the gate judges the deliverable, as it always has.
    gate_content_override: str | None = None
    routing_decision: ModelRoutingDecision | None = None
    invocation_command: ModelInvocationCommand | None = None
    inference_content: str | None = None
    inference_model_used: str | None = None
    inference_latency_ms: int = 0
    inference_prompt_tokens: int = 0
    inference_completion_tokens: int = 0
    inference_total_tokens: int = 0
    inference_llm_call_id: str = ""
    # OMN-18196: the route/provider/credential findings the INFERENCE EFFECT
    # reported on its response. They are held here, not re-read off the routing
    # decision at terminal-build time, because the decision says what was
    # INTENDED and the response says what the boundary actually did. On an
    # escalation those two diverge, and the terminal must record the call that
    # answered, not the route the ladder was pointing at when it finished.
    inference_route: str | None = None
    inference_provider: str | None = None
    inference_credential_source: EnumCredentialSource | None = None
    # OMN-27474 r6: the charge the provider stated for the recorded call (OpenRouter usage.cost);
    # None when it stated none. Cleared with the rest of the inference state.
    inference_provider_reported_cost_usd: Decimal | None = None
    # OMN-27474 AC39: why the provider stopped on the recorded call, as the model-call step
    # reported it; ABSENT when it reported none. Cleared with the rest of the inference state.
    inference_finish_reason: EnumProviderFinishReason = EnumProviderFinishReason.ABSENT
    # OMN-13644: context-pack hash captured ONCE at request acceptance so it
    # persists onto EVERY terminal (COMPLETED and FAILED/ESCALATED) — escalation
    # re-routing or prompt-text loss between attempts must NOT drop it. Reading it
    # off ``request`` at terminal-build time would re-derive a value that can be
    # lost if the request is not intact; storing it here pins the OFF/ON-arm value
    # from acceptance. Defaults to '' (OFF-arm: no context pack supplied).
    context_pack_hash: str = ""
    # OMN-17802: the pricing-manifest version in force when THIS workflow's
    # current route was accepted, pinned at the route boundary in
    # ``handle_routing_decision`` and re-pinned on every re-route. The v2
    # terminal stamps it from here rather than calling the manifest at
    # terminal-build time: a manifest that is reloaded or rolled forward mid-run
    # would otherwise silently re-price the record of a call that was priced
    # under the previous one. None means no route was ever accepted, which is
    # exactly the runs that carry no routed identity either.
    pricing_manifest_version: int | None = None
    gate_result: ModelQualityGateResult | None = None
    # OMN-14208: wall-clock epoch, NOT time.monotonic_ns(). monotonic_ns has a
    # process/boot-local epoch — durable cross-process state (a leg replayed in
    # a different process than the one that started the workflow) makes a
    # monotonic-vs-monotonic subtraction across processes meaningless (garbage
    # or negative elapsed_ms). latency_ms is an observability metric on the
    # terminal event, not an ordering authority, so an absolute epoch is correct.
    started_at_ns: int = field(default_factory=time.time_ns)
    # Compliance-loop counters (OMN-10794). The orchestrator owns the loop,
    # ``compliance_attempts`` counts the inference attempts it has issued so
    # far (1 = first attempt) and ``accumulated_tokens`` is the running sum
    # of tokens across all attempts. Both are forwarded onto the terminal
    # canonical ModelDelegationResult.
    compliance_attempts: int = 0
    accumulated_tokens: int = 0
    inference_intent_in_flight: bool = False
    # OMN-15542: identity of the ONE inference attempt currently in flight. Set
    # whenever the orchestrator emits a ModelInferenceIntent (initial dispatch,
    # escalation re-dispatch, same-tier sibling retry, retry-local, and the
    # compliance-loop repair self-loop) and compared against the attempt id the
    # inference effect echoes on the response. A response carrying any OTHER
    # attempt id belongs to a superseded route and is dropped without touching
    # workflow state, costs, gate inputs, or terminal provenance. Persisted with
    # the rest of the workflow state so the binding survives a leg replayed in a
    # different process.
    current_inference_attempt_id: UUID | None = None
    # Monotonic across all inference attempts, including same-tier retries and
    # compliance repairs. Persisted so a resumed workflow continues the sequence;
    # the default lets older rows decode. Together with correlation_id this makes
    # attempt identity deterministic when recorded inputs are replayed (OMN-19560).
    inference_attempt_ordinal: int = 0
    # OMN-15542: typed, durable evidence for every response rejected as
    # superseded. A silent drop would leave the route-honesty guard unfalsifiable
    # from the control plane — this list is what proves a stale response was
    # REJECTED rather than relabelled, and names the endpoint/tier/model it would
    # have been falsely attributed to. Append-only audit: it never feeds costs,
    # gate inputs, escalation, or terminal provenance. Round-trips through the
    # node's state_io codec with the rest of the state; an older persisted row
    # with no such key decodes to the empty default.
    stale_response_rejections: list[ModelStaleInferenceResponseRejection] = field(
        default_factory=list
    )
    # OMN-22822: the response that arrived after the run's completion bound and
    # closed it as expired instead of retrying or escalating. None on every run
    # that finished inside its bound; an older row decodes to None.
    expired_inference_response: ModelExpiredInferenceResponse | None = None
    # OMN-22822: the replayed delegation request, or the replayed quality-gate
    # result, that arrived after the run's deadline and closed it as expired
    # instead of routing or escalating. None on every run that met its deadline.
    expired_delegation_request: ModelExpiredDelegationRequest | None = None
    expired_quality_gate_result: ModelExpiredQualityGateResult | None = None
    routing_intent_replayed: bool = False
    # Escalation state (OMN-12254). Tracks tier escalation across quality gate
    # failures. ``escalation_count`` is incremented on each escalation;
    # ``current_tier_name`` is set from ModelRoutingDecision.tier_name;
    # ``escalation_history`` records each tier attempt as a typed model.
    escalation_count: int = 0
    current_tier_name: str | None = None
    escalation_history: list[ModelDelegationEscalationAttempt] = field(
        default_factory=list
    )
    best_answered_draft: ModelAnsweredDraft | None = None
    # OMN-18925: the limit of each length rule the last refused answer broke
    # and that answer's count, by rule name; the next ask states both.
    reask_limits: dict[str, tuple[int, int | None]] = field(default_factory=dict)
    # OMN-13535: cumulative metered spend across ALL attempted tiers (not just the
    # final accepted one). Each attempt recorded into ``escalation_history`` adds
    # its served tokens + measured metered cost here BEFORE the inference state is
    # reset for the next tier. The terminal reports this cumulative spend so a
    # metered tier that was attempted-but-rejected (escalated to a free tier)
    # still contributes its real ``cost_usd`` to the projection — the prior
    # behavior dropped it, leaving the row at ``cost_usd=0`` despite a real
    # metered cloud call.
    # Preserve the last banked call's evidence when a later leg returns nothing.
    last_served_attempt: ModelDelegationEscalationAttempt | None = None
    last_served_routing_decision: ModelRoutingDecision | None = None
    # OMN-18925: the route of the last call banked, served or not.
    last_tried_routing_decision: ModelRoutingDecision | None = None
    cumulative_attempt_cost_usd: float = 0.0
    cumulative_attempt_prompt_tokens: int = 0
    cumulative_attempt_completion_tokens: int = 0
    # OMN-27474 r6 G5: the model call of every banked (abandoned) attempt, in
    # order, so the terminal books one usage call per model as the local path
    # does. ``priced_attempt_call`` is the attempt ``_record_escalation_attempt``
    # priced last; ``_bank_attempt_spend`` moves it here when it banks that spend.
    banked_usage_calls: list[ModelCloudUsageCall] = field(default_factory=list)
    priced_attempt_call: ModelCloudUsageCall | None = None
    # OMN-14234 (retry-local / best-of-N). A FREE (free_local) tier is $0 to
    # re-run, so a sub-bar quality result on a free tier retries the SAME tier up
    # to its contract-declared ``max_retries`` budget (routing_tiers.yaml; local=2,
    # so 1 initial + 2 retries = 3 $0 drafts) BEFORE escalating to a paid tier —
    # lifting the non-deterministic local coder's $0 pass-rate (~1/3 single-shot ->
    # ~70% at 3 attempts) instead of paying on the first weak draft.
    # ``local_retry_count`` counts retries already issued on ``local_retry_tier``;
    # both reset when a real tier escalation moves the workflow onto a different
    # tier so each free tier gets its own best-of-N budget. Retry-local NEVER
    # increments ``escalation_count`` (a same-tier retry is not a tier escalation).
    local_retry_count: int = 0
    local_retry_tier: str | None = None
    # OMN-14402 (same-tier backend fallback). A TRANSPORT/inference failure of
    # the selected backend tries a SIBLING backend in the same tier — one that
    # also declares the task_type — before escalating the whole tier to the
    # next (possibly paid/cloud) tier. ``same_tier_failed_backend_refs`` is the
    # set of backend_refs already tried-and-failed on
    # ``same_tier_failed_backend_tier``; both reset when the workflow moves
    # onto a different tier (a real escalation), so each tier's fallback
    # exclusion set is independent — mirrors the local_retry_tier/
    # local_retry_count reset pattern above. Distinct from that OMN-14234 pair:
    # local_retry_* is a same-tier RE-DRAFT on a quality-gate failure (best-of-N
    # on a FREE tier only); this is a same-tier RE-ROUTE to a DIFFERENT backend
    # on a transport/inference failure (any tier). Never increments
    # ``escalation_count`` and emits no escalation event — a same-tier backend
    # swap is not a tier escalation.
    same_tier_failed_backend_refs: tuple[str, ...] = ()
    same_tier_failed_backend_tier: str | None = None
    # OMN-15503: workflow-wide transport-failure memory. The same backend_ref can
    # appear under more than one tier label (the committed cheap_cloud and claude
    # slots both reference cloud-gemini-2-5-flash), so the per-tier sibling set above is
    # insufficient for cross-tier routing. Every retryable inference failure adds
    # its concrete ref here; all later routing intents and next-tier eligibility
    # probes exclude the accumulated set. A renamed/reordered tier can therefore
    # never turn one exhausted quota/failure domain into apparent new capacity.
    transport_failed_backend_refs: tuple[str, ...] = ()
    # OMN-18831: the concrete backends whose answer the quality gate rejected on
    # a rung the workflow then escalated off. A later tier label that declares
    # the same backend serves the same model, so climbing to it re-asks the
    # question just failed at a higher rate; routing intents and next-tier
    # probes exclude the set, kept apart from the transport memory above because
    # a same-tier sibling hop and the local re-draft read that one.
    quality_rejected_backend_refs: tuple[str, ...] = ()
    # OMN-20154: what the provider answered on the attempt in flight, stamped
    # onto that attempt's escalation_history row when it is recorded.
    current_attempt_provider: _AttemptProviderFacts | None = None
    # OMN-19996: the key reference the intent of the attempt in flight carried,
    # bound to the attempt id it was built under. Set where the attempt id is
    # minted, so a later attempt never inherits an earlier attempt's key.
    current_attempt_intent_ref: tuple[UUID, str] | None = None
    # OMN-19996: each attempt id whose response proved a customer key, mapped
    # to that key. Survives a compliance repair's new attempt id; consumed when
    # the rung's escalation_history row is recorded.
    proven_attempt_refs: dict[UUID, str] = field(default_factory=dict)
    # OMN-20154: the quota observation of the latest live-route response, so
    # the escalation decision taken in the same leg sees a refusal the
    # projection has not folded yet.
    current_attempt_observation: ModelProviderQuotaObserved | None = None
    # OMN-18265 (same-route retry on a customer-credentialed route). A
    # customer's chain of responders has exactly ONE member by construction: no
    # house credential may execute customer work (OMN-17082), so the platform
    # ladder is not a lawful successor and ``next_eligible_tier`` returns None
    # for the tenant-overlay tier. When the customer's own route fails
    # TRANSIENTLY, the cheapest available next responder is that same route,
    # retried within the budget its BYOK catalogue row declares.
    # ``customer_route_retry_count`` counts retries already issued on
    # ``customer_route_retry_backend_ref``; both reset if the route ever moves,
    # so one budget cannot be spent across two different backends. Like the two
    # same-tier retries above it NEVER increments ``escalation_count`` and emits
    # no escalation event — retrying one responder is not climbing a ladder.
    customer_route_retry_count: int = 0
    # OMN-28736: why each of the customer's chosen models last gave no answer.
    customer_model_failures: dict[str, EnumChosenModelFailure] = field(
        default_factory=dict
    )
    # OMN-26566: True once a call under the caller's output cut ended
    # ``finish_reason=length`` and the run re-asked with the route's ceiling.
    output_budget_lifted: bool = False
    # OMN-28277: whether the last dispatched call had thinking off, and whether the
    # one thinking-off re-ask of a reply with no answer text has been spent.
    sent_thinking_off: bool = False
    thinking_off_retry: bool = False
    customer_route_retry_backend_ref: str | None = None
    # OMN-14058 (OPERATOR-ACCEPTED INTERIM): resolved ONCE in
    # handle_delegation_request and carried onto every TerminalEmissionInputs
    # for this correlation_id (mirrors the context_pack_hash acceptance-pin
    # pattern above). The durable per-tenant identity design is OMN-14107.
    tenant_id: str | None = None


def _is_house_overlay_route(workflow: DelegationWorkflowState) -> bool:
    """Whether the route the workflow is on is the house tenant's own overlay row.

    OMN-25827. A customer's overlay route has no lawful successor (INV-068); the
    house tenant's row is one rung of the platform chain and has one.
    """
    decision = workflow.routing_decision
    return (
        decision is not None
        and (decision.tier_name or "").strip() == TENANT_OVERLAY_TIER_NAME
        and decision.cost_tier == HOUSE_OVERLAY_COST_TIER
    )


def _routing_prompt(workflow: DelegationWorkflowState) -> str:
    """The prompt every tier and sibling resolution of ``workflow`` routes on.

    One rule for a workflow with no request: it has no prompt to bound, so
    routing it is refused rather than run on an empty prompt that every local
    member's input bound would admit.
    """
    if workflow.request is None:
        raise ValueError(
            f"workflow {workflow.correlation_id} has no request: no prompt to route on"
        )
    return workflow.request.prompt


def _pinned_backend_ref(workflow: DelegationWorkflowState) -> str | None:
    """The backend the caller pinned this run to, or ``None`` (OMN-20844)."""
    if workflow.request is None:
        return None
    backend_id = workflow.request.backend_id
    return backend_id if isinstance(backend_id, str) and backend_id else None


def _escalation_excluded_refs(
    workflow: DelegationWorkflowState, *, rejected_ref: str = ""
) -> frozenset[str]:
    """Backends a next-tier probe or routing intent must not resolve (OMN-18831).

    The transport-failed backends, the backends whose answer the gate already
    rejected on an earlier rung, and ``rejected_ref`` for the rung being left
    now: two tier labels that declare one backend are one failure domain, not
    a second chance.
    """
    refs = {*workflow.transport_failed_backend_refs}
    refs.update(workflow.quality_rejected_backend_refs)
    if rejected_ref:
        refs.add(rejected_ref)
    return frozenset(refs)


class HandlerDelegationWorkflow:
    """Delegation orchestrator with correlation_id-keyed FSM state machine.

    Each delegation request creates a workflow keyed by its correlation_id.
    Events are matched to workflows by correlation_id and processed through
    the FSM. Duplicate or out-of-order events are handled safely.
    """

    _shared_workflows: ClassVar[dict[UUID, DelegationWorkflowState]] = {}

    @classmethod
    def shared_workflows(cls) -> dict[UUID, DelegationWorkflowState]:
        """Return the process-wide fallback workflow dict.

        OMN-14208: the public accessor ``DelegationWorkflowStateProxy`` (in
        ``state_codec.py``) uses to forward to when the state_io ContextVar is
        unset — avoids a cross-module private-attribute reach into
        ``_shared_workflows`` directly.
        """
        return cls._shared_workflows

    # OMN-13476: the escalation/tier decision is owned by a stateless COMPUTE
    # node. The orchestrator resolves the config-dependent inputs (next eligible
    # tier + no-higher-tier reason, which read the routing contract+overlay) and
    # delegates the deterministic verdict to this handler.
    _escalation_decider: ClassVar[HandlerEscalationDecision] = (
        HandlerEscalationDecision()
    )

    def __init__(
        self,
        workflows: MutableMapping[UUID, DelegationWorkflowState] | None = None,
        *,
        quota_reader: ProtocolProviderQuotaReader | None = None,
        named_test_runner: Callable[[ModelNamedTestRunRequest], ModelNamedTestRunResult]
        | None = None,
        completion_bound_seconds: int | None = None,
        named_test_bound_seconds: float | None = None,
    ) -> None:
        # OMN-26043: None derives the bound from the request's own test timeouts.
        self._named_test_bound_seconds = named_test_bound_seconds
        # OMN-22822: an inference response older than this bound is expired, not
        # an answer. None reads ``completion_bound.max_wall_seconds`` from this
        # node's contract on first use, so construction does no I/O.
        self._completion_bound_seconds = completion_bound_seconds
        # OMN-17427: runs the tests a code-class request names against the
        # answer, before its gate intent leaves this node. None takes the
        # sandboxed runner the in-process port uses, so the deployed lane
        # grades code on the same evidence.
        self._named_test_runner: Callable[
            [ModelNamedTestRunRequest], ModelNamedTestRunResult
        ] = HandlerNamedTestRun().counted(named_test_runner)
        # OMN-20154: the escalation decision reads provider quota state from
        # the durable projection (the orchestrator owns the routing-contract
        # I/O). Resolved lazily so construction does no I/O.
        self._quota_reader = quota_reader
        if workflows is not None:
            self._workflows = workflows
        else:
            # OMN-14208: default swaps from the bare ClassVar dict to the
            # process-wide shared ContextVar-backed proxy singleton. Local
            # import: state_codec imports DelegationWorkflowState from this
            # module, so importing the proxy at module scope here would be
            # circular. The proxy transparently forwards every operation to
            # `_shared_workflows` when the state_io ContextVar is unset
            # (tests, standalone, any caller outside the runtime dispatch-seam
            # boundary hook), so this swap is behavior-preserving for every
            # existing caller — it only activates decode/CAS-persist
            # semantics under a live state_io binding. The shared singleton
            # (rather than a fresh instance per handler) is what lets
            # `StateIoCodec.flush` — resolved independently by
            # omnibase_infra's wiring — reach the SAME per-request decoded
            # cache this proxy populates (pair-verify M1); production
            # constructs exactly one HandlerDelegationWorkflow, so this is a
            # no-op there.
            from omnimarket.nodes.node_delegation_orchestrator.state_codec import (
                get_default_proxy,
            )

            self._workflows = get_default_proxy()

    @property
    def workflows(self) -> MutableMapping[UUID, DelegationWorkflowState]:
        """Expose workflows for testing/observability."""
        return self._workflows

    def recorded_run_start(self, correlation_id: UUID) -> tuple[datetime, str] | None:
        """When this delegation began and its task type, for numbering its steps.

        OMN-27474 AC28. None for a correlation this process does not hold.
        """
        workflow = self._workflows.get(correlation_id)
        if workflow is None or workflow.request is None:
            return None
        started_at = datetime.fromtimestamp(workflow.started_at_ns / 1e9, UTC)
        return started_at, str(workflow.request.task_type)

    def recorded_route_candidates(self, correlation_id: UUID) -> tuple[str, ...]:
        """The models this delegation's route chose from, in the route's order.

        OMN-27474 AC39. An own-key route names its key's ordered models
        (``model_candidates``); a route that names none, or a correlation this
        process does not hold, gives none. Never derived from anything else.
        """
        workflow = self._workflows.get(correlation_id)
        if workflow is None:
            return ()
        decision = workflow.routing_decision or workflow.last_served_routing_decision
        if decision is None:
            return ()
        return tuple(decision.model_candidates)

    def recorded_tenant_id(self, correlation_id: UUID) -> str | None:
        """Return the tenant this delegation recorded, for the ENVELOPE stamp.

        OMN-17228. The event envelope ``tenant_id`` is "which tenant this event
        belongs to, recorded at write time" -- the attribution
        ``omnimarket.projection.envelope.envelope_tenant_identity`` reads and the
        only one available to a projection writer for a payload model that
        carries no tenant field of its own. ``ModelQualityGateResult`` is exactly
        such a model (``frozen``, ``extra="forbid"``, no tenant field), so the
        verdict's attribution is the envelope stamp or it does not exist.

        Nothing on the staging chain was writing that stamp. The onex-api
        gateway records the verified tenant in ``payload.tenant_id`` and in
        ``metadata.tags.source_tenant_id`` but sets no envelope-level
        ``tenant_id``, and this orchestrator's dispatchers published their
        envelopes without one, so ``service_dispatch_result_applier`` faithfully
        carried ``None`` (OMN-16831) all the way to the writer, which authored
        the HOUSE tenant onto a row the submitting tenant's reader could never
        see. Measured on deploy-onex-staging run 35063077145.

        CARRIED, NEVER SOURCED. This returns the value
        :func:`_resolve_tenant_id` already resolves for the terminal payloads
        this same FSM emits -- the gateway-verified
        ``ModelDelegationRequest.tenant_id``. It is the identity the delegation
        itself recorded, not a new authority and not a default: an unknown
        correlation and an untenanted delegation both return ``None``, and the
        publish sites keep ``None`` as ``None``.
        """
        workflow = self._workflows.get(correlation_id)
        if workflow is None:
            return None
        return _resolve_tenant_id(workflow)

    def _advance(
        self,
        workflow: DelegationWorkflowState,
        target: EnumDelegationState,
    ) -> ModelFSMStateTransition:
        """Advance ``workflow`` to ``target`` through the typed contract FSM.

        OMN-13477 (W5): the sole state-advance surface. It resolves the declared
        ``(from_state, target)`` edge from the typed, executor-bound
        ``_FSM_SUBCONTRACT`` (the OMN-13474 contract binding) — the same typed
        transition object the canonical core FSM executor consumes — and rejects
        any edge the contract does not declare. This replaces the imperative
        ``_transition`` guard (and its parallel ``_VALID_TRANSITIONS`` set): the
        contract FSM, not hand-maintained handler logic, is now the transition
        authority. Returns the resolved typed transition so callers can assert
        on the contract edge they drove.
        """
        transition = _DECLARED_TRANSITIONS.get((workflow.state, target))
        if transition is None:
            msg = (
                f"Invalid state transition: {workflow.state} -> {target} "
                f"for correlation_id={workflow.correlation_id}"
            )
            raise InvalidStateTransitionError(msg)
        workflow.state = target
        return transition

    def _quota_blocked_refs(self, workflow: DelegationWorkflowState) -> frozenset[str]:
        """Backends the workflow tenant's quota state blocks, this leg included."""
        if self._quota_reader is None:
            self._quota_reader = provider_quota_state.resolve_provider_quota_reader()
        snapshot = read_provider_quota_snapshot(
            self._quota_reader, tenant_id=_resolve_tenant_id(workflow)
        ).with_observation(workflow.current_attempt_observation)
        return quota_blocked_backend_refs(snapshot)

    def _decide_escalation(
        self,
        workflow: DelegationWorkflowState,
        *,
        max_escalation_attempts: int,
        excluded_tiers: frozenset[str],
        error_retryable: bool,
        non_retryable_reason: str,
        task_type: str | None,
        excluded_backend_refs: frozenset[str] = frozenset(),
        cause: EnumEscalationCause | None = None,
    ) -> ModelEscalationDecisionResult:
        """Delegate the escalate-or-terminate verdict to the COMPUTE (OMN-13476).

        OMN-21213: with a ``cause`` and a known ``task_type`` the COMPUTE reads
        the verdict from the class's declared transition lists, the same lists
        the local port's moves are decided by.

        The config-dependent inputs are resolved here — the orchestrator owns the
        routing-contract I/O. ``next_eligible_tier`` /
        ``describe_no_higher_tier_available`` read ``routing_tiers.yaml`` and the
        task-class contract; their plain results are handed to the stateless
        COMPUTE, which applies the deterministic decision precedence. The
        relocation preserves behavior exactly: the COMPUTE checks retryability,
        budget, current-tier identifiability, and ladder exhaustion in the same
        order the inline branches did.

        When ``task_type`` is None (the legacy task-unaware inference-error path)
        the precise no-higher-tier diagnostic cannot be built, so the bare
        ``NO_HIGHER_TIER_REASON_TOKEN`` is used — matching the prior inline
        behavior. The quality-gate path always supplies a ``task_type``.
        """
        next_tier: str | None = None
        no_higher_tier_reason: str | None = None
        # OMN-20844: a caller pin holds for the whole run. The COMPUTE refuses
        # to escalate a pinned run, so no next tier is resolved for one.
        pinned_backend_ref = _pinned_backend_ref(workflow)
        transitions = (
            resolve_task_class_transitions(task_type)
            if cause is not None and task_type is not None
            else None
        )
        if transitions is not None:
            assert cause is not None
            error_retryable = (
                self._escalation_decider.decide_transition(
                    ModelTransitionDecisionRequest(cause=cause, transitions=transitions)
                ).kind
                is EnumTransitionKind.MOVE
            )

        # Only resolve a next tier when the cheap pure preconditions allow it; the
        # COMPUTE re-checks them, but resolving the tier here would be wasted I/O
        # (and, for current_tier_name=None, impossible).
        if (
            pinned_backend_ref is None
            and error_retryable
            and workflow.escalation_count < max_escalation_attempts
            and workflow.current_tier_name is not None
        ):
            # OMN-20154: a backend whose provider quota key is blocked is
            # skipped exactly like one that already failed in this workflow.
            skip_refs = excluded_backend_refs | self._quota_blocked_refs(workflow)
            if _is_house_overlay_route(workflow) and task_type is not None:
                # OMN-25827: ``tenant_overlay`` is not a rung of the platform
                # ladder, so walking on from it finds nothing and the run ended
                # on the one house backend. A failed house route falls back to
                # the ladder's first rung.
                next_tier = first_eligible_tier(
                    task_type,
                    correlation_id=workflow.correlation_id,
                    prompt=_routing_prompt(workflow),
                )
            else:
                next_tier = next_eligible_tier(
                    workflow.current_tier_name,
                    excluded_tiers,
                    task_type=task_type,
                    excluded_backend_refs=skip_refs,
                    correlation_id=workflow.correlation_id,
                    prompt=_routing_prompt(workflow),
                )
            if next_tier is None:
                no_higher_tier_reason = (
                    describe_no_higher_tier_available(
                        workflow.current_tier_name,
                        excluded_tiers,
                        task_type=task_type,
                        excluded_backend_refs=skip_refs,
                        correlation_id=workflow.correlation_id,
                    )
                    if task_type is not None
                    else NO_HIGHER_TIER_REASON_TOKEN
                )

        return self._escalation_decider.handle(
            ModelEscalationDecisionRequest(
                escalation_count=workflow.escalation_count,
                max_escalation_attempts=max_escalation_attempts,
                current_tier_name=workflow.current_tier_name,
                error_retryable=error_retryable,
                next_tier_name=next_tier,
                non_retryable_reason=non_retryable_reason,
                no_higher_tier_reason=no_higher_tier_reason,
                pinned_backend_ref=pinned_backend_ref,
                cause=cause if transitions is not None else None,
                transitions=transitions,
            )
        )

    def handle_delegation_request(
        self,
        request: ModelDelegationRequest,
    ) -> list[BaseModel]:
        """Handle incoming delegation request. Returns intents to emit.

        Creates a new workflow for this correlation_id or rejects duplicates.
        Emits an intent to the routing reducer.
        """
        cid = request.correlation_id

        if cid in self._workflows:
            workflow = self._workflows[cid]
            if (
                workflow.state == EnumDelegationState.RECEIVED
                and workflow.routing_decision is None
                and not workflow.routing_intent_replayed
            ):
                # OMN-22822: a replay that reaches a run still waiting for its
                # routing intent after the request's deadline is not a new ask.
                elapsed_seconds = _seconds_since(request.emitted_at)
                if elapsed_seconds > self._completion_bound():
                    return self._expire_late_request(request, elapsed_seconds, workflow)
                workflow.routing_intent_replayed = True
                routing_request = workflow.request or request
                if not routing_request.tenant_id and workflow.tenant_id:
                    routing_request = routing_request.model_copy(
                        update={"tenant_id": workflow.tenant_id}
                    )
                return [ModelRoutingIntent(payload=routing_request)]
            return []

        # OMN-22822: a request delivered after its deadline (a dead-letter
        # replay, a consumer catching up) opens no run and no provider attempt:
        # the caller stopped waiting at the bound. It is recorded as expired and
        # closed FAILED before any contract is read or routing intent built.
        elapsed_seconds = _seconds_since(request.emitted_at)
        if elapsed_seconds > self._completion_bound():
            return self._expire_late_request(request, elapsed_seconds, None)

        try:
            effective_response_contract = (
                request.response_contract
                if request.response_contract is not None
                else resolve_task_class_response_contract(request.task_type)
            )
            (
                effective_deliverable_contract,
                response_contract_sha256,
                response_contract_output_shape,
                response_contract_instruction,
            ) = _response_contract_metadata(
                request.task_type, effective_response_contract
            )
        except OSError as exc:
            # An ingress read can fail before a workflow exists. On the live
            # text route EMFILE escaped here, leaving the outer waiter to expire
            # even though no provider had been called. Build its failure without
            # reading the unavailable contract again; programming errors still
            # propagate. The failed state also makes a redelivery a no-op.
            return self._contract_read_failed(request, exc)
        workflow = DelegationWorkflowState(
            correlation_id=cid,
            request=request,
            effective_response_contract=effective_response_contract,
            effective_deliverable_contract=effective_deliverable_contract,
            response_contract_sha256=response_contract_sha256,
            response_contract_output_shape=response_contract_output_shape,
            response_contract_instruction=response_contract_instruction,
            # OMN-13644: pin the context-pack hash from acceptance so every
            # terminal carries it regardless of later escalation / request loss.
            context_pack_hash=_context_pack_hash_for_event(request),
            # OMN-14058 (OPERATOR-ACCEPTED INTERIM): pin the tenant identity
            # from acceptance for the same reason — an explicit request-level
            # tenant_id wins; otherwise fall back to the single ONEX_TENANT_ID
            # read for this process (no tenant identity otherwise exists
            # anywhere in the delegation chain). Durable design: OMN-14107.
            tenant_id=request.tenant_id or (get_settings().onex_tenant_id or None),
        )
        self._register_workflow(workflow)

        routing_request = request
        if not request.tenant_id and workflow.tenant_id:
            routing_request = request.model_copy(
                update={"tenant_id": workflow.tenant_id}
            )
        return [ModelRoutingIntent(payload=routing_request)]

    def _register_workflow(self, workflow: DelegationWorkflowState) -> None:
        """Record ``workflow`` in the injected workflow mapping under its correlation id.

        The mapping is the handler's collaborator (the constructor's ``workflows``,
        the process-wide ContextVar-backed proxy by default); the handler holds no
        workflow state of its own.
        """
        self._workflows[workflow.correlation_id] = workflow

    def _contract_read_failed(
        self, request: ModelDelegationRequest, error: OSError
    ) -> list[BaseModel]:
        workflow = DelegationWorkflowState(
            correlation_id=request.correlation_id,
            request=request,
            tenant_id=request.tenant_id or (get_settings().onex_tenant_id or None),
            context_pack_hash=_context_pack_hash_for_event(request),
        )
        self._register_workflow(workflow)
        self._advance(workflow, EnumDelegationState.FAILED)
        # Only the exception class and errno cross this boundary, never a path
        # or the arbitrary contents of an OS error message.
        reason = (
            "delegation_contract_unavailable: ingress contract read failed "
            f"({type(error).__name__}, errno={error.errno}); no provider was called"
        )
        _logger.error("%s correlation_id=%s", reason, request.correlation_id)
        return self._emit_terminal(
            TerminalEmissionInputs(
                completed=False,
                correlation_id=request.correlation_id,
                task_type=request.task_type,
                model_used="none",
                endpoint_url="none",
                content="",
                quality_passed=False,
                quality_score=None,
                operational_outcome=EnumDelegationOperationalOutcome.BOUNDARY_FAILURE,
                content_verdict=EnumDelegationContentVerdict.NOT_APPLICABLE,
                latency_ms=max(
                    0, (time.time_ns() - workflow.started_at_ns) // 1_000_000
                ),
                prompt_tokens=0,
                completion_tokens=0,
                total_tokens=0,
                fallback_to_claude=False,
                failure_reason=reason,
                tokens_to_compliance=0,
                compliance_attempts=1,
                cost_tier_name="",
                premium_counterfactual=None,
                escalation_count=0,
                escalation_history=(),
                terminal_failure_reason="delegation_contract_unavailable",
                routing_tiers_hash=None,
                escalation_config_hash=None,
                attempts_count=0,
                model_name="none",
                session_id=None,
                tenant_id=workflow.tenant_id,
                quality_gates_checked=[],
                quality_gates_failed=[],
                llm_call_id="",
                context_pack_hash=workflow.context_pack_hash,
                provenance=request.provenance,
                route=workflow.inference_route,
                provider=workflow.inference_provider,
                credential_source=workflow.inference_credential_source,
                backend_ref=None,
                pricing_manifest_version=None,
                unrouted_reason=EnumDelegationUnroutedReason.ROUTING_CONFIGURATION_INVALID,
            )
        )

    def reject_invalid_request(
        self,
        *,
        correlation_id: UUID,
        task_type: str,
        tenant_id: str | None,
        detail: str,
    ) -> list[BaseModel]:
        """Answer a request the wire model refused with a typed FAILED terminal (OMN-26043).

        A request whose task class the contract does not declare, or whose payload
        fails the wire model, opens no run and calls no provider. It used to end
        with no output event, so the gateway row stayed ``published`` for good.
        The terminal names the refusal as ``<Class>: <CODE>`` (the grammar the
        gateway terminal writer splits into the typed failure class and code).
        ``detail`` is a one-line, value-free summary of the validation error.
        """
        reason = f"delegation request refused before routing ({detail}); no provider was called"
        _logger.warning("%s correlation_id=%s", reason, correlation_id)
        return self._emit_terminal(
            TerminalEmissionInputs(
                completed=False,
                correlation_id=correlation_id,
                task_type=task_type,
                model_used="none",
                endpoint_url="none",
                content="",
                quality_passed=False,
                quality_score=None,
                operational_outcome=EnumDelegationOperationalOutcome.BOUNDARY_FAILURE,
                content_verdict=EnumDelegationContentVerdict.NOT_APPLICABLE,
                latency_ms=0,
                prompt_tokens=0,
                completion_tokens=0,
                total_tokens=0,
                fallback_to_claude=False,
                failure_reason=reason,
                tokens_to_compliance=0,
                compliance_attempts=1,
                cost_tier_name="",
                premium_counterfactual=None,
                escalation_count=0,
                escalation_history=(),
                terminal_failure_reason=INVALID_REQUEST_FAILURE_REASON,
                routing_tiers_hash=None,
                escalation_config_hash=None,
                attempts_count=0,
                model_name="none",
                session_id=None,
                tenant_id=tenant_id,
                quality_gates_checked=[],
                quality_gates_failed=[],
                llm_call_id="",
                context_pack_hash="",
                provenance=None,
                route=None,
                provider=None,
                credential_source=None,
                backend_ref=None,
                pricing_manifest_version=None,
                unrouted_reason=EnumDelegationUnroutedReason.ROUTING_CONFIGURATION_INVALID,
            )
        )

    def handle_invocation_command(
        self,
        command: ModelInvocationCommand,
    ) -> list[ModelInvocationCommand]:
        """Handle typed invocation command from the routing reducer."""
        workflow = self._workflows.get(command.correlation_id)
        if workflow is None:
            return []
        if workflow.state != EnumDelegationState.RECEIVED:
            return []

        self._advance(workflow, EnumDelegationState.ROUTED)
        workflow.invocation_command = command
        return [command]

    def handle_routing_decision(
        self,
        decision: ModelRoutingDecision,
    ) -> list[BaseModel]:
        """Handle routing decision from the routing reducer.

        Transitions RECEIVED -> ROUTED, then emits intent to LLM inference.
        This is attempt #1 of the compliance loop (OMN-10794).
        """
        cid = decision.correlation_id
        workflow = self._workflows.get(cid)
        if workflow is None:
            _logger.warning(
                "Ignoring routing decision without active delegation workflow "
                "(correlation_id=%s)",
                cid,
            )
            return []

        # OMN-18925: every first attempt, escalation and retry passes here, so
        # this is where a rung past the request's time limit is refused.
        if (
            workflow.state in (EnumDelegationState.RECEIVED, EnumDelegationState.ROUTED)
            and not workflow.inference_intent_in_flight
            and workflow.inference_content is None
            and _request_time_passed(workflow.request)
        ):
            return self._close_request_time_passed(workflow)

        if workflow.state == EnumDelegationState.RECEIVED:
            self._advance(workflow, EnumDelegationState.ROUTED)
            workflow.routing_decision = decision
            workflow.current_tier_name = decision.tier_name or None
            workflow.compliance_attempts = 1
            # OMN-17802: pin the pricing manifest AT the route boundary. This is
            # the moment the run acquires a priced route, and it is the only
            # moment at which "the manifest that priced this run" is knowable
            # without re-reading whatever is current later.
            workflow.pricing_manifest_version = get_manifest_version_int()
        elif (
            workflow.state == EnumDelegationState.ROUTED
            and workflow.routing_decision is None
        ):
            # Re-route re-entry with a new routing decision: either an escalation
            # (ESCALATING -> ROUTED, a higher tier) or an OMN-14234 retry-local
            # (GATE_EVALUATED -> ROUTED, the SAME free tier). Both reset
            # routing_decision to None before emitting the re-route intent, so this
            # branch handles them identically.
            workflow.routing_decision = decision
            workflow.current_tier_name = decision.tier_name or None
            workflow.compliance_attempts += 1
            # OMN-17802: a re-route is a NEW route, so it re-pins. The terminal
            # must name the manifest that priced the attempt it reports, which
            # on an escalated run is the last route accepted, not the first.
            workflow.pricing_manifest_version = get_manifest_version_int()
        elif (
            workflow.state == EnumDelegationState.ROUTED
            and workflow.routing_decision is not None
            and workflow.inference_content is None
        ):
            if workflow.inference_intent_in_flight:
                return []
        else:
            return []

        if workflow.inference_intent_in_flight:
            return []

        workflow.inference_intent_in_flight = True
        # OMN-15542: every routing decision the orchestrator acts on — the initial
        # dispatch AND the escalation / retry-local / sibling-retry re-entry — opens
        # a NEW inference attempt. Minting the identity here (immediately after the
        # in-flight dedup guard, so a deduped duplicate decision cannot rotate it)
        # is what makes the previous attempt's late response identifiable as stale.
        workflow.inference_attempt_ordinal += 1
        workflow.current_inference_attempt_id = uuid5(
            workflow.correlation_id,
            f"inference-attempt:{workflow.inference_attempt_ordinal}",
        )
        _bind_attempt_intent_ref(workflow, decision.api_key_ref)

        assert workflow.request is not None
        temperature = _resolve_call_temperature(
            request_temperature=workflow.request.temperature,
            model=decision.selected_model,
            task_type=workflow.request.task_type,
        )
        request_system_prompt = (
            workflow.request.system_prompt
            if workflow.request.system_prompt is not None
            else decision.system_prompt
        )
        system_prompt, prompt, provider_request_options = apply_inference_protocol(
            system_prompt=compose_system_prompt_with_response_contract_instruction(
                system_prompt=request_system_prompt,
                instruction=workflow.response_contract_instruction,
            ),
            prompt=_outbound_user_prompt(workflow, decision, workflow.request.prompt),
            model=decision.selected_model,
            task_type=workflow.request.task_type,
        )
        provider_request_options, prompt = _apply_attempt_thinking_settings(
            workflow,
            provider_request_options,
            prompt,
            decision.selected_model,
            decision.selected_backend_ref,
        )
        return [
            _build_model_inference_intent(
                base_url=decision.endpoint_url,
                model=decision.selected_model,
                system_prompt=system_prompt,
                prompt=prompt,
                # OMN-13345: post the contract-declared per-backend output
                # ceiling from the routing decision (cloud-glm: 65536), NOT the
                # delegation request's max_tokens. This is the initial dispatch
                # AND the escalation re-entry (ESCALATING -> ROUTED with a fresh
                # decision) — the very path the live prober exercised. The
                # request value is the 8192
                # request default when unset and truncates cloud
                # GLM (finish_reason=length). Same defect class as
                # OMN-13342/#1282 (generation path).
                max_tokens=_provider_max_tokens(
                    workflow.request.max_tokens,
                    decision.max_tokens,
                    budget_lifted=workflow.output_budget_lifted,
                ),
                temperature=temperature,
                timeout_seconds=_inference_timeout_seconds(workflow),
                correlation_id=cid,
                inference_attempt_id=workflow.current_inference_attempt_id,
                api_key_ref=decision.api_key_ref,
                extra_headers=decision.extra_headers,
                provider_request_options=provider_request_options,
                response_format=workflow.request.response_format,
                response_contract_sha256=workflow.response_contract_sha256,
                response_contract_output_shape=workflow.response_contract_output_shape,
                response_contract_instruction=workflow.response_contract_instruction,
                # OMN-14280: stamp the workflow tenant onto the initial/escalation
                # inference intent (slice-1 precedence via _resolve_tenant_id).
                tenant_id=_resolve_tenant_id(workflow),
                # OMN-18196: declare the route this dispatch is going to, so the
                # effect can echo back what it actually called.
                route=decision.route,
                provider=decision.provider,
                # OMN-18201: declare what this route must be authenticated with,
                # derived from the decision rather than from the reference alone
                # -- see expected_credential_source_for.
                expected_credential_source=expected_credential_source_for(decision),
                task_type=workflow.request.task_type,
            )
        ]

    def _close_request_time_passed(
        self,
        workflow: DelegationWorkflowState,
    ) -> list[BaseModel]:
        """Close a run whose request time limit passed before the next rung (OMN-18925).

        No provider is called. The terminal reports the last call that did run,
        if any: with one the outcome is a timeout, with none it is a boundary
        failure, as the terminal contract allows a zero-attempt run no other.
        """
        assert workflow.request is not None
        limit = workflow.request.requested_timeout_seconds
        attempts = workflow.compliance_attempts
        _logger.warning(
            "OMN-18925: request time limit passed, no further model tried: "
            "correlation_id=%s limit_seconds=%s attempts=%d",
            workflow.correlation_id,
            limit,
            attempts,
        )
        return self._close_without_further_attempt(
            workflow,
            reason=(
                f"the request time limit of {limit}s passed before the next model "
                f"could be tried; {attempts} attempt(s) ran and no further one "
                f"was started."
            ),
            outcome=(
                EnumDelegationOperationalOutcome.TIMEOUT
                if attempts
                else EnumDelegationOperationalOutcome.BOUNDARY_FAILURE
            ),
            terminal_failure_reason=(
                None if attempts else "delegation_request_time_passed"
            ),
            terminal_failure_cause=(
                EnumDelegationTerminalFailureCause.TIMEOUT if attempts else None
            ),
        )

    def handle_cancel_request(
        self,
        cancel: ModelDelegationCancelRequest,
    ) -> list[BaseModel]:
        """Close a run its caller stopped (OMN-28711).

        The run goes to FAILED, so a routing decision, inference response or gate
        result that arrives later finds it terminal and starts nothing. A run this
        orchestrator does not hold, one already terminal, and a request from a
        different tenant than the run's are each a no-op.
        """
        workflow = self._workflows.get(cancel.correlation_id)
        if workflow is None or workflow.request is None:
            _logger.warning(
                "metric_name=delegation_cancel_unmatched correlation_id=%s",
                cancel.correlation_id,
            )
            return []
        if workflow.state in _TERMINAL_STATES:
            return []
        if (
            cancel.tenant_id
            and workflow.tenant_id
            and cancel.tenant_id != workflow.tenant_id
        ):
            _logger.error(
                "metric_name=delegation_cancel_tenant_mismatch correlation_id=%s",
                cancel.correlation_id,
            )
            return []
        attempts = workflow.compliance_attempts
        _logger.info(
            "OMN-28711: delegation cancelled by its caller: correlation_id=%s "
            "attempts=%d",
            workflow.correlation_id,
            attempts,
        )
        return self._close_without_further_attempt(
            workflow,
            reason=(
                f"delegation cancelled by the caller; {attempts} attempt(s) "
                f"finished and no further one was started."
            ),
            outcome=(
                EnumDelegationOperationalOutcome.CANCELLED
                if attempts
                else EnumDelegationOperationalOutcome.BOUNDARY_FAILURE
            ),
            terminal_failure_reason="delegation_cancelled",
            terminal_failure_cause=None,
        )

    def _close_without_further_attempt(
        self,
        workflow: DelegationWorkflowState,
        *,
        reason: str,
        outcome: EnumDelegationOperationalOutcome,
        terminal_failure_reason: str | None,
        terminal_failure_cause: EnumDelegationTerminalFailureCause | None,
    ) -> list[BaseModel]:
        """Fail a run now, calling no provider; report the last call that ran."""
        assert workflow.request is not None
        request = workflow.request
        attempts = workflow.compliance_attempts
        last_served = workflow.last_served_attempt
        last_route = workflow.last_served_routing_decision
        model_used, endpoint_url = "none", "none"
        prompt_tokens, completion_tokens = 0, 0
        cost_tier_name, backend_ref = "", None
        prior_cost_usd = workflow.cumulative_attempt_cost_usd
        prior_prompt_tokens = workflow.cumulative_attempt_prompt_tokens
        prior_completion_tokens = workflow.cumulative_attempt_completion_tokens
        last_tried = (
            workflow.escalation_history[-1] if workflow.escalation_history else None
        )
        if last_tried is not None and (
            last_served is None or last_tried.model_used != last_served.model_used
        ):
            # A later call served nothing: it is named, with no usage of its
            # own, and the earlier usage stays banked (OMN-18925).
            tried_route = workflow.last_tried_routing_decision
            model_used = last_tried.model_used
            endpoint_url = tried_route.endpoint_url if tried_route else "none"
            cost_tier_name = last_tried.tier_name
            backend_ref = last_tried.backend_ref
        elif last_served is not None:
            # Its usage is already banked; report it once, as the current usage.
            model_used = last_served.model_used
            endpoint_url = last_route.endpoint_url if last_route else "none"
            prompt_tokens = last_served.prompt_tokens
            completion_tokens = last_served.completion_tokens
            cost_tier_name = last_served.tier_name
            backend_ref = last_served.backend_ref
            prior_cost_usd -= last_served.cost_usd
            prior_prompt_tokens -= prompt_tokens
            prior_completion_tokens -= completion_tokens
        content, history_dicts = _terminal_response_fields(workflow, "")
        terminal_inputs = TerminalEmissionInputs(
            completed=False,
            correlation_id=workflow.correlation_id,
            task_type=request.task_type,
            model_used=model_used,
            endpoint_url=endpoint_url,
            content=content,
            quality_passed=False,
            quality_score=None,
            operational_outcome=outcome,
            content_verdict=EnumDelegationContentVerdict.NOT_APPLICABLE,
            latency_ms=(time.time_ns() - workflow.started_at_ns) // 1_000_000,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=prompt_tokens + completion_tokens,
            fallback_to_claude=False,
            failure_reason=reason,
            tokens_to_compliance=workflow.accumulated_tokens,
            compliance_attempts=attempts or 1,
            cost_tier_name=cost_tier_name,
            premium_counterfactual=None,
            escalation_count=workflow.escalation_count,
            escalation_history=history_dicts,
            terminal_failure_reason=terminal_failure_reason,
            terminal_failure_cause=terminal_failure_cause,
            routing_tiers_hash=None,
            escalation_config_hash=None,
            attempts_count=attempts,
            model_name=model_used,
            session_id=None,
            tenant_id=_resolve_tenant_id(workflow),
            quality_gates_checked=[],
            quality_gates_failed=[],
            llm_call_id="",
            context_pack_hash=workflow.context_pack_hash,
            provenance=request.provenance,
            route=workflow.inference_route,
            provider=workflow.inference_provider,
            credential_source=workflow.inference_credential_source,
            prior_attempt_cost_usd=prior_cost_usd,
            prior_attempt_prompt_tokens=prior_prompt_tokens,
            prior_attempt_completion_tokens=prior_completion_tokens,
            backend_ref=backend_ref,
            pricing_manifest_version=(
                workflow.pricing_manifest_version if backend_ref else None
            ),
        )
        self._advance(workflow, EnumDelegationState.FAILED)
        return self._emit_terminal(terminal_inputs)

    def handle_boundary_failure_terminal(
        self,
        terminal: ModelBoundaryFailureTerminal,
    ) -> list[BaseModel]:
        """Terminalize a workflow whose leg died at its consume boundary.

        OMN-17397 (routing leg) and OMN-17445 (inference and quality-gate legs).
        OMN-16812 made ``omnibase_infra``'s auto-wired consume boundary answer a
        handler failure it is about to ACK: it publishes a correlation-exact
        :class:`ModelBoundaryFailureTerminal` onto the failing contract's own
        declared failure terminal. Until OMN-17397 that topic had a publisher
        and no subscriber anywhere in the platform, and until OMN-17445 only ONE
        of the three legs declared such a topic at all — the emitter's
        ``len(failure_terminal_topics) != 1`` gate resolved zero for the other
        two, so it was inert for them.

        Either way the symptom is one symptom: the record is DLQ'd safely, this
        FSM stays parked in whatever state it was waiting in,
        ``delegation-failed.v1`` is never published, and ``onex-api``'s
        ``workflow_terminal_consumer`` — the sole writer of
        ``gateway_workflows.status`` — never fires. Live on staging (run
        ``33443670050``, correlation ``e317122c-…``): a
        ``ProtocolConfigurationError`` / ``ONEX_CORE_041_INVALID_CONFIGURATION``
        was known one second after submission, and thirty minutes later the row
        still read ``status=published, completed_at=NULL``.

        The DLQ routing is unchanged and still owns the RECORD. This owns the
        CALLER, and the two are not alternatives: the boundary parks the message
        so it can be replayed, and this closes the workflow so nobody waits on a
        replay that may never happen.

        **One method for all three legs, deliberately.** They carry the same
        payload class, so ``_PER_STEP_DISPATCH`` resolves them here together; a
        per-leg copy of the refusals below would be free to disagree with its
        siblings about what "already answered" means, and a double terminal for
        one correlation is made of exactly that disagreement. What differs per
        leg — which states the workflow is genuinely waiting in, and whether an
        inference result is in hand — is declared once in
        :data:`_BOUNDARY_FAILURE_LEGS` and looked up by ``origin_topic``, the
        boundary-stamped address no caller can forge.

        **Idempotent by correlation id, in four explicit refusals**, because a
        double terminal would double-write the delegation projection and
        re-close an already-closed gateway row:

        1. *No workflow* — this orchestrator never accepted the correlation (or
           already dropped it). Minting a terminal would fabricate a delegation
           row for a workflow that does not exist here.
        2. *Already terminal* — Kafka is at-least-once and the boundary's own
           DLQ leg can redeliver. The second delivery is a no-op.
        3. *Unrecognized leg* — the terminal names an ``origin_topic`` this
           orchestrator does not dispatch to, so there is no model of what the
           workflow would have been waiting on. Closing a caller's row on the
           strength of an unknown topic string is a guess; refusing is not.
        4. *Not awaiting THIS leg* — the workflow is not in a state where this
           leg's answer is outstanding (a routing failure once a decision is
           live, an inference failure before one is, a gate failure before a
           response was folded). Such a terminal is stale or misordered, and
           acting on it would race the live path into a second terminal.

        Refusals (1), (3) and (4) are logged, never silent: a terminal that
        reaches this handler and produces nothing is exactly the shape that must
        stay visible if it ever starts happening.
        """
        cid = terminal.correlation_id
        workflow = self._workflows.get(cid)
        if workflow is None:
            _logger.warning(
                "metric_name=boundary_failure_terminal_unmatched correlation_id=%s "
                "failure_class=%s origin_topic=%s",
                cid,
                terminal.failure_class,
                terminal.origin_topic,
            )
            return []

        if workflow.state in _TERMINAL_STATES:
            # Redelivery of a terminal already acted on. Silent by design: the
            # first delivery emitted the terminal and is the record of it.
            return []

        leg = _BOUNDARY_FAILURE_LEGS.get(terminal.origin_topic)
        if leg is None:
            _logger.error(
                "metric_name=boundary_failure_terminal_unknown_leg "
                "correlation_id=%s state=%s failure_class=%s origin_topic=%s",
                cid,
                workflow.state.value,
                terminal.failure_class,
                terminal.origin_topic,
            )
            return []

        awaiting_this_leg = (
            workflow.state in leg.awaiting_states
            and (workflow.routing_decision is not None) == leg.routing_decision_present
        )
        if not awaiting_this_leg:
            _logger.error(
                "metric_name=boundary_failure_terminal_out_of_order "
                "correlation_id=%s state=%s failure_class=%s origin_topic=%s "
                "waiting_for=%s",
                cid,
                workflow.state.value,
                terminal.failure_class,
                terminal.origin_topic,
                leg.waiting_for,
            )
            return []

        # OMN-14208: wall-clock epoch subtraction — see started_at_ns docstring.
        elapsed_ms = (time.time_ns() - workflow.started_at_ns) // 1_000_000
        model_used, endpoint_url, content = self._terminal_failed_fields(workflow)
        content, history_dicts = _terminal_response_fields(workflow, content)
        prompt_tokens = (
            workflow.inference_prompt_tokens if leg.reports_recorded_inference else 0
        )
        completion_tokens = (
            workflow.inference_completion_tokens
            if leg.reports_recorded_inference
            else 0
        )
        cost_tier_name = workflow.current_tier_name or ""
        prior_cost_usd = workflow.cumulative_attempt_cost_usd
        prior_prompt_tokens = workflow.cumulative_attempt_prompt_tokens
        prior_completion_tokens = workflow.cumulative_attempt_completion_tokens
        # A later routing/inference boundary failure produced no current usage.
        # Report the last real call, including free-tier calls, without pricing
        # its already-banked usage twice. Gate failures keep nonzero current usage.
        last_served = workflow.last_served_attempt
        last_route = workflow.last_served_routing_decision
        reuse_last_served = (
            not leg.reports_recorded_inference or prompt_tokens + completion_tokens == 0
        )
        if reuse_last_served and last_served is not None:
            model_used = last_served.model_used
            endpoint_url = last_route.endpoint_url if last_route is not None else "none"
            prompt_tokens = last_served.prompt_tokens
            completion_tokens = last_served.completion_tokens
            cost_tier_name = last_served.tier_name
            prior_cost_usd -= last_served.cost_usd
            prior_prompt_tokens -= prompt_tokens
            prior_completion_tokens -= completion_tokens
        total_tokens = prompt_tokens + completion_tokens
        # The boundary already sanitized this string
        # (``util_error_sanitization.sanitize_error_message``) before publishing
        # it, and it is the ONLY place the originating class and ONEX code
        # survive — ``MessageDispatchEngine.dispatch`` flattened the real
        # exception into text long before the boundary saw it. Carrying it
        # verbatim is what makes the caller's answer the configuration error
        # instead of ``dispatch_timeout``.
        failure_reason = terminal.failure_reason
        # OMN-15808: a routing request that follows a graded attempt exists only
        # because the gate refused it, so the reason also names the checks that
        # attempt failed. This terminal shape has no quality-rule field.
        if not leg.routing_decision_present and workflow.gate_result is not None:
            names = failed_check_names(
                rule_evaluations=workflow.gate_result.rule_evaluations,
                failure_reasons=workflow.gate_result.failure_reasons,
            )
            if names:
                failure_reason = f"{failure_reason}; failed_checks={','.join(names)}"
        # ``terminal_failure_reason`` is the MACHINE-readable half the
        # projections group on, so it carries the class (+ ONEX code when the
        # boundary recovered one) without the free-text tail.
        refusal_code = (
            None
            if leg.routing_decision_present or workflow.compliance_attempts
            else _routing_refusal_code(terminal)
        )
        failure_code = refusal_code or terminal.failure_code
        terminal_failure_reason = (
            f"{terminal.failure_class}: {failure_code}"
            if failure_code is not None
            else terminal.failure_class
        )
        attempts_count = 0 if refusal_code else workflow.compliance_attempts or 1

        # OMN-17802. A routing-leg boundary failure is the one path on which
        # this orchestrator KNOWS routing produced no decision, so it is the one
        # real producer of an unrouted terminal. The reason is
        # ``routing_configuration_invalid``: the routing leg did not yield a
        # usable decision, and the live incident this handler was written for
        # was exactly a ProtocolConfigurationError /
        # ONEX_CORE_041_INVALID_CONFIGURATION. The other two closed members name
        # facts the boundary does not report -- that the eligible set was
        # exhausted, or that a policy refused -- so claiming either would be an
        # inference the terminal cannot support.
        if leg.routing_decision_present:
            routed_backend_ref, routed_manifest_version = _route_identity(workflow)
            if reuse_last_served and last_served is not None:
                routed_backend_ref = last_served.backend_ref
            unrouted_reason = None
        else:
            routed_backend_ref, routed_manifest_version = (None, None)
            unrouted_reason = EnumDelegationUnroutedReason.ROUTING_CONFIGURATION_INVALID

        terminal_inputs = TerminalEmissionInputs(
            completed=False,
            correlation_id=cid,
            # The DTO requires a non-null task_type. A workflow whose request
            # did not survive a state decode still has to produce a terminal —
            # refusing to emit here would be this ticket's own defect — so the
            # gap is named in the field rather than blocking the answer.
            task_type=(
                workflow.request.task_type
                if workflow.request is not None
                else "unknown"
            ),
            model_used=model_used,
            endpoint_url=endpoint_url,
            content=content,
            quality_passed=False,
            # OMN-18928 (K1): a boundary failure produced no graded response.
            quality_score=None,
            operational_outcome=EnumDelegationOperationalOutcome.BOUNDARY_FAILURE,
            content_verdict=EnumDelegationContentVerdict.NOT_APPLICABLE,
            latency_ms=elapsed_ms,
            # OMN-17445: what this leg's failure means about tokens, declared
            # per leg rather than assumed. A routing- or inference-leg failure
            # means the CURRENT attempt returned nothing, so zero is the
            # measured truth for that attempt. When an earlier call served
            # tokens, the last-served snapshot above reports it separately from
            # the remaining banked usage. Gate failures use the current response.
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
            fallback_to_claude=False,
            failure_reason=failure_reason,
            tokens_to_compliance=0,
            compliance_attempts=workflow.compliance_attempts or 1,
            cost_tier_name=cost_tier_name,
            prior_attempt_cost_usd=prior_cost_usd,
            prior_attempt_prompt_tokens=prior_prompt_tokens,
            prior_attempt_completion_tokens=prior_completion_tokens,
            premium_counterfactual=None,
            escalation_count=workflow.escalation_count,
            # Serialized the same way every other terminal site serializes it —
            # the audit copy of the tiers already attempted, which a failure on
            # a RE-ROUTE still has to carry.
            escalation_history=history_dicts,
            terminal_failure_reason=terminal_failure_reason,
            terminal_failure_cause=_boundary_failure_cause(terminal),
            routing_tiers_hash=None,
            escalation_config_hash=None,
            attempts_count=attempts_count,
            model_name=model_used,
            session_id=None,
            tenant_id=_resolve_tenant_id(workflow),
            quality_gates_checked=[],
            quality_gates_failed=[],
            # OMN-17445: the upstream call id belongs to the terminal only when
            # a response was actually folded — the gate leg. On the routing and
            # inference legs the current attempt has no returned call id.
            llm_call_id=(
                workflow.inference_llm_call_id if leg.reports_recorded_inference else ""
            ),
            provider_generation_id=(
                _provider_generation_id(workflow.inference_llm_call_id)
                if leg.reports_recorded_inference
                else None
            ),
            context_pack_hash=workflow.context_pack_hash,
            provenance=(
                workflow.request.provenance if workflow.request is not None else None
            ),
            # OMN-28794: the record rides this terminal only beside content
            # from the same reply. Every way out -- this boundary terminal and
            # the ordinary terminal below -- asks the ONE handler for that
            # rule, so a retained draft (content from an earlier reply while
            # the latest reply yielded no deliverable) pairs with no record,
            # and a reply that never folded leaves the evidence None it was.
            response_contract_evidence=TERMINAL_EVIDENCE.handle(
                content=content,
                inference_content=workflow.inference_content,
                evidence=workflow.response_contract_evidence,
            ),
            # OMN-18223: whatever the workflow already knows about the call that
            # ran. A boundary failure on a LATER leg (the gate) follows an
            # inference that did resolve a credential, and that run's terminal
            # should say so. These fields are only ever set from an effect
            # response, so a leg that never ran one leaves them None and the
            # terminal claims nothing — the pre-existing behaviour, unchanged.
            route=workflow.inference_route,
            provider=workflow.inference_provider,
            credential_source=_boundary_failure_credential_source(
                workflow, terminal, routing_leg=not leg.routing_decision_present
            ),
            # OMN-17802: the leg declares whether a decision was in hand, and
            # that declaration -- not a guess from the failure text -- is what
            # names this run's routing disposition. On the ROUTING leg the FSM
            # was waiting for a decision that never came, so no backend was ever
            # selected and the terminal is unrouted. The other two legs failed
            # AFTER a decision was live, so they carry the route's identity.
            backend_ref=routed_backend_ref,
            pricing_manifest_version=routed_manifest_version,
            unrouted_reason=unrouted_reason,
        )
        self._advance(workflow, EnumDelegationState.FAILED)
        _logger.error(
            "metric_name=boundary_failure_terminalized correlation_id=%s "
            "failure_class=%s failure_code=%s retryable=%s origin_topic=%s "
            "waiting_for=%s",
            cid,
            terminal.failure_class,
            terminal.failure_code,
            terminal.retryable,
            terminal.origin_topic,
            leg.waiting_for,
        )
        return self._emit_terminal(terminal_inputs)

    def _completion_bound(self) -> int:
        if self._completion_bound_seconds is None:
            self._completion_bound_seconds = (
                read_declared_completion_bound().max_wall_seconds
            )
        return self._completion_bound_seconds

    def handle_inference_response(
        self,
        response: ModelInferenceResponseData,
    ) -> list[BaseModel]:
        """Handle an LLM inference response and observe the provider call.

        OMN-20154: every response from a metered provider on the live route is
        one provider call, observed as a ``ModelProviderQuotaObserved`` event
        returned beside the workflow's own events (the runtime publishes it on
        the contract topic; the ``provider_quota_state`` projection folds it).
        The provider facts are recorded first so the attempt row this response
        produces carries them.
        """
        # A provider may return no text without an error field. Classify the
        # raw response before extraction: withholding a nonempty deliverable
        # is a content rejection, but absent output has nothing to grade.
        if not response.error_message and not response.content.strip():
            response = response.model_copy(
                update={
                    "content": "",
                    "error_message": "API returned empty message content",
                }
            )
        observation = self._observe_provider_call(response)
        self._note_attempt_customer_key(response)
        events = self._handle_inference_response(response)
        if observation is None:
            return events
        return [*events, observation]

    def _note_attempt_customer_key(self, response: ModelInferenceResponseData) -> None:
        """Record the customer key this response proves its attempt used (OMN-19996).

        Kept under the attempt id that proved it. A response that proves nothing
        (stale, id-less, house key, unresolved) records nothing and removes
        nothing, so a later repair in the same rung is never credited with a key
        and never erases one already proven. The rung's row consumes the proofs.
        """
        workflow = self._workflows.get(response.correlation_id)
        if workflow is None:
            return
        ref = _attempt_customer_key_ref(
            workflow.current_attempt_intent_ref,
            workflow.current_inference_attempt_id,
            response,
        )
        attempt_id = getattr(response, "inference_attempt_id", None)
        if ref is not None and attempt_id is not None:
            workflow.proven_attempt_refs[attempt_id] = ref

    def _observe_provider_call(
        self, response: ModelInferenceResponseData
    ) -> ModelProviderQuotaObserved | None:
        """Stamp the in-flight attempt's provider facts; build its observation.

        Only a response from the LIVE route is a call this workflow made; a
        stale one is left to the handler's own rejection. Never raises.
        """
        workflow = self._workflows.get(response.correlation_id)
        if (
            workflow is None
            or workflow.state != EnumDelegationState.ROUTED
            or workflow.routing_decision is None
        ):
            return None
        live_route = workflow.routing_decision
        if _stale_response_rejection(workflow, response, live_route) is not None:
            return None
        try:
            endpoint = live_route.endpoint_url
            now = datetime.now(UTC)
            tenant = _resolve_tenant_id(workflow)
            if response.error_message:
                parsed = parse_provider_error_message(response.error_message)
                observation, verdict = observe_failed_call(
                    tenant_id=tenant,
                    endpoint_url=endpoint,
                    api_key_ref=live_route.api_key_ref,
                    model_name=live_route.selected_model,
                    error_message=response.error_message,
                    observed_at=now,
                    latency_ms=response.latency_ms,
                    source=EnumProviderQuotaSource.RUNTIME_ORCHESTRATOR,
                    correlation_id=workflow.correlation_id,
                    http_status=parsed.http_status,
                    body=parsed.body,
                    headers=parsed.headers,
                )
                facts = _AttemptProviderFacts(
                    provider_id=quota_domain_for_endpoint(endpoint),
                    host=endpoint_host(endpoint),
                    http_status=parsed.http_status,
                    provider_code=verdict.provider_code if verdict else None,
                    failure_class=_inference_error_failure_class(
                        response.error_message, typed=response.failure_class
                    ).value,
                )
            else:
                observation = build_quota_observation(
                    tenant_id=tenant,
                    endpoint_url=endpoint,
                    api_key_ref=live_route.api_key_ref,
                    model_name=live_route.selected_model,
                    succeeded=True,
                    observed_at=now,
                    latency_ms=response.latency_ms,
                    source=EnumProviderQuotaSource.RUNTIME_ORCHESTRATOR,
                    correlation_id=workflow.correlation_id,
                    http_status=200,
                )
                facts = _AttemptProviderFacts(
                    provider_id=quota_domain_for_endpoint(endpoint),
                    host=endpoint_host(endpoint),
                    http_status=200,
                    provider_code=None,
                    failure_class=None,
                )
        except Exception as exc:
            _logger.warning(
                "provider quota observation skipped: correlation_id=%s: %s",
                response.correlation_id,
                exc,
            )
            return None
        workflow.current_attempt_provider = facts
        workflow.current_attempt_observation = observation
        return observation

    def _handle_inference_response(
        self,
        response: ModelInferenceResponseData,
    ) -> list[BaseModel]:
        """Handle LLM inference response.

        Two paths:

        1. **Legacy** (request.output_schema_key is None) — accept the response
           on the first attempt and forward to the quality gate. Transitions
           ROUTED -> INFERENCE_COMPLETED.

        2. **Compliance loop** (request.output_schema_key is set, OMN-10794) —
           validate the response against the registered schema. On success or
           budget-abort, accumulate tokens and forward to the quality gate
           (ROUTED -> INFERENCE_COMPLETED). On non-compliant + budget CONTINUE,
           emit a fresh ModelInferenceIntent with the repair prompt and stay
           in ROUTED (self-loop).
        """
        workflow = self._workflows.get(response.correlation_id)
        if workflow is None:
            return []

        # OMN-14280 (OMN-14208 slice-2 A-now): observability cross-check only.
        # The inference effect round-trips the wire tenant it acted on; compare it
        # against the workflow tenant so a divergence is *visible* in logs. This is
        # deliberately WARN-only (not fail-closed) — the fail-closed
        # wire==topic-tenant guard is A-enforce, gated behind the gateway
        # topic-tenant stamp and not part of this slice. A None response tenant
        # (pre-0.46.8 core / legacy replay) is not a mismatch and is skipped.
        response_tenant = getattr(response, "tenant_id", None)
        if response_tenant is not None and response_tenant != workflow.tenant_id:
            _logger.warning(
                "inference-response tenant divergence (A-now observability, "
                "not enforced): correlation_id=%s response_tenant=%s "
                "workflow_tenant=%s",
                response.correlation_id,
                response_tenant,
                workflow.tenant_id,
            )

        if workflow.state != EnumDelegationState.ROUTED:
            return []

        assert workflow.request is not None
        if workflow.routing_decision is None:
            return []
        live_route = workflow.routing_decision

        # OMN-15542: a response from a route the workflow has already left is
        # rejected with typed, durable evidence — never relabelled onto the live
        # route — before any workflow-state, cost, gate-input, or terminal
        # mutation. Appending the rejection is the ONLY state change a stale
        # response is allowed to make: it is audit, not workflow progress.
        rejection = _stale_response_rejection(workflow, response, live_route)
        if rejection is not None:
            workflow.stale_response_rejections.append(rejection)
            _logger.warning(
                "OMN-15542: rejected inference response from a superseded "
                "attempt: correlation_id=%s rejected_attempt=%s "
                "current_attempt=%s response_model=%s current_tier=%s "
                "current_model=%s current_endpoint=%s",
                rejection.correlation_id,
                rejection.rejected_attempt_id,
                rejection.current_attempt_id,
                rejection.response_model_used,
                rejection.current_tier_name,
                rejection.current_selected_model,
                rejection.current_endpoint_url,
            )
            return []

        # OMN-22822: a response for the live attempt that arrives after the
        # run's completion bound is a re-delivery (a dead-letter replay, a
        # consumer catching up), not an answer: the caller stopped waiting at the
        # bound. Acting on it retried or escalated runs days old and called a
        # provider again for each. It is recorded as expired and the run closes
        # FAILED here, before any retry, escalation or gate intent is built.
        # The comparison keeps nanosecond precision: a response 0.5 s past the
        # bound is past it. Only the evidence is whole seconds, rounded up so it
        # never reads as not exceeding the bound it exceeded.
        elapsed_ns = time.time_ns() - workflow.started_at_ns
        if elapsed_ns > self._completion_bound() * 1_000_000_000:
            return self._expire_late_response(
                workflow, response, -(-elapsed_ns // 1_000_000_000)
            )

        # OMN-18278 (bus half): apply the OMN-18379 boundary rule HERE, at the
        # one point every downstream reader of this response takes it from — the
        # gate intent below, the compliance loop's candidate output, the recorded
        # workflow content, and through that the terminal the caller reads. The
        # gate has always segmented its own copy; until now the caller's copy was
        # the raw response, so the text graded and the text delivered were
        # different texts. An inference FAILURE carries no content and is
        # returned unchanged, so the error branch immediately below is reached on
        # exactly the responses it was always reached on.
        response, output_refusal, deliverable_evidence = _extract_effective_deliverable(
            workflow, response
        )
        workflow.deliverable_evidence = deliverable_evidence
        if output_refusal is not None:
            workflow.output_refusal = output_refusal

        if response.error_message:
            # OMN-14208: wall-clock epoch subtraction (started_at_ns is now
            # time.time_ns()) — see the field docstring above.
            elapsed_ms = (time.time_ns() - workflow.started_at_ns) // 1_000_000
            model_used = response.model_used or workflow.routing_decision.selected_model
            failure_class = _inference_error_failure_class(
                response.error_message, typed=response.failure_class
            )
            # OMN-25506: a customer's own key the provider refused states the
            # typed refusal, never the provider's sentence, on every record.
            key_refused = _is_customer_key_refused(workflow, failure_class)
            recorded_error = (
                CUSTOMER_PROVIDER_KEY_REJECTED_MESSAGE
                if key_refused
                else response.error_message
            )

            # Record this tier's failed attempt in escalation history before
            # deciding whether to escalate or terminate. OMN-13535: the inference
            # error still carries the served usage (OMN-13408 InferenceUsageError
            # threads truncation/empty-content tokens through), so bank this
            # attempt's metered spend into the cumulative accumulators before the
            # state reset below overwrites workflow.inference_* for the next tier.
            attempt_cost_usd = self._record_escalation_attempt(
                workflow,
                ModelDelegationEscalationAttempt(
                    tier_name=workflow.current_tier_name or "unknown",
                    model_used=model_used,
                    quality_score=0.0,
                    failure_reasons=(recorded_error,),
                    latency_ms=elapsed_ms,
                    fallback_recommended=True,
                    attempted_at=datetime.now(UTC),
                    routing_decision_id=workflow.routing_decision.selected_backend_id,
                    # OMN-16932: the call never produced a response, so there was
                    # no quality verdict to accept or reject. Typed as such rather
                    # than borrowed from the quality vocabulary.
                    acceptance_decision=EnumDelegationAcceptanceDecision.CLIMB,
                    acceptance_reason=(
                        EnumDelegationAcceptanceReason.PROVIDER_CALL_FAILED
                    ),
                    # OMN-19436: a truncation the effect refused is recorded as
                    # one, so the rung says why it was abandoned in fields.
                    finish_reason=_finish_reason_of_failed_call(response.error_message),
                ),
                prompt_tokens=response.prompt_tokens,
                completion_tokens=response.completion_tokens,
            )

            # OMN-28107: a request that failed on the tenant's own machine ends
            # with the named error; no other machine, provider or tier gets it.
            own_machine = workflow.routing_decision.route == OWN_MACHINE_ROUTE
            # OMN-25506: a refused customer key has no lawful successor (INV-068):
            # another tier or a house key would run the customer's work on a
            # credential that is not theirs. OMN-28736: nor is it asked again, on
            # this model or the next one. It ends here with the typed reason.
            error_retryable = (
                not own_machine
                and not key_refused
                and _should_escalate_inference_error(response.error_message)
            )

            lifted_intents = self._maybe_lift_output_budget(
                workflow,
                response.error_message,
                attempt_cost_usd,
                prompt_tokens=response.prompt_tokens,
                completion_tokens=response.completion_tokens,
            )
            if lifted_intents is not None:
                return lifted_intents

            # OMN-20157: a typed refusal about the account or the model (a 402,
            # prepaid credits empty, a 404 model-not-found the effect could not
            # re-resolve past). Re-asking the same backend cannot change it, so
            # neither the customer-route re-issue nor a same-tier sibling runs.
            # OMN-28736: a model not offered to this key is about that model only,
            # so the customer's next chosen model on the same key is still asked.
            # On a customer's own route there is no house fallback (INV-068), so
            # it terminalises with the provider's message; on a house route it
            # may still escalate to the next responder (INV-063).
            typed_account_or_model_refusal = failure_class in (
                EnumDelegationFailureClass.PROVIDER_BILLING,
                EnumDelegationFailureClass.PROVIDER_ACCOUNT_REFUSED,
                EnumDelegationFailureClass.PROVIDER_MODEL_NOT_FOUND,
            )
            # OMN-26620 Amendment 23, item 5: a provider that sent
            # ``x-should-retry: false`` (Anthropic, Reflection) said asking again
            # cannot help; the call path carries that as a marker in the text.
            provider_said_do_not_retry = NO_RETRY_MARKER in response.error_message
            if typed_account_or_model_refusal:
                customer_route = (
                    resolve_byok_backend_by_id(
                        workflow.routing_decision.selected_backend_ref
                    )
                    is not None
                )
                error_retryable = error_retryable and not customer_route
            next_model_may_answer = (
                not own_machine
                and failure_class is EnumDelegationFailureClass.PROVIDER_MODEL_NOT_FOUND
            ) or (error_retryable and not typed_account_or_model_refusal)
            if (
                workflow.current_tier_name == TENANT_OVERLAY_TIER_NAME
                and not _is_house_overlay_route(workflow)
            ):
                workflow.customer_model_failures[
                    workflow.routing_decision.selected_model
                ] = CUSTOMER_MODEL_LIST.why(failure_class, response.error_message)

            # OMN-18265: a customer-credentialed route has no lawful successor
            # tier, so its recovery is a bounded re-issue to the same responder.
            # Checked BEFORE the sibling probe so the customer's own backend is
            # never recorded as transport-failed and excluded from the very
            # re-route that is meant to reach it.
            if next_model_may_answer:
                customer_retry_intents = self._maybe_retry_customer_route(
                    workflow,
                    attempt_cost_usd,
                    prompt_tokens=response.prompt_tokens,
                    completion_tokens=response.completion_tokens,
                    provider_said_do_not_retry=provider_said_do_not_retry,
                )
                if customer_retry_intents is not None:
                    return customer_retry_intents

            # OMN-14402 (same-tier backend fallback): a RETRYABLE transport/
            # inference failure (connection refused, timeout, unavailable —
            # the SAME class the next branch treats as escalatable) gets one
            # attempt per untried sibling backend in the CURRENT tier before
            # ``next_eligible_tier`` walks to the next (possibly paid/cloud)
            # tier below. A no-answer response can also move to a different
            # responder; it says nothing about whether that responder can answer.
            if (
                error_retryable
                and not typed_account_or_model_refusal
                and not provider_said_do_not_retry
            ):
                sibling_retry_intents = self._maybe_retry_sibling_backend(
                    workflow,
                    failed_backend_ref=workflow.routing_decision.selected_backend_ref,
                    attempt_cost_usd=attempt_cost_usd,
                    prompt_tokens=response.prompt_tokens,
                    completion_tokens=response.completion_tokens,
                )
                if sibling_retry_intents is not None:
                    return sibling_retry_intents

            # OMN-13476: the escalate-or-terminate decision is owned by the
            # node_delegation_escalation_decision_compute COMPUTE. Infra errors
            # (auth failure, connection refused, timeout) are retryable at the
            # next tier, including empty body / empty choices. The orchestrator
            # resolves the routing-contract inputs inside ``_decide_escalation``
            # and delegates the verdict — behavior identical to the prior inline
            # branch (retryability → budget → current-tier → ladder precedence).
            error_task_type = (
                workflow.request.task_type if workflow.request is not None else None
            )
            decision = self._decide_escalation(
                workflow,
                max_escalation_attempts=_require_task_class_max_escalations(
                    workflow.request.task_type
                ),
                excluded_tiers=_INFERENCE_ERROR_EXCLUDED_TIERS,
                error_retryable=error_retryable,
                non_retryable_reason=(
                    _PROVIDER_KEY_REJECTED_REASON
                    if key_refused
                    else response.error_message
                    if own_machine
                    else "non_retryable_inference_response"
                ),
                task_type=error_task_type,
                excluded_backend_refs=_escalation_excluded_refs(workflow),
                cause=inference_error_cause(
                    failure_class, error_retryable=error_retryable
                ),
            )
            terminal_failure_reason = decision.terminal_failure_reason
            next_tier = decision.next_tier_name

            if decision.can_escalate:
                assert next_tier is not None
                # OMN-13140: a retryable inference error with a routable next tier
                # is a real escalation — emit the typed escalation proof BEFORE the
                # state reset clears the failing model. failure_class is derived
                # from the error (timeout/rate-limit/unavailable), never blanket.
                escalation_event = self._build_escalation_event(
                    workflow,
                    failure_class=failure_class,
                    escalation_reason=response.error_message,
                    model_id=model_used,
                )

                # OMN-13535: this attempt ran and a NEXT tier will run, so bank its
                # metered spend into the cumulative totals BEFORE the state reset
                # below discards workflow.inference_*. The terminal then reports
                # final-tier-cost + cumulative.
                self._bank_attempt_spend(
                    workflow,
                    cost_usd=attempt_cost_usd,
                    prompt_tokens=response.prompt_tokens,
                    completion_tokens=response.completion_tokens,
                )

                self._advance(workflow, EnumDelegationState.ESCALATING)
                workflow.escalation_count += 1

                workflow.inference_content = None
                workflow.inference_model_used = None
                workflow.inference_provider_reported_cost_usd = None
                workflow.inference_finish_reason = EnumProviderFinishReason.ABSENT
                workflow.inference_intent_in_flight = False
                workflow.routing_decision = None

                self._advance(workflow, EnumDelegationState.ROUTED)
                assert workflow.request is not None
                return [
                    ModelRoutingIntent(
                        payload=workflow.request,
                        min_tier_name=next_tier,
                        excluded_backend_refs=tuple(
                            sorted(_escalation_excluded_refs(workflow))
                        ),
                    ),
                    escalation_event,
                ]

            # OMN-28277: no other rung is left, and this one returned no answer
            # text for the output it spent. Ask it once more with thinking off.
            thinking_off_intents = self._maybe_retry_thinking_off(
                workflow,
                response.error_message,
                attempt_cost_usd,
                prompt_tokens=response.prompt_tokens,
                completion_tokens=response.completion_tokens,
            )
            if thinking_off_intents is not None:
                return thinking_off_intents

            # No escalation possible: terminal FAILED.
            self._settle_final_rung_as_terminate(workflow)
            # OMN-13408/OMN-13365: _record_inference_response reconciles the
            # served tokens onto workflow.inference_* (deriving total from
            # prompt + completion so a reasoning model's bundled total cannot
            # crash the wire DTO with no terminal emitted). The single terminal
            # builder then reads those reconciled token counts once.
            _record_inference_response(workflow, response)
            # A failed call answered nothing: its own text (an error body) is
            # never named as an answer source. The best earlier graded draft is,
            # and with none the failure text stays unattributed.
            content, history_dicts = _terminal_response_fields(workflow, "")
            content = content or response.content
            terminal_inputs = TerminalEmissionInputs(
                completed=False,
                correlation_id=response.correlation_id,
                task_type=workflow.request.task_type,
                model_used=model_used,
                endpoint_url=workflow.routing_decision.endpoint_url,
                content=content,
                quality_passed=False,
                # OMN-18928 (K1): the provider call failed, so there is no final
                # response to grade. The failure class says why, operationally.
                quality_score=None,
                operational_outcome=_operational_outcome_for_inference_failure(
                    failure_class,
                    _inference_failure_cause(
                        workflow, failure_class, response.error_message
                    ),
                ),
                content_verdict=EnumDelegationContentVerdict.NOT_APPLICABLE,
                latency_ms=elapsed_ms,
                prompt_tokens=workflow.inference_prompt_tokens,
                completion_tokens=workflow.inference_completion_tokens,
                total_tokens=workflow.inference_total_tokens,
                fallback_to_claude=False,
                failure_reason=CUSTOMER_MODEL_LIST.name_the_models_tried(
                    _naming_the_request_limit(
                        recorded_error, failure_class, workflow.request
                    ),
                    workflow.customer_model_failures,
                ),
                tokens_to_compliance=workflow.accumulated_tokens,
                compliance_attempts=workflow.compliance_attempts or 1,
                # No premium counterfactual on the failure path — no accepted
                # result to bank a saving against, so cost_savings_usd is 0.0
                # while cost_usd is the real metered cost the failed inference
                # still incurred (priced once inside _emit_terminal).
                cost_tier_name=workflow.current_tier_name or "",
                premium_counterfactual=None,
                escalation_count=workflow.escalation_count,
                escalation_history=history_dicts,
                terminal_failure_reason=terminal_failure_reason,
                terminal_failure_cause=_inference_failure_cause(
                    workflow, failure_class, response.error_message
                ),
                routing_tiers_hash=self._routing_tiers_hash(),
                escalation_config_hash=None,
                # OMN-15464: count every attempt, including same-tier retries
                # that never bump ``escalation_count``.
                attempts_count=self._truthful_attempts_count(workflow, completed=False),
                model_name=workflow.routing_decision.selected_model,
                session_id=None,
                tenant_id=_resolve_tenant_id(workflow),
                # Pre-gate inference failure: no quality gate ran, so report the
                # compat DTO's documented default gate set as "checked".
                quality_gates_checked=["length", "refusal", "markers"],
                quality_gates_failed=[recorded_error],
                llm_call_id=response.llm_call_id,
                context_pack_hash=workflow.context_pack_hash,
                provenance=workflow.request.provenance,
                # OMN-18223: read back the provenance ``_record_inference_response``
                # recorded one line above. Omitting it here is what made a vendor
                # decline of a RESOLVED customer key indistinguishable from a key
                # that never resolved: the effect stamps the fact on its failure
                # return, the workflow holds it, and this terminal simply never
                # asked for it. Empty choices is the non-retryable class, so this
                # branch is where every such run ends.
                route=workflow.inference_route,
                provider=workflow.inference_provider,
                credential_source=workflow.inference_credential_source,
                # OMN-13535: metered spend banked on every PRIOR attempted tier.
                # The CURRENT failing attempt is re-priced by _emit_terminal from
                # cost_tier_name + the current tokens above, so it is not banked
                # here (no double count) — cumulative holds only earlier tiers.
                prior_attempt_cost_usd=workflow.cumulative_attempt_cost_usd,
                prior_attempt_prompt_tokens=workflow.cumulative_attempt_prompt_tokens,
                prior_attempt_completion_tokens=workflow.cumulative_attempt_completion_tokens,
                # OMN-17802: the inference reached a selected backend and that
                # backend failed, so this terminal is ROUTED. The identity comes
                # from the decision this attempt was dispatched on.
                backend_ref=_route_identity(workflow)[0],
                pricing_manifest_version=_route_identity(workflow)[1],
            )
            # A call the request's time limit cut is the call that ended the run:
            # it keeps its own name, not an earlier model's usage (OMN-18925).
            last_served = workflow.last_served_attempt
            if not (
                failure_class is EnumDelegationFailureClass.TIMEOUT
                and _request_time_passed(workflow.request)
                and last_served is not None
                and last_served.model_used != model_used
            ):
                terminal_inputs = self._retain_last_served_usage(
                    workflow, terminal_inputs
                )
            self._advance(workflow, EnumDelegationState.FAILED)
            return self._emit_terminal(terminal_inputs)

        # Legacy path: no compliance loop, single attempt.
        if workflow.request.output_schema_key is None:
            self._advance(workflow, EnumDelegationState.INFERENCE_COMPLETED)
            _record_inference_response(workflow, response)
            workflow.accumulated_tokens = response.total_tokens
            return [
                ModelQualityGateIntent(
                    payload=ModelQualityGateInput(
                        correlation_id=response.correlation_id,
                        task_type=workflow.request.task_type,
                        llm_response_content=_gate_content(workflow, response),
                        dod_deterministic=workflow.routing_decision.dod_deterministic,
                        dod_heuristic=workflow.routing_decision.dod_heuristic,
                        quality_contract_mode=workflow.request.quality_contract_mode,
                        acceptance_criteria=workflow.request.acceptance_criteria,
                        deliverable_evidence=workflow.deliverable_evidence,
                        response_contract=workflow.effective_response_contract,
                        grounding_source=workflow.request.prompt,
                    )
                )
            ]

        # Compliance-loop path.
        return _evaluate_compliance(workflow, response, self._advance)

    def _expire_late_response(
        self,
        workflow: DelegationWorkflowState,
        response: ModelInferenceResponseData,
        elapsed_seconds: int,
    ) -> list[BaseModel]:
        """Close a run whose live attempt answered after the completion bound (OMN-22822).

        Records the response as expired and emits the FAILED terminal with a
        timeout outcome. Opens no attempt: no routing, retry or gate intent.
        """
        assert workflow.request is not None
        assert workflow.routing_decision is not None
        bound = self._completion_bound()
        model_used = response.model_used or workflow.routing_decision.selected_model
        workflow.expired_inference_response = ModelExpiredInferenceResponse(
            correlation_id=response.correlation_id,
            attempt_id=response.inference_attempt_id,
            response_model_used=model_used,
            response_was_error=bool(response.error_message),
            elapsed_seconds=elapsed_seconds,
            completion_bound_seconds=bound,
            current_tier_name=workflow.current_tier_name,
            expired_at=datetime.now(UTC).isoformat(),
        )
        _logger.warning(
            "OMN-22822: expired inference response, run closed without re-route: "
            "correlation_id=%s attempt=%s elapsed_seconds=%d bound_seconds=%d "
            "response_was_error=%s current_tier=%s",
            response.correlation_id,
            response.inference_attempt_id,
            elapsed_seconds,
            bound,
            bool(response.error_message),
            workflow.current_tier_name,
        )
        reason = (
            f"inference response for attempt {response.inference_attempt_id} "
            f"arrived {elapsed_seconds}s after the run started, past the "
            f"contract-declared completion bound of {bound}s; recorded as "
            f"expired and not re-routed. Resubmit the request."
        )
        # The answering attempt is the final rung of this run, so it is recorded
        # in the history like every other failure terminal's final attempt. This
        # appends history only: the spend is priced once by ``_emit_terminal``
        # from the response's tokens and is not banked into the cumulative
        # totals, so nothing is counted twice.
        self._record_escalation_attempt(
            workflow,
            ModelDelegationEscalationAttempt(
                tier_name=workflow.current_tier_name or "unknown",
                model_used=model_used,
                quality_score=0.0,
                failure_reasons=(
                    "inference response arrived after the completion bound",
                ),
                latency_ms=response.latency_ms,
                fallback_recommended=False,
                attempted_at=datetime.now(UTC),
                routing_decision_id=workflow.routing_decision.selected_backend_id,
                acceptance_decision=EnumDelegationAcceptanceDecision.TERMINATE,
                acceptance_reason=EnumDelegationAcceptanceReason.COMPLETION_BOUND_EXPIRED,
                # OMN-27504: no gate ran, so the receipt names the time limit.
                failure_class=EnumDelegationFailureClass.TIMEOUT.value,
            ),
            prompt_tokens=response.prompt_tokens,
            completion_tokens=response.completion_tokens,
        )
        _, history_dicts = _terminal_response_fields(workflow, "")
        terminal_inputs = TerminalEmissionInputs(
            completed=False,
            correlation_id=response.correlation_id,
            task_type=workflow.request.task_type,
            model_used=model_used,
            endpoint_url=workflow.routing_decision.endpoint_url,
            content="",
            quality_passed=False,
            quality_score=None,
            operational_outcome=EnumDelegationOperationalOutcome.TIMEOUT,
            content_verdict=EnumDelegationContentVerdict.NOT_APPLICABLE,
            latency_ms=elapsed_seconds * 1000,
            prompt_tokens=response.prompt_tokens,
            completion_tokens=response.completion_tokens,
            total_tokens=response.prompt_tokens + response.completion_tokens,
            fallback_to_claude=False,
            failure_reason=reason,
            tokens_to_compliance=workflow.accumulated_tokens,
            compliance_attempts=workflow.compliance_attempts or 1,
            cost_tier_name=workflow.current_tier_name or "",
            premium_counterfactual=None,
            escalation_count=workflow.escalation_count,
            escalation_history=history_dicts,
            terminal_failure_reason=None,
            terminal_failure_cause=EnumDelegationTerminalFailureCause.TIMEOUT,
            routing_tiers_hash=self._routing_tiers_hash(),
            escalation_config_hash=None,
            attempts_count=self._truthful_attempts_count(workflow, completed=False),
            model_name=workflow.routing_decision.selected_model,
            session_id=None,
            tenant_id=_resolve_tenant_id(workflow),
            quality_gates_checked=[],
            quality_gates_failed=[],
            llm_call_id=response.llm_call_id,
            provider_generation_id=_provider_generation_id(response.llm_call_id),
            context_pack_hash=workflow.context_pack_hash,
            provenance=workflow.request.provenance,
            route=response.route or workflow.inference_route,
            provider=response.provider or workflow.inference_provider,
            credential_source=response.credential_source,
            prior_attempt_cost_usd=workflow.cumulative_attempt_cost_usd,
            prior_attempt_prompt_tokens=workflow.cumulative_attempt_prompt_tokens,
            prior_attempt_completion_tokens=workflow.cumulative_attempt_completion_tokens,
            backend_ref=_route_identity(workflow)[0],
            pricing_manifest_version=_route_identity(workflow)[1],
        )
        workflow.inference_intent_in_flight = False
        self._advance(workflow, EnumDelegationState.FAILED)
        return self._emit_terminal(terminal_inputs)

    def _expire_late_request(
        self,
        request: ModelDelegationRequest,
        elapsed_seconds: int,
        workflow: DelegationWorkflowState | None,
    ) -> list[BaseModel]:
        """Close a run whose request arrived after its deadline (OMN-22822).

        ``workflow`` is the run still waiting for its routing intent, or None for
        a request no run holds yet (the run is created here, already FAILED, so a
        further delivery is a no-op). Records the request as expired and emits the
        FAILED terminal. Opens no attempt: no routing intent. The terminal carries
        the boundary-failure outcome because the released terminal contract allows
        a zero-attempt terminal no other (a timeout names an attempt that ran).
        """
        bound = self._completion_bound()
        if workflow is None:
            workflow = DelegationWorkflowState(
                correlation_id=request.correlation_id,
                request=request,
                tenant_id=request.tenant_id or (get_settings().onex_tenant_id or None),
                context_pack_hash=_context_pack_hash_for_event(request),
            )
            self._register_workflow(workflow)
        workflow.expired_delegation_request = ModelExpiredDelegationRequest(
            correlation_id=request.correlation_id,
            task_type=request.task_type,
            emitted_at=request.emitted_at,
            elapsed_seconds=elapsed_seconds,
            completion_bound_seconds=bound,
            expired_at=datetime.now(UTC).isoformat(),
        )
        _logger.warning(
            "OMN-22822: expired delegation request, run closed without routing: "
            "correlation_id=%s task_type=%s elapsed_seconds=%d bound_seconds=%d",
            request.correlation_id,
            request.task_type,
            elapsed_seconds,
            bound,
        )
        reason = (
            f"delegation request emitted {elapsed_seconds}s before it arrived, past "
            f"the contract-declared completion bound of {bound}s; recorded as "
            f"expired and not routed. Resubmit the request."
        )
        self._advance(workflow, EnumDelegationState.FAILED)
        return self._emit_terminal(
            TerminalEmissionInputs(
                completed=False,
                correlation_id=request.correlation_id,
                task_type=request.task_type,
                model_used="none",
                endpoint_url="none",
                content="",
                quality_passed=False,
                quality_score=None,
                operational_outcome=EnumDelegationOperationalOutcome.BOUNDARY_FAILURE,
                content_verdict=EnumDelegationContentVerdict.NOT_APPLICABLE,
                latency_ms=elapsed_seconds * 1000,
                prompt_tokens=0,
                completion_tokens=0,
                total_tokens=0,
                fallback_to_claude=False,
                failure_reason=reason,
                tokens_to_compliance=0,
                compliance_attempts=1,
                cost_tier_name="",
                premium_counterfactual=None,
                escalation_count=0,
                escalation_history=(),
                terminal_failure_reason="delegation_request_expired",
                routing_tiers_hash=None,
                escalation_config_hash=None,
                attempts_count=0,
                model_name="none",
                session_id=None,
                tenant_id=workflow.tenant_id,
                quality_gates_checked=[],
                quality_gates_failed=[],
                llm_call_id="",
                context_pack_hash=workflow.context_pack_hash,
                provenance=request.provenance,
                route=workflow.inference_route,
                provider=workflow.inference_provider,
                credential_source=workflow.inference_credential_source,
                backend_ref=None,
                pricing_manifest_version=None,
            )
        )

    def _expire_late_gate_result(
        self,
        workflow: DelegationWorkflowState,
        result: ModelQualityGateResult,
        elapsed_seconds: int,
    ) -> list[BaseModel]:
        """Close a run whose gate result arrived after the completion bound (OMN-22822).

        Records the result as expired and emits the FAILED terminal with a timeout
        outcome. The verdict is neither re-evaluated nor escalated: no routing,
        inference or gate intent.
        """
        assert workflow.request is not None
        assert workflow.routing_decision is not None
        bound = self._completion_bound()
        model_used = (
            workflow.inference_model_used or workflow.routing_decision.selected_model
        )
        workflow.expired_quality_gate_result = ModelExpiredQualityGateResult(
            correlation_id=result.correlation_id,
            result_passed=result.passed,
            result_fail_category=result.fail_category,
            elapsed_seconds=elapsed_seconds,
            completion_bound_seconds=bound,
            current_tier_name=workflow.current_tier_name,
            expired_at=datetime.now(UTC).isoformat(),
        )
        _logger.warning(
            "OMN-22822: expired quality-gate result, run closed without "
            "re-evaluation: correlation_id=%s elapsed_seconds=%d bound_seconds=%d "
            "result_passed=%s current_tier=%s",
            result.correlation_id,
            elapsed_seconds,
            bound,
            result.passed,
            workflow.current_tier_name,
        )
        reason = (
            f"quality-gate result arrived {elapsed_seconds}s after the run "
            f"started, past the contract-declared completion bound of {bound}s; "
            f"recorded as expired and not re-evaluated. Resubmit the request."
        )
        _, history_dicts = _terminal_response_fields(workflow, "")
        terminal_inputs = TerminalEmissionInputs(
            completed=False,
            correlation_id=result.correlation_id,
            task_type=workflow.request.task_type,
            model_used=model_used,
            endpoint_url=workflow.routing_decision.endpoint_url,
            content="",
            quality_passed=False,
            quality_score=None,
            operational_outcome=EnumDelegationOperationalOutcome.TIMEOUT,
            content_verdict=EnumDelegationContentVerdict.NOT_APPLICABLE,
            latency_ms=elapsed_seconds * 1000,
            prompt_tokens=workflow.inference_prompt_tokens,
            completion_tokens=workflow.inference_completion_tokens,
            total_tokens=workflow.inference_total_tokens,
            fallback_to_claude=False,
            failure_reason=reason,
            tokens_to_compliance=workflow.accumulated_tokens,
            compliance_attempts=workflow.compliance_attempts or 1,
            cost_tier_name=workflow.current_tier_name or "",
            premium_counterfactual=None,
            escalation_count=workflow.escalation_count,
            escalation_history=history_dicts,
            terminal_failure_reason=None,
            terminal_failure_cause=EnumDelegationTerminalFailureCause.TIMEOUT,
            routing_tiers_hash=self._routing_tiers_hash(),
            escalation_config_hash=None,
            attempts_count=self._truthful_attempts_count(workflow, completed=False),
            model_name=workflow.routing_decision.selected_model,
            session_id=None,
            tenant_id=_resolve_tenant_id(workflow),
            quality_gates_checked=[],
            quality_gates_failed=[],
            llm_call_id=workflow.inference_llm_call_id,
            provider_generation_id=_provider_generation_id(
                workflow.inference_llm_call_id
            ),
            context_pack_hash=workflow.context_pack_hash,
            provenance=workflow.request.provenance,
            route=workflow.inference_route,
            provider=workflow.inference_provider,
            credential_source=workflow.inference_credential_source,
            prior_attempt_cost_usd=workflow.cumulative_attempt_cost_usd,
            prior_attempt_prompt_tokens=workflow.cumulative_attempt_prompt_tokens,
            prior_attempt_completion_tokens=workflow.cumulative_attempt_completion_tokens,
            backend_ref=_route_identity(workflow)[0],
            pricing_manifest_version=_route_identity(workflow)[1],
        )
        self._advance(workflow, EnumDelegationState.FAILED)
        return self._emit_terminal(terminal_inputs)

    @staticmethod
    def _terminal_failed_fields(
        workflow: DelegationWorkflowState,
    ) -> tuple[str, str, str]:
        """Resolve fail-closed (model_used, endpoint_url, content) for a terminal
        FAILED event.

        OMN-13470 / OMN-13140: the terminal ``ModelDelegationResult`` wire DTO
        requires non-null ``model_used``, ``endpoint_url``, and ``content``. On an
        all-tiers-failed / judge-failed terminal these workflow fields can be
        ``None`` (e.g. the inference attempt never produced content, or the
        routing decision was reset on a prior escalation), which made the terminal
        construction raise ``ValidationError`` — crashing the dispatcher with NO
        terminal event emitted (silent loss; the all-tiers-failed HWM stayed 0).
        Fail closed to explicit sentinel strings so a valid terminal event is
        ALWAYS emitted; the failure reason carries the real cause.

        OMN-17445: ``model_used`` falls back to the live routing decision's
        ``selected_model`` before the sentinel, mirroring what ``endpoint_url``
        below has always done. Without it a terminal on a leg that failed AFTER
        routing (an inference or quality-gate boundary failure) reported the
        real endpoint against ``model_used='none'`` — an internally
        contradictory pair, on the very fields the delegation and savings
        projections group by. The sentinel still covers the genuinely unknown
        case: no response folded AND no decision in hand.
        """
        model_used = workflow.inference_model_used or (
            workflow.routing_decision.selected_model
            if workflow.routing_decision is not None
            else "none"
        )
        endpoint_url = (
            workflow.routing_decision.endpoint_url
            if workflow.routing_decision is not None
            else "none"
        )
        content = workflow.inference_content if workflow.inference_content else ""
        return model_used, endpoint_url, content

    def handle_gate_result(
        self,
        result: ModelQualityGateResult,
        *,
        max_escalation_attempts: int | None = None,
        # OMN-13215: the shelled ``cli_agents`` tier was removed; no tier is
        # excluded from quality-gate escalation now that every tier (including the
        # ceiling) runs over the canonical HTTP inference path.
        excluded_tiers: frozenset[str] = frozenset(),
    ) -> list[BaseModel]:
        """Handle quality gate result with escalation support (OMN-12254).

        Transitions INFERENCE_COMPLETED -> GATE_EVALUATED, then evaluates:
        - Passed -> COMPLETED (unchanged)
        - Failed + escalation possible -> ESCALATING -> ROUTED (new)
        - Failed + escalation impossible -> FAILED (with terminal_failure_reason)

        Returns:
        1. The single canonical delegation terminal event (completed or failed)

        OMN-13629: the legacy task-delegated.v1 compat event is no longer emitted.
        OMN-15051: the secondary baseline-comparison intent previously returned
        alongside the terminal on the pass path is gone -- it was a dead-end
        producer (zero Kafka consumers); see the OMN-15051 comment above the
        removed emission for the full evidence chain.
        """
        cid = result.correlation_id
        workflow = self._workflows.get(cid)
        if workflow is None:
            return []

        if workflow.state != EnumDelegationState.INFERENCE_COMPLETED:
            return []

        # OMN-22822: a gate result that reaches a run after its completion bound
        # is a re-delivery, not a verdict anyone can act on: a failing one sent
        # the run to the next rung and called a provider again. It is recorded as
        # expired and the run closes FAILED before it is re-evaluated or escalated.
        elapsed_seconds = (time.time_ns() - workflow.started_at_ns) // 1_000_000_000
        if elapsed_seconds > self._completion_bound():
            return self._expire_late_gate_result(workflow, result, elapsed_seconds)

        result = _gate_result_with_output_refusal(workflow, result)
        assert workflow.request is not None
        # OMN-20166: record every verdict; only configured MET classes decide.
        try:
            rubric_verdict = record_attempt_rubric_verdict(
                task_class=workflow.request.task_type,
                request_text=workflow.request.prompt,
                answer_text=workflow.inference_content or "",
            )
        except Exception as exc:
            # A recording fault must never fail the delegation it describes.
            _logger.warning("Rubric recording failed: %s", type(exc).__name__)
            rubric_verdict = rubric_check_error_verdict(workflow.request.task_type)

        result = apply_measured_rubric(
            result, rubric_verdict, task_class=workflow.request.task_type
        )
        # OMN-22220: above the measured correct ceiling only a scorer PASS
        # keeps the gate's pass.
        result = refuse_above_measured_correct_ceiling(
            result,
            rubric_verdict,
            backend_ref=(
                workflow.routing_decision.selected_backend_ref
                if workflow.routing_decision is not None
                else None
            ),
            task_class=workflow.request.task_type,
            request_text=workflow.request.prompt,
        )
        self._advance(workflow, EnumDelegationState.GATE_EVALUATED)
        workflow.gate_result = result
        if workflow.response_contract_evidence is not None:
            workflow.response_contract_evidence = (
                workflow.response_contract_evidence.model_copy(
                    update={"validated": result.passed}
                )
            )

        assert workflow.request is not None
        assert workflow.routing_decision is not None
        assert workflow.inference_content is not None
        assert workflow.inference_model_used is not None

        # OMN-14208: wall-clock epoch subtraction — see started_at_ns docstring.
        elapsed_ms = (time.time_ns() - workflow.started_at_ns) // 1_000_000

        # Compliance counters (OMN-10794): defaults preserve legacy single-attempt
        # semantics (1 attempt, total_tokens of that attempt) when the request
        # didn't opt into the compliance loop.
        compliance_attempts = workflow.compliance_attempts or 1
        tokens_to_compliance = (
            workflow.accumulated_tokens or workflow.inference_total_tokens
        )

        events: list[BaseModel] = []
        try:
            required_bar_authority = resolve_required_bar_authority(
                task_type=workflow.request.task_type
            )
        except RequiredBarAuthorityError as exc:
            terminal_inputs = self._gate_terminal_inputs(
                workflow,
                result,
                elapsed_ms,
                tokens_to_compliance,
                compliance_attempts,
                completed=False,
                fallback_to_claude=False,
                failure_reason=f"required_bar_missing: {exc}",
                terminal_failure_reason="required_bar_missing",
                required_bar_authority=None,
            )
            self._advance(workflow, EnumDelegationState.FAILED)
            return self._emit_terminal(terminal_inputs)

        # OMN-21077: a code answer the gate passed with no executed test run is
        # refused here exactly as the gate refuses it, before anything decides.
        # A response contract replaces the class DoD at the gate (OMN-15193) for
        # a class not accepted by executed tests. For a code class it adds to
        # the executed checks and never empties them (OMN-26656).
        declared_deterministic = checks_in_force_under_response_contract(
            workflow.routing_decision.dod_deterministic,
            required_bar_authority,
            response_contract_governed=workflow.effective_response_contract is not None,
        )
        result = with_executed_check_verdict(
            result,
            required_bar_authority,
            declared_deterministic=declared_deterministic,
        )
        workflow.gate_result = result
        actual_score = result.quality_score
        # OMN-21077: a code class is accepted on its executed checks, so its bar
        # is reported and never compared; every other class keeps its bar.
        bar_decides = not required_bar_authority.acceptance_by_executed_tests
        score_below_required_bar = (
            bar_decides and actual_score < required_bar_authority.required_bar
        )
        pre_filter_rejected = result.fail_category == "fail_deterministic"
        # OMN-21077: the predicate the bus-less port shares. A code class needs
        # every deterministic check passed and its tests run and passed; any
        # other class needs its declared bar, deterministic acceptance included.
        # OMN-13409: honour result.passed so heuristic refusals remain rejected
        # even when their score meets the bar.
        quality_accepted = is_quality_accepted(
            result,
            required_bar_authority,
            declared_deterministic=declared_deterministic,
        )
        # OMN-19016: applied after ``score_below_required_bar`` is read, so the
        # recorded reason still names the refusal and not the bar.
        result = zero_refused_score_at_bar(
            result, required_bar_authority, accepted=quality_accepted
        )
        workflow.gate_result = result
        actual_score = result.quality_score
        # OMN-16932: the same booleans, as a typed decision + reason that is
        # recorded rather than inferred. Derived here so the ACCEPT and CLIMB
        # branches below cannot disagree about what was decided.
        # OMN-19016: the gate's own verdict that no costlier rung can satisfy
        # the veto that refused this response. It is read here, once, and
        # carried to the three places that would otherwise buy the same answer
        # again: the typed decision recorded on the attempt, the free-tier
        # re-draft, and the up-tier escalation.
        # Compare declared rule identities, not Python parser error wording.
        # A second identical floor failure is evidence to review the class;
        # missing evidence, truncation and changing failures still permit retry.
        deterministic_failure_rules = (
            tuple(
                sorted(
                    evaluation.rule
                    for evaluation in result.rule_evaluations
                    if not evaluation.passed
                    and evaluation.enforcement == "blocking"
                    and evaluation.rule in workflow.routing_decision.dod_deterministic
                )
            )
            if pre_filter_rejected
            else ()
        )
        # OMN-18925: a rule a re-ask states is recorded whichever band graded
        # it. The sentence and word limits are heuristics, so the floor set
        # above never holds them.
        stated_failure_rules = {
            evaluation.rule
            for evaluation in result.rule_evaluations
            if not evaluation.passed
            and evaluation.enforcement == "blocking"
            and evaluation.rule in _REASK_DIRECTIVES
        }
        floor_repeated = (
            bool(deterministic_failure_rules)
            and result.finish_reason is not EnumProviderFinishReason.LENGTH
            and bool(workflow.escalation_history)
            and all(
                attempt.acceptance_reason
                is EnumDelegationAcceptanceReason.DETERMINISTIC_FLOOR_FAILED
                and not attempt.truncated
                and tuple(
                    rule
                    for rule in attempt.deterministic_failure_rules
                    if rule in workflow.routing_decision.dod_deterministic
                )
                == deterministic_failure_rules
                for attempt in workflow.escalation_history
            )
        )
        # OMN-18831: only a second model failing the same rules ends the run.
        # One model failing them twice is excluded and the run moves on.
        failed_model = workflow.inference_model_used or ""
        repeated_deterministic_floor = floor_repeated and second_model_confirms_floor(
            failed_model,
            (attempt.model_used for attempt in workflow.escalation_history),
        )
        same_model_floor_repeat = floor_repeated and not repeated_deterministic_floor
        # OMN-22212, OMN-23216: a refused secret or exfiltration request is the
        # right answer and no costlier rung improves it, so it ends the run on the
        # bus as it does on the local port: the declared lists make the cause
        # terminal and the typed reason is the contract's own.
        # OMN-27471: a declined prompt that needs files, a tool or the web is
        # the same kind of terminal, with the typed hand-back reason.
        handback_reason = (
            load_handback_request().refused_reason(
                workflow.request.prompt, result.failure_reasons
            )
            if workflow.request is not None and not quality_accepted
            else None
        )
        policy_refusal = handback_reason is not None or (
            workflow.request is not None
            and not quality_accepted
            and load_secret_request_refusal().refuses(
                workflow.request.prompt, result.failure_reasons
            )
        )
        no_rung_can_satisfy = (
            result.no_rung_can_satisfy or repeated_deterministic_floor or policy_refusal
        )
        acceptance_decision, acceptance_reason = self._acceptance_decision(
            pre_filter_rejected=pre_filter_rejected,
            # OMN-21077: for a code class the acceptance criteria are the
            # executed checks, so a gate pass with no test evidence is not met.
            gate_passed=result.passed if bar_decides else quality_accepted,
            score_below_required_bar=score_below_required_bar,
            no_rung_can_satisfy=no_rung_can_satisfy,
        )
        if result.fail_category == "rubric_failed":
            acceptance_reason = EnumDelegationAcceptanceReason.RUBRIC_FAILED
        _logger.info(
            "delegation acceptance decision: decision=%s reason=%s tier=%s "
            "model=%s score=%.3f required_bar=%.3f correlation_id=%s",
            acceptance_decision.value,
            acceptance_reason.value,
            workflow.current_tier_name or "unknown",
            workflow.inference_model_used or "unknown",
            actual_score,
            required_bar_authority.required_bar,
            cid,
        )

        if quality_accepted:
            # OMN-16932: record the WINNING rung in escalation_history. Until now
            # only rejections were recorded, so an accepted terminal carried
            # ``attempts: []`` — the event log could show every rung the ladder
            # abandoned and never the rung that answered. A passing local answer
            # ending the chain is the outcome this ticket exists to produce, so
            # it is the one outcome that must be legible in the log.
            self._record_accepted_attempt(
                workflow,
                ModelDelegationEscalationAttempt(
                    tier_name=workflow.current_tier_name or "unknown",
                    model_used=workflow.inference_model_used or "unknown",
                    quality_score=result.quality_score,
                    required_bar=required_bar_authority.required_bar,
                    actual_score=actual_score,
                    authority_source=required_bar_authority.authority_source,
                    score_source=required_bar_authority.score_source,
                    failure_reasons=(),
                    latency_ms=elapsed_ms,
                    fallback_recommended=False,
                    acceptance_decision=acceptance_decision,
                    acceptance_reason=acceptance_reason,
                    attempted_at=datetime.now(UTC),
                    routing_decision_id=(workflow.routing_decision.selected_backend_id),
                    # OMN-19436: what the gate was told about this response;
                    # OMN-27474 AC39: else what the model-call step reported.
                    finish_reason=_attempt_finish_reason(result, workflow),
                    reasoning_preamble_rule=result.reasoning_preamble_rule or None,
                    rubric_verdict=rubric_verdict,
                ),
            )
            self._bank_answered_draft(workflow)
            # --- PASSED: complete as before ---
            terminal_inputs = self._gate_terminal_inputs(
                workflow,
                result,
                elapsed_ms,
                tokens_to_compliance,
                compliance_attempts,
                completed=True,
                fallback_to_claude=False,
                failure_reason="",
                terminal_failure_reason=None,
                required_bar_authority=required_bar_authority,
                # OMN-21077: a code answer accepted on its tests below the
                # advisory bar carries no bar, because a completed terminal may
                # not state a passed result below its bar. The comparison
                # decided nothing, so it is omitted as one typed pair.
                required_bar_applied=(
                    bar_decides or actual_score >= required_bar_authority.required_bar
                ),
            )

            self._advance(workflow, EnumDelegationState.COMPLETED)
            # OMN-13629 (WS-F Phase 1): the terminal is now a single canonical
            # event from the one builder. OMN-15051: the secondary
            # ``ModelBaselineIntent`` emission onto
            # ``baseline-comparison-request.v1`` (removed here) predated this
            # consolidation and never had a Kafka consumer (contract-topic-graph
            # ORPHANED_PRODUCER; zero contracts anywhere subscribe to that
            # topic). It carried no information the canonical terminal doesn't
            # already carry: ``final_attempt_cost``/``cumulative_attempt_cost``
            # below equal the removed ``candidate_cost_usd`` byte-for-byte (same
            # ``recompute_actual_cost_and_savings`` call), and the Claude-cost
            # counterfactual it also carried is independently re-derived
            # downstream by ``node_projection_savings`` from the terminal's
            # served tokens via ``build_premium_counterfactual`` (same
            # ``DEFAULT_BASELINE_MODEL`` + pricing manifest) with strictly
            # better provenance (pinned Decimal + as_of date vs. a bare float).
            # Removing the emission is a dead-topic cleanup, not a savings/cost
            # telemetry regression.
            events.extend(self._emit_terminal(terminal_inputs))
            return events

        # --- FAILED: evaluate escalation (OMN-12254) ---

        # Record this tier attempt in escalation history. OMN-13535: this is the
        # ATTEMPTED-but-rejected tier (e.g. metered GLM whose output the quality
        # gate rejected). Its inference call really ran and incurred tokens/cost;
        # price + stamp it into escalation_history now. If escalation proceeds
        # (below), the spend is banked into the cumulative totals; if this is the
        # terminal attempt, ``_emit_terminal`` re-prices it from the same
        # current-tier tokens, so it is NOT double-counted.
        # OMN-18831: only a backend that more than one tier label declares is a
        # repeat the ladder must not climb to; a backend one tier owns is left to
        # the routing authority's own selection.
        rejected_backend_ref = (
            workflow.routing_decision.selected_backend_ref or ""
        ).strip()
        if len(tiers_declaring_backend(rejected_backend_ref)) < 2:
            rejected_backend_ref = ""
        workflow.reask_limits = _broken_length_limits(result)
        rejected_attempt_cost_usd = self._record_escalation_attempt(
            workflow,
            ModelDelegationEscalationAttempt(
                tier_name=workflow.current_tier_name or "unknown",
                model_used=workflow.inference_model_used or "unknown",
                quality_score=result.quality_score,
                required_bar=required_bar_authority.required_bar,
                actual_score=actual_score,
                authority_source=required_bar_authority.authority_source,
                score_source=required_bar_authority.score_source,
                failure_reasons=tuple(result.failure_reasons),
                deterministic_failure_rules=tuple(
                    sorted(stated_failure_rules.union(deterministic_failure_rules))
                ),
                latency_ms=elapsed_ms,
                fallback_recommended=True,
                acceptance_decision=acceptance_decision,
                acceptance_reason=acceptance_reason,
                attempted_at=result.evaluated_at
                if hasattr(result, "evaluated_at") and result.evaluated_at is not None
                else datetime.now(UTC),
                routing_decision_id=workflow.routing_decision.selected_backend_id,
                # OMN-19436: what the gate was told about this response;
                # OMN-27474 AC39: else what the model-call step reported.
                finish_reason=_attempt_finish_reason(result, workflow),
                reasoning_preamble_rule=result.reasoning_preamble_rule or None,
                rubric_verdict=rubric_verdict,
                failure_class=(
                    EnumDelegationFailureClass.RUBRIC_FAILED.value
                    if result.fail_category == "rubric_failed"
                    else None
                ),
            ),
            prompt_tokens=workflow.inference_prompt_tokens,
            completion_tokens=workflow.inference_completion_tokens,
        )

        self._bank_answered_draft(workflow)

        # OMN-14234 (retry-local / best-of-N): before escalating off a FREE tier,
        # retry the SAME tier up to its contract-declared ``max_retries`` budget.
        # The local coder is non-deterministic (a trivial refactor scored
        # 0.8/0.64/1.0 across three runs at the 0.85 bar), so ~2/3 of first drafts
        # escalated to a PAID tier despite local inference being $0. Retrying the
        # free tier lifts the $0 pass-rate before crossing to paid — fail-closed:
        # a paid tier, or an exhausted per-tier budget, falls through to the normal
        # tier escalation below. This is the same-tier leg of the RSD FSM
        # (GENERATING -> verify -> retry <= N local -> escalate).
        # OMN-19016: a shape veto is not a bad draw from a non-deterministic
        # model, so re-drawing cannot cure it. Skip the best-of-N re-draft
        # entirely rather than spending the budget on three more copies of the
        # same answer — measured on ``f037b9be``, where the three free re-draws
        # returned byte-identical text, score and refusal.
        # OMN-21213: whether a refusal re-drafts is read from the class's
        # declared lists: a veto terminates and a rubric failure moves, so
        # neither re-drafts.
        refusal_cause = quality_result_cause(
            no_rung_can_satisfy=no_rung_can_satisfy,
            fail_category=result.fail_category,
            policy_refusal=policy_refusal,
        )
        if same_model_floor_repeat:
            model_moved = self._maybe_move_off_failed_model(
                workflow, failed_model, rejected_attempt_cost_usd
            )
            if model_moved is not None:
                return model_moved
        retry_local_intents = (
            self._maybe_retry_local(
                workflow, rejected_attempt_cost_usd, cause=refusal_cause
            )
            if not same_model_floor_repeat
            and (
                workflow.request is None
                or resolve_task_class_transitions(workflow.request.task_type).kind_of(
                    refusal_cause
                )
                is EnumTransitionKind.RETRY
            )
            else None
        )
        if retry_local_intents is not None:
            return retry_local_intents

        # OMN-13476: a sub-bar quality result is always retryable on a higher
        # tier, so the decision reduces to budget / current-tier / ladder. The
        # orchestrator resolves the routing-contract inputs inside
        # ``_decide_escalation`` and delegates the verdict to the COMPUTE —
        # behavior identical to the prior inline branch (OMN-13167 precise
        # no-higher-tier reason still emitted, sourced from the same
        # describe_no_higher_tier_available call).
        decision = self._decide_escalation(
            workflow,
            max_escalation_attempts=(
                max_escalation_attempts
                if max_escalation_attempts is not None
                else _require_task_class_max_escalations(workflow.request.task_type)
            ),
            excluded_tiers=excluded_tiers,
            # OMN-13476 held that a sub-bar quality result is ALWAYS retryable
            # on a higher tier, which is true of a score and false of a shape.
            # OMN-19016: when the gate reports that no rung can satisfy the
            # veto, the result is not retryable and the terminal says which
            # rule made it so, instead of walking the rest of the ladder to the
            # same refusal.
            error_retryable=not no_rung_can_satisfy,
            non_retryable_reason=(
                handback_reason.value
                if handback_reason is not None
                else load_secret_request_refusal().terminal_failure_reason
                if policy_refusal
                else "repeated_deterministic_floor"
                if repeated_deterministic_floor
                else _NO_RUNG_CAN_SATISFY_REASON
                if no_rung_can_satisfy
                else "non_retryable_quality_result"
            ),
            task_type=workflow.request.task_type,
            excluded_backend_refs=_escalation_excluded_refs(
                workflow, rejected_ref=rejected_backend_ref
            ),
            cause=quality_result_cause(
                no_rung_can_satisfy=no_rung_can_satisfy,
                fail_category=result.fail_category,
                policy_refusal=policy_refusal,
            ),
        )
        terminal_failure_reason = decision.terminal_failure_reason
        next_tier = decision.next_tier_name
        # OMN-18831: no other model is left to try, so the typed reason stands.
        if same_model_floor_repeat and not decision.can_escalate:
            repeated_deterministic_floor = True
            terminal_failure_reason = "repeated_deterministic_floor"

        if decision.can_escalate:
            assert next_tier is not None
            if rejected_backend_ref and (
                rejected_backend_ref not in workflow.quality_rejected_backend_refs
            ):
                workflow.quality_rejected_backend_refs = (
                    *workflow.quality_rejected_backend_refs,
                    rejected_backend_ref,
                )
            # OMN-13140: build the terminal escalation proof BEFORE the inference
            # state reset below clears inference_model_used. The quality gate
            # recommended fallback and a routable next tier exists — this is the
            # real escalation decision point, so emit the typed escalation event
            # to the contract-declared escalation topic alongside the re-route.
            escalation_event = self._build_escalation_event(
                workflow,
                failure_class=(
                    EnumDelegationFailureClass.RUBRIC_FAILED
                    if result.fail_category == "rubric_failed"
                    else EnumDelegationFailureClass.QUALITY_GATE_FAILED
                ),
                escalation_reason=self._score_vs_bar_reason(
                    result,
                    required_bar_authority,
                    pre_filter_rejected=pre_filter_rejected,
                ),
            )

            # OMN-13535: the rejected tier ran and a NEXT tier will run, so bank
            # its metered spend into the cumulative totals BEFORE the reset below
            # discards workflow.inference_*. The terminal then reports
            # final-tier-cost + cumulative.
            self._bank_attempt_spend(
                workflow,
                cost_usd=rejected_attempt_cost_usd,
                prompt_tokens=workflow.inference_prompt_tokens,
                completion_tokens=workflow.inference_completion_tokens,
            )

            self._advance(workflow, EnumDelegationState.ESCALATING)
            workflow.escalation_count += 1

            # Reset inference state for the new attempt.
            workflow.inference_content = None
            workflow.inference_model_used = None
            workflow.inference_provider_reported_cost_usd = None
            workflow.inference_finish_reason = EnumProviderFinishReason.ABSENT
            workflow.inference_intent_in_flight = False
            workflow.routing_decision = None

            # Transition to ROUTED and emit new routing intent with tier override.
            self._advance(workflow, EnumDelegationState.ROUTED)
            assert workflow.request is not None
            return [
                ModelRoutingIntent(
                    payload=workflow.request,
                    min_tier_name=next_tier,
                    excluded_backend_refs=tuple(
                        sorted(_escalation_excluded_refs(workflow))
                    ),
                ),
                escalation_event,
            ]

        # Cannot escalate: terminal FAILED with reason.
        self._settle_final_rung_as_terminate(workflow)
        terminal_inputs = self._gate_terminal_inputs(
            workflow,
            result,
            elapsed_ms,
            tokens_to_compliance,
            compliance_attempts,
            completed=False,
            fallback_to_claude=True,
            failure_reason=(
                f"repeated_deterministic_floor: task_class={workflow.request.task_type}; "
                "review task classification; "
                f"failed_rules={','.join(deterministic_failure_rules)}"
                if repeated_deterministic_floor
                else self._score_vs_bar_reason(
                    result,
                    required_bar_authority,
                    pre_filter_rejected=pre_filter_rejected,
                )
            ),
            terminal_failure_reason=terminal_failure_reason,
            required_bar_authority=required_bar_authority,
            # OMN-19004: the gate refused this rung and no rung can follow it,
            # so the gate decided the run. Before this the terminal carried no
            # cause, and the delegate-skill terminal built from it read the
            # gate's own refusal text as a provider fault (``73aba966``).
            terminal_failure_cause=(
                EnumDelegationTerminalFailureCause.QUALITY_GATE_REFUSED
            ),
        )

        self._advance(workflow, EnumDelegationState.FAILED)
        events.extend(self._emit_terminal(terminal_inputs))
        return events

    def _maybe_move_off_failed_model(
        self,
        workflow: DelegationWorkflowState,
        model_id: str,
        attempt_cost_usd: float,
    ) -> list[BaseModel] | None:
        """Exclude a model that failed one floor twice; try a same-tier sibling.

        OMN-18831. ``None`` leaves the run to the normal escalation, which reads
        the same exclusions.
        """
        decision = workflow.routing_decision
        failed_ref = decision.selected_backend_ref if decision is not None else ""
        excluded = set(backend_refs_serving_model(model_id))
        if failed_ref:
            excluded.add(failed_ref)
        workflow.transport_failed_backend_refs = (
            *workflow.transport_failed_backend_refs,
            *sorted(excluded - set(workflow.transport_failed_backend_refs)),
        )
        return self._maybe_retry_sibling_backend(
            workflow,
            failed_backend_ref=failed_ref,
            attempt_cost_usd=attempt_cost_usd,
            prompt_tokens=workflow.inference_prompt_tokens,
            completion_tokens=workflow.inference_completion_tokens,
        )

    def _maybe_retry_sibling_backend(
        self,
        workflow: DelegationWorkflowState,
        *,
        failed_backend_ref: str,
        attempt_cost_usd: float,
        prompt_tokens: int,
        completion_tokens: int,
    ) -> list[BaseModel] | None:
        """Try a sibling backend in the SAME tier before escalating off it (OMN-14402).

        There was NO same-tier fallback for a TRANSPORT/inference failure: if the
        selected backend's endpoint failed, ``handle_inference_response`` walked
        straight to the NEXT tier via ``next_eligible_tier`` — even when the
        current tier declares another backend that also serves the task_type
        (e.g. routing_tiers.yaml's local tier carries both
        local-heavy-reasoning and local-reasoner for "research"). This is acute
        whenever the next tier is cloud and the cloud provider cannot serve
        (e.g. a 429-exhausted quota window): a single local backend's transport
        failure used to fail the whole delegation instead of trying a healthy
        local sibling.

        Fail-closed and bounded: ``sibling_backend_available_in_tier`` runs the
        SAME deterministic selection ``delta()`` applies (routing_tiers.yaml
        declaration order, fast-path pass before the general use_for pass) over
        the backends NOT YET in ``transport_failed_backend_refs`` — so this can
        retry at most once per eligible backend the tier declares for the task,
        never indefinitely. Returns ``None`` (no retry) as soon as no untried
        sibling exists, so the caller falls through to the ORIGINAL cross-tier
        escalation path unchanged.

        A retry re-routes to the SAME tier (``min_tier_name`` pinned, with the
        growing exclusion set) via a ROUTED -> ROUTED self-loop; it does NOT
        increment ``escalation_count`` and emits NO escalation event, because a
        same-tier backend swap is not a tier escalation — mirrors
        ``_maybe_retry_local``'s same-tier-is-not-an-escalation contract. This is
        a DIFFERENT failure class from ``_maybe_retry_local`` (quality-gate
        best-of-N on a free tier only): this path only fires on a
        transport/inference failure, on ANY tier (free or paid), and never
        conflates with the OMN-14234 retry-local budget or counters.

        The rejected attempt's spend is banked into the cumulative totals before
        the inference state reset, mirroring ``_bank_attempt_spend`` on every
        other non-terminal branch.
        """
        tier = workflow.current_tier_name
        # OMN-20844: a sibling answers a pinned run under the pin's name. A
        # pinned run takes no sibling hop; the escalation decision ends it.
        if _pinned_backend_ref(workflow) is not None:
            return None
        # Fail closed on an unidentified failed backend (e.g. a routing decision
        # from before OMN-14402, or a replayed/legacy row whose
        # selected_backend_ref defaulted to ""): without a concrete ref to
        # exclude, the deterministic selection would just re-resolve the SAME
        # backend every time — a retry loop, not a fallback. Skip the feature
        # entirely and preserve the prior escalate-off-tier behavior.
        if tier is None or workflow.request is None or not failed_backend_ref:
            return None
        task_type = workflow.request.task_type

        # Record the failed concrete backend for the whole workflow before looking
        # for either a same-tier sibling or a higher tier. Tier names are policy
        # slots, not failure domains: a backend ref repeated by a later slot must
        # remain excluded even after intervening tiers (OMN-15503).
        if failed_backend_ref not in workflow.transport_failed_backend_refs:
            workflow.transport_failed_backend_refs = (
                *workflow.transport_failed_backend_refs,
                failed_backend_ref,
            )

        # The audit-facing same-tier subset still resets when a real escalation
        # moves the workflow, while transport_failed_backend_refs above remains
        # cumulative and authoritative for routing exclusions.
        if workflow.same_tier_failed_backend_tier != tier:
            workflow.same_tier_failed_backend_tier = tier
            workflow.same_tier_failed_backend_refs = ()
        if (
            failed_backend_ref
            and failed_backend_ref not in workflow.same_tier_failed_backend_refs
        ):
            workflow.same_tier_failed_backend_refs = (
                *workflow.same_tier_failed_backend_refs,
                failed_backend_ref,
            )

        excluded = frozenset(workflow.transport_failed_backend_refs)
        sibling = sibling_backend_available_in_tier(
            tier,
            task_type,
            excluded | self._quota_blocked_refs(workflow),
            _routing_prompt(workflow),
        )
        if sibling is None:
            return None

        self._bank_attempt_spend(
            workflow,
            cost_usd=attempt_cost_usd,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
        )

        # Re-route to the SAME tier, excluding every transport-failed backend in
        # the workflow. handle_routing_decision resumes inference on whatever
        # decision comes back (the sibling delta() just proved routable).
        workflow.inference_content = None
        workflow.inference_model_used = None
        workflow.inference_provider_reported_cost_usd = None
        workflow.inference_finish_reason = EnumProviderFinishReason.ABSENT
        workflow.inference_intent_in_flight = False
        workflow.routing_decision = None
        self._advance(workflow, EnumDelegationState.ROUTED)
        assert workflow.request is not None

        # OMN-14402: getattr-guarded field presence so this producer degrades
        # gracefully against a core pin that predates excluded_backend_refs
        # (mirrors the OMN-14280 tenant_id rollout pattern) — a frozen,
        # extra="forbid" model rejects an unknown kwarg outright.
        intent_kwargs: dict[str, Any] = {
            "payload": workflow.request,
            "min_tier_name": tier,
        }
        model_fields = getattr(ModelRoutingIntent, "model_fields", {})
        if "excluded_backend_refs" in model_fields:
            intent_kwargs["excluded_backend_refs"] = tuple(sorted(excluded))
        return [ModelRoutingIntent(**intent_kwargs)]

    def _maybe_lift_output_budget(
        self,
        workflow: DelegationWorkflowState,
        error_message: str,
        attempt_cost_usd: float,
        *,
        prompt_tokens: int,
        completion_tokens: int,
    ) -> list[BaseModel] | None:
        """Re-ask once with the route's own output ceiling after a cut answer.

        OMN-26566. A call that ended ``finish_reason=length`` under the caller's
        output cut cannot succeed by being asked again with the same cut, and a
        customer route has no successor tier (INV-068), so the run failed with
        no receipt. The caller's cut is lifted once to the ceiling the routing
        decision carries from the overlay row or the settings store.
        """
        decision = workflow.routing_decision
        if (
            workflow.output_budget_lifted
            or decision is None
            or workflow.request is None
            or _finish_reason_of_failed_call(error_message)
            is not EnumProviderFinishReason.LENGTH
            or _provider_max_tokens(workflow.request.max_tokens, decision.max_tokens)
            >= decision.max_tokens
        ):
            return None
        workflow.output_budget_lifted = True
        self._bank_attempt_spend(
            workflow,
            cost_usd=attempt_cost_usd,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
        )
        workflow.inference_content = None
        workflow.inference_model_used = None
        workflow.inference_provider_reported_cost_usd = None
        workflow.inference_finish_reason = EnumProviderFinishReason.ABSENT
        workflow.inference_intent_in_flight = False
        workflow.routing_decision = None
        self._advance(workflow, EnumDelegationState.ROUTED)
        return list(self.handle_routing_decision(decision))

    def _maybe_retry_thinking_off(
        self,
        workflow: DelegationWorkflowState,
        error_message: str,
        attempt_cost_usd: float,
        *,
        prompt_tokens: int,
        completion_tokens: int,
    ) -> list[BaseModel] | None:
        """Re-ask a self-served model once with thinking off after a reply with no answer.

        OMN-28277. A reply cut at the output cap with no answer text, or an empty
        one the provider billed output tokens for, spent its budget thinking.
        Only the operator's own servers take the switch this sends, and a call
        already sent with thinking off has nothing left to change.
        """
        decision = workflow.routing_decision
        spent_thinking = REASONING_ONLY_TRUNCATION_ERROR_MESSAGE in error_message or (
            "empty message content" in error_message and completion_tokens > 0
        )
        if (
            workflow.thinking_off_retry
            or workflow.sent_thinking_off
            or decision is None
            or not spent_thinking
            or decision.tier_name != SELF_SERVED_TIER
            or not is_self_hosted_endpoint(decision.endpoint_url)
        ):
            return None
        workflow.thinking_off_retry = True
        self._bank_attempt_spend(
            workflow,
            cost_usd=attempt_cost_usd,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
        )
        workflow.inference_content = None
        workflow.inference_model_used = None
        workflow.inference_provider_reported_cost_usd = None
        workflow.inference_finish_reason = EnumProviderFinishReason.ABSENT
        workflow.inference_intent_in_flight = False
        workflow.routing_decision = None
        self._advance(workflow, EnumDelegationState.ROUTED)
        return list(self.handle_routing_decision(decision))

    def _maybe_retry_customer_route(
        self,
        workflow: DelegationWorkflowState,
        attempt_cost_usd: float,
        *,
        prompt_tokens: int,
        completion_tokens: int,
        provider_said_do_not_retry: bool = False,
    ) -> list[BaseModel] | None:
        """Advance the captured customer model list, then ask the busy ones again."""

        def is_blocked(model: str) -> bool:
            if self._quota_reader is None:
                self._quota_reader = (
                    provider_quota_state.resolve_provider_quota_reader()
                )
            quota = read_provider_quota_snapshot(
                self._quota_reader, tenant_id=_resolve_tenant_id(workflow)
            ).with_observation(workflow.current_attempt_observation)
            route = workflow.routing_decision
            if route is None:
                return True
            return (
                quota_block_for_backend(
                    quota,
                    endpoint_url=route.endpoint_url,
                    api_key_ref=route.api_key_ref,
                    model_name=model,
                )
                is not None
            )

        retry = next_customer_retry(
            workflow,
            max_retries_for=byok_backend_max_retries,
            is_blocked=is_blocked,
            provider_said_do_not_retry=provider_said_do_not_retry,
            failures=workflow.customer_model_failures,
        )
        if retry is None:
            return None
        self._bank_attempt_spend(
            workflow,
            cost_usd=attempt_cost_usd,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
        )
        workflow.inference_content = None
        workflow.inference_model_used = None
        workflow.inference_provider_reported_cost_usd = None
        workflow.inference_finish_reason = EnumProviderFinishReason.ABSENT
        workflow.inference_intent_in_flight = False
        workflow.routing_decision = None
        self._advance(workflow, EnumDelegationState.ROUTED)
        if isinstance(retry, ModelRoutingDecision):
            return list(self.handle_routing_decision(retry))
        return [retry]

    def _maybe_retry_local(
        self,
        workflow: DelegationWorkflowState,
        attempt_cost_usd: float,
        *,
        cause: EnumEscalationCause = EnumEscalationCause.QUALITY_GATE_REFUSED,
    ) -> list[BaseModel] | None:
        """Retry the SAME free tier before escalating off it (OMN-14234, best-of-N).

        OMN-21213: the escalation decision node reads whether ``cause`` retries
        from the class's declared lists, with the free tier's ``max_retries`` as
        the rung's retry budget.

        The local coder is non-deterministic: a single trivial refactor scored
        0.8 / 0.64 / 1.0 across three runs at the 0.85 bar (OMN-14234 live
        evidence), so ~2/3 of first drafts escalated to a PAID tier despite local
        inference being $0. Before escalating off a FREE tier this retries the SAME
        tier up to its contract-declared ``max_retries`` budget (routing_tiers.yaml;
        local=2, so 1 initial + 2 retries = 3 $0 drafts), so the workflow accepts
        the first draft that clears the gate on re-route.

        Fail-closed: only a FREE tier (``is_free_tier``) is retried, and only while
        its per-tier budget remains — a paid tier, or an exhausted budget, returns
        ``None`` so the caller runs the normal tier escalation. A retry re-routes to
        the SAME tier (``min_tier_name`` pinned) via GATE_EVALUATED -> ROUTED; it
        does NOT increment ``escalation_count`` and emits NO escalation event,
        because a same-tier retry is not a tier escalation. The rejected draft's
        (typically $0) spend is banked into the cumulative totals so cost/token
        accounting stays honest across every draft, mirroring the escalation
        branch's ``_bank_attempt_spend``.
        """
        tier = workflow.current_tier_name
        if tier is None or not is_free_tier(tier):
            return None
        # Per-tier budget: reset the counter when a real escalation moved the
        # workflow onto a different tier, so each free tier gets its own best-of-N
        # budget rather than sharing one global count.
        if workflow.local_retry_tier != tier:
            workflow.local_retry_tier = tier
            workflow.local_retry_count = 0
        task_type = workflow.request.task_type if workflow.request is not None else None
        if task_type is None:
            if (
                cause is not EnumEscalationCause.QUALITY_GATE_REFUSED
                or workflow.local_retry_count >= tier_max_retries(tier)
            ):
                return None
        elif (
            self._escalation_decider.decide_transition(
                ModelTransitionDecisionRequest(
                    cause=cause,
                    transitions=resolve_task_class_transitions(task_type),
                    retries_on_rung=workflow.local_retry_count,
                    rung_retry_budget=tier_max_retries(tier),
                )
            ).kind
            is not EnumTransitionKind.RETRY
        ):
            return None
        workflow.local_retry_count += 1

        # OMN-23329: a lead rung (the small local model placed first in its tier)
        # that missed the quality gate is not retried on itself. Excluding it for
        # the rest of this workflow lands the retry on the tier's next rung.
        # OMN-15808: a lead rung the caller pinned stays routable, because the
        # pinned run has no other rung to land on.
        decision_in_flight = workflow.routing_decision
        missed_ref = (
            decision_in_flight.selected_backend_ref
            if decision_in_flight is not None
            else ""
        )
        if (
            cause is EnumEscalationCause.QUALITY_GATE_REFUSED
            and missed_ref
            and missed_ref in lead_backend_refs()
            and missed_ref != _pinned_backend_ref(workflow)
            and missed_ref not in workflow.transport_failed_backend_refs
            # OMN-18925: a first miss of a length limit is asked again of the
            # same model, now told the limit and its count, before a slower one.
            and not (
                workflow.reask_limits
                and sum(
                    attempt.model_used == workflow.inference_model_used
                    for attempt in workflow.escalation_history
                )
                == 1
            )
        ):
            workflow.transport_failed_backend_refs = (
                *workflow.transport_failed_backend_refs,
                missed_ref,
            )

        # Bank this rejected draft's spend + served tokens BEFORE the inference
        # reset below discards ``workflow.inference_*``. For a free tier the cost is
        # $0, but banking keeps the cumulative token/cost accounting identical to
        # the escalation path (the terminal re-prices only the FINAL draft's tokens
        # and adds the cumulative prior spend).
        self._bank_attempt_spend(
            workflow,
            cost_usd=attempt_cost_usd,
            prompt_tokens=workflow.inference_prompt_tokens,
            completion_tokens=workflow.inference_completion_tokens,
        )

        # Re-route to the SAME tier: GATE_EVALUATED -> ROUTED, reset inference state
        # so ``handle_routing_decision`` re-dispatches a fresh draft on re-entry.
        workflow.inference_content = None
        workflow.inference_model_used = None
        workflow.inference_provider_reported_cost_usd = None
        workflow.inference_finish_reason = EnumProviderFinishReason.ABSENT
        workflow.inference_intent_in_flight = False
        workflow.routing_decision = None
        self._advance(workflow, EnumDelegationState.ROUTED)
        assert workflow.request is not None
        return [
            # OMN-19215: a quality retry after transport failover must retain
            # the unavailable same-model rung's routing exclusion. The set holds
            # only backends whose call failed in transport on this workflow, so
            # it is empty when none did; the escalation intents carry the same set.
            ModelRoutingIntent(
                payload=workflow.request,
                min_tier_name=tier,
                excluded_backend_refs=tuple(
                    sorted(workflow.transport_failed_backend_refs)
                ),
            ),
        ]

    def _build_escalation_event(
        self,
        workflow: DelegationWorkflowState,
        *,
        failure_class: EnumDelegationFailureClass,
        escalation_reason: str,
        model_id: str | None = None,
    ) -> ModelLlmDelegationEscalationTriggeredEvent:
        """Build the typed escalation proof for the escalation decision (OMN-13140).

        Emitted from the orchestrator's escalation branches — the only surface
        holding the full escalation decision state (the resolved fallback verdict,
        the routable next tier, ``escalation_count``, ``current_tier_name``, the
        escalating model). ``attempt_number`` is the in-tier attempt number for
        the failing model BEFORE the count is incremented for the next tier, so it
        is always >= 1. ``next_model_id`` is None here: only the next *tier* is
        resolved at this point; the routing reducer resolves the concrete next
        model on the re-route. The concrete escalating model is carried in
        ``model_id``.

        The returned event is published to the contract-declared escalation topic
        by the runtime DispatchResultApplier (publish_topics + published_events),
        never by this handler directly — orchestrators emit, they do not publish.
        """
        assert workflow.request is not None
        resolved_model_id = (
            model_id
            if model_id is not None
            else (workflow.inference_model_used or "unknown")
        )
        correlation_id = str(workflow.correlation_id)
        return ModelLlmDelegationEscalationTriggeredEvent(
            correlation_id=correlation_id,
            causation_id=correlation_id,
            request_id=correlation_id,
            task_type=workflow.request.task_type,
            task_id=None,
            model_id=resolved_model_id,
            attempt_number=workflow.escalation_count + 1,
            failure_class=failure_class,
            escalation_reason=escalation_reason,
            next_model_id=None,
            created_at=datetime.now(UTC),
        )

    @staticmethod
    def _bank_answered_draft(workflow: DelegationWorkflowState) -> None:
        """Retain the highest gate score; the earliest rung wins equal scores."""
        attempt = workflow.escalation_history[-1]
        content = workflow.inference_content
        if not content or attempt.truncated:
            return
        best = workflow.best_answered_draft
        if best is not None and attempt.quality_score <= best.gate_score:
            return
        workflow.best_answered_draft = ModelAnsweredDraft(
            content=content,
            gate_score=attempt.quality_score,
            attempt_index=len(workflow.escalation_history) - 1,
            tier=attempt.tier_name,
            backend_ref=attempt.backend_ref,
        )

    @staticmethod
    def _record_accepted_attempt(
        workflow: DelegationWorkflowState,
        attempt: ModelDelegationEscalationAttempt,
    ) -> None:
        """Append the WINNING rung to ``escalation_history`` (OMN-16932).

        ``_record_escalation_attempt`` records rejections and banks their metered
        spend. This records the accepted attempt and banks NOTHING: the winning
        rung's served tokens and measured cost are already the terminal's
        top-level values, and ``prior_attempt_cost_usd`` /
        ``cumulative_attempt_cost`` are the sum over the rungs the ladder
        ABANDONED. Pricing the winner here as well would double-count it in
        every consumer that re-derives the total from ``attempts[]`` plus the
        top-level row (the projection contract at ``_emit_terminal`` says it
        does exactly that), so the appended row deliberately carries the model's
        zero token/cost defaults and exists for its verdict, not its price.

        Recorded because the event log previously had no representation at all
        for "the ladder stopped here": an accepted terminal carried
        ``attempts: []`` and the only rungs ever named were the abandoned ones.
        """
        workflow.escalation_history.append(
            HandlerDelegationWorkflow._with_secret_ref(
                workflow,
                HandlerDelegationWorkflow._with_provider_facts(
                    workflow,
                    HandlerDelegationWorkflow._with_backend_ref(workflow, attempt),
                ),
            )
        )

    @staticmethod
    def _with_secret_ref(
        workflow: DelegationWorkflowState,
        attempt: ModelDelegationEscalationAttempt,
    ) -> ModelDelegationEscalationAttempt:
        """Stamp the customer key this attempt proved it used (OMN-19996).

        The deployed delegation terminal has no secret_ref field, so the key a
        rung ran on rides on its own escalation_history row, where the
        delegate-skill runtime port reads it. Consumed here, so a later attempt
        cannot inherit it. Every proof recorded since the last row belongs to
        this rung (a compliance repair stays on the same route and key), so the
        row names the most recent one and all are consumed.
        """
        if not workflow.proven_attempt_refs:
            return attempt
        ref = next(reversed(workflow.proven_attempt_refs.values()))
        workflow.proven_attempt_refs.clear()
        if attempt.secret_ref is not None:
            return attempt
        return attempt.model_copy(update={"secret_ref": ref})

    @staticmethod
    def _with_provider_facts(
        workflow: DelegationWorkflowState,
        attempt: ModelDelegationEscalationAttempt,
    ) -> ModelDelegationEscalationAttempt:
        """Stamp provider, status, code and failure class onto the attempt (OMN-20154).

        The facts are those of the response this attempt is being recorded
        for. A rung that answered but was not accepted is a quality-gate
        failure; the accepted rung carries no failure class. The facts are
        consumed here so a later attempt cannot inherit them.
        """
        facts = workflow.current_attempt_provider
        workflow.current_attempt_provider = None
        if facts is None:
            return attempt
        failure_class = facts.failure_class
        if (
            failure_class is None
            and attempt.acceptance_decision
            is not EnumDelegationAcceptanceDecision.ACCEPT
        ):
            failure_class = EnumDelegationFailureClass.QUALITY_GATE_FAILED.value
        return attempt.model_copy(
            update={
                "provider_id": attempt.provider_id or facts.provider_id,
                "host": attempt.host or facts.host,
                "http_status": attempt.http_status or facts.http_status,
                "provider_code": attempt.provider_code or facts.provider_code,
                "failure_class": attempt.failure_class or failure_class,
            }
        )

    @staticmethod
    def _with_backend_ref(
        workflow: DelegationWorkflowState,
        attempt: ModelDelegationEscalationAttempt,
    ) -> ModelDelegationEscalationAttempt:
        """Stamp the decision's backend key onto the attempt (OMN-19234).

        Both record helpers funnel through here, so every rung in
        ``escalation_history`` names the backend that served it and not only
        the model-id hash in ``routing_decision_id``.
        """
        if attempt.backend_ref is not None or workflow.routing_decision is None:
            return attempt
        backend_ref = (workflow.routing_decision.selected_backend_ref or "").strip()
        if not backend_ref:
            return attempt
        return attempt.model_copy(update={"backend_ref": backend_ref})

    @staticmethod
    def _acceptance_decision(
        *,
        pre_filter_rejected: bool,
        gate_passed: bool,
        judge_unavailable_floor: bool = False,
        score_below_required_bar: bool,
        no_rung_can_satisfy: bool = False,
    ) -> tuple[EnumDelegationAcceptanceDecision, EnumDelegationAcceptanceReason]:
        """Derive the TYPED accept/climb decision from the acceptance expression.

        OMN-16932. ``quality_accepted`` below is the whole decision::

            quality_accepted = (
                not pre_filter_rejected
                and result.passed
                and not score_below_required_bar
            )

        The orchestrator has always evaluated it and never recorded it. A reader
        of the event log could learn "it climbed" only by noticing a later
        provider call, which is why a free local rung being abandoned three
        times in a row stayed invisible until it surfaced as two metered 429s
        (dev lane, 2026-08-30, correlation cf245cad).

        This derives the decision and its reason from the SAME booleans the
        expression uses, so the recorded reason cannot drift from the branch that
        was actually taken — there is no second place where a reason is composed
        by hand. Precedence matches the expression: the deterministic floor
        short-circuits, then the acceptance criteria, then the numeric bar (the
        OMN-15464 three-way split, now typed).

        OMN-19016 adds the fifth input, and it is not a fifth cause: it changes
        the DECISION on the acceptance-criteria branch from ``CLIMB`` to
        ``TERMINATE`` when the gate reports the veto as a deterministic function
        of the response's shape. The reason is unchanged, because the cause is
        unchanged — what changes is that the ladder stops, so recording
        ``CLIMB`` there would describe a climb that never happens.
        """
        if pre_filter_rejected:
            return (
                EnumDelegationAcceptanceDecision.TERMINATE
                if no_rung_can_satisfy
                else EnumDelegationAcceptanceDecision.CLIMB,
                EnumDelegationAcceptanceReason.DETERMINISTIC_FLOOR_FAILED,
            )
        if not gate_passed:
            return (
                EnumDelegationAcceptanceDecision.TERMINATE
                if no_rung_can_satisfy
                else EnumDelegationAcceptanceDecision.CLIMB,
                EnumDelegationAcceptanceReason.ACCEPTANCE_CRITERIA_FAILED,
            )
        if judge_unavailable_floor:
            return (
                EnumDelegationAcceptanceDecision.ACCEPT,
                EnumDelegationAcceptanceReason.JUDGE_UNAVAILABLE_DETERMINISTIC_FLOOR,
            )
        if score_below_required_bar:
            return (
                EnumDelegationAcceptanceDecision.CLIMB,
                EnumDelegationAcceptanceReason.SCORE_BELOW_REQUIRED_BAR,
            )
        return (
            EnumDelegationAcceptanceDecision.ACCEPT,
            EnumDelegationAcceptanceReason.QUALITY_BAR_MET,
        )

    @staticmethod
    def _score_vs_bar_reason(
        result: ModelQualityGateResult,
        required_bar_authority: RequiredBarAuthority,
        *,
        pre_filter_rejected: bool,
    ) -> str:
        """Compose a rejection reason whose LABEL matches the actual cause.

        OMN-15464. ``handle_gate_result`` rejects on THREE independent causes::

            quality_accepted = (
                not pre_filter_rejected            # (1) deterministic floor
                and result.passed                  # (2) acceptance criteria
                and not score_below_required_bar
            )                                      # (3) numeric bar

        This function previously emitted a BINARY label — ``pre_filter_rejected``
        or, for everything else, ``score_below_required_bar``. Cause (2) has no
        relationship to the numeric bar, so a response that CLEARED the bar but
        failed a criterion was reported as sub-bar. Observed live on the Hybrid
        Gateway canary (correlation ``8371bb34-3aa4-48d6-bdce-dffae3eb4b7f``,
        read back from the tenant-prefixed dev MSK ``delegation-failed`` topic)::

            score_below_required_bar: actual_score=0.867 required_bar=0.800
            authority_source=task_class:reasoning
            score_source=quality_gate_graded_score;
            failures=TASK_MISMATCH: failed step_by_step_explanation

        0.867 is ABOVE 0.800 — the label contradicted its own printed numbers,
        and the real cause (``step_by_step_explanation``) was demoted to a
        free-text suffix. A dashboard reading the label would report "model
        scored too low" for a response that out-scored the bar.

        The label is now three-way and the score-vs-bar comparison is carried as
        its own explicit ``score_vs_bar=`` token, so a consumer never has to
        infer the comparison from the label. Note that the ``failures=`` suffix
        is free text that can legitimately contain the word "below" (e.g.
        ``WEAK_OUTPUT: response length 42 below minimum 100``), so downstream
        checks must read the LABEL or the ``score_vs_bar=`` token — never a bare
        substring search for "below" over the whole string.

        Precedence matches the acceptance expression: a deterministic-floor
        rejection is reported first because it short-circuits the other two.
        """
        score_below_bar = result.quality_score < required_bar_authority.required_bar
        # OMN-21077: a code class's bar decides nothing, so a low score is never
        # the label; the comparison token below still states the fact.
        bar_decides = not required_bar_authority.acceptance_by_executed_tests
        if result.fail_category == "rubric_failed":
            prefix = "rubric_failed"
        elif pre_filter_rejected:
            prefix = "pre_filter_rejected"
        elif (
            score_below_bar
            and bar_decides
            # OMN-19016: a refusal scored 0.0 was not decided by the bar.
            and (result.passed or result.quality_score > 0.0)
        ):
            prefix = "score_below_required_bar"
        else:
            # Score cleared the bar; the gate rejected on an acceptance
            # criterion (``result.passed is False``). This is the branch whose
            # absence produced the 0.867-vs-0.800 lie.
            prefix = "acceptance_criteria_failed"
        detail = (
            f"{prefix}: actual_score={result.quality_score:.3f} "
            f"required_bar={required_bar_authority.required_bar:.3f} "
            f"score_vs_bar={'below_bar' if score_below_bar else 'at_or_above_bar'} "
            # The terminal's conservative redactor matches "auth" anywhere.
            # Keep the structured authority_source field; use a neutral label
            # in prose so harmless gate diagnostics survive that redactor.
            f"bar_source={required_bar_authority.authority_source} "
            f"score_source={required_bar_authority.score_source}"
            + ("" if bar_decides else " acceptance=executed_tests")
        )
        # OMN-18295. When the score CLEARED the bar and the run failed anyway,
        # the reader's first question is "then what decided?" -- and the answer
        # used to be inferable only from a free-text failure fragment. Name the
        # blocking rules outright. A `scored` rule can no longer appear here at
        # all: it does not veto, so it is never the decider.
        deciding = [
            evaluation.rule
            for evaluation in result.rule_evaluations
            if not evaluation.passed and evaluation.enforcement == "blocking"
        ]
        if deciding:
            detail = f"{detail} deciding_rules={','.join(deciding)}"
        if result.failure_reasons:
            return f"{detail}; failures={'; '.join(result.failure_reasons)}"
        return detail

    @staticmethod
    def _truthful_attempts_count(
        workflow: DelegationWorkflowState, *, completed: bool
    ) -> int:
        """Return the number of inference attempts this workflow actually made.

        OMN-15464. ``attempts_count`` was derived as ``escalation_count + 1``,
        but ``escalation_count`` counts TIER escalations only: OMN-14234
        same-tier retries (``_maybe_retry_local``) and OMN-14402 same-tier
        backend fallbacks deliberately do NOT increment it. Every such retry was
        therefore invisible in the terminal.

        Observed live on correlation ``8371bb34-3aa4-48d6-bdce-dffae3eb4b7f``:
        the terminal reported ``attempts_count=2`` while carrying an
        ``escalation_history`` of FOUR rejected attempts (3x ``local`` +
        1x ``cheap_cloud``) in the same payload — the event contradicted itself.

        ``escalation_history`` is the ground truth for rejected tier attempts:
        ``_record_escalation_attempt`` appends exactly one entry per rejection.
        On a failure terminal the final (terminal) tier attempt is already
        recorded; on an accepted terminal the winning attempt is added here.
        It is not, however, the only inference-call authority: schema-compliance
        repairs issue fresh calls without appending escalation history. The
        workflow's ``compliance_attempts`` counter therefore participates in the
        maximum too.

        The COMPAT stack introduces ``inference_attempt_sequence`` as the
        monotonic emitted-call authority. Read it when present so this semantics
        layer remains truthful after the stacks are composed, without declaring
        that compatibility field prematurely in this branch.

        The ``escalation_count + 1`` floor is retained so a workflow that
        escalated without recording history (e.g. the ``required_bar_missing``
        path, which terminates before any attempt is appended) can never report
        fewer attempts than it provably made, nor zero.
        """
        # OMN-16932: the winning rung is now recorded in ``escalation_history``
        # like every abandoned one, so the synthetic +1 that used to stand in for
        # it would double-count. Add it only when no ACCEPT row is present —
        # which keeps every non-gate completion path (transport terminals that
        # never reach ``handle_gate_result``) counting exactly as before.
        accept_recorded = any(
            attempt.acceptance_decision is EnumDelegationAcceptanceDecision.ACCEPT
            for attempt in workflow.escalation_history
        )
        recorded = len(workflow.escalation_history) + (
            1 if completed and not accept_recorded else 0
        )
        raw_inference_sequence = getattr(workflow, "inference_attempt_sequence", 0)
        inference_sequence = (
            raw_inference_sequence
            if isinstance(raw_inference_sequence, int)
            and not isinstance(raw_inference_sequence, bool)
            else 0
        )
        return max(
            recorded,
            workflow.escalation_count + 1,
            workflow.compliance_attempts or 1,
            inference_sequence,
        )

    @staticmethod
    def _settle_final_rung_as_terminate(workflow: DelegationWorkflowState) -> None:
        """Record the rung the ladder ended on as TERMINATE, not CLIMB (OMN-18978).

        A rung is recorded when it is judged, before the escalation decision is
        made. Called on the branches that go on to emit a terminal, it turns the
        last rung's ``climb`` into ``terminate``, because no rung followed it.
        The reason is left as recorded; only the decision changes.
        """
        history = workflow.escalation_history
        if (
            history
            and history[-1].acceptance_decision
            is EnumDelegationAcceptanceDecision.CLIMB
        ):
            history[-1] = history[-1].model_copy(
                update={
                    "acceptance_decision": EnumDelegationAcceptanceDecision.TERMINATE
                }
            )

    def _record_escalation_attempt(
        self,
        workflow: DelegationWorkflowState,
        attempt: ModelDelegationEscalationAttempt,
        *,
        prompt_tokens: int,
        completion_tokens: int,
    ) -> float:
        """Price one attempt and append it to ``escalation_history``.

        OMN-13535: the served tokens for an ATTEMPTED tier are about to be lost —
        the inference state is reset for the next tier's call right after this, so
        ``workflow.inference_*`` is overwritten. Price this attempt's served
        tokens through its serving tier's typed cost model ONCE here (the same
        ``recompute_actual_cost_and_savings`` the projection uses) and stamp the
        priced cost + served tokens onto the typed attempt record so the per-tier
        spend is durable in ``escalation_history``.

        This appends history only. Banking into the workflow's cumulative
        accumulators is done explicitly by the ESCALATION branches (via
        ``_bank_attempt_spend``) — never here — so a TERMINAL-fail attempt (which
        is re-priced by ``_emit_terminal`` from the same current-tier tokens) is
        not double-counted. Returns the measured metered cost for the caller to
        bank when it knows the attempt is non-terminal.
        """
        # OMN-25411: price the attempt at its OWN endpoint: the decision it names by
        # routing_decision_id. A different (re-issued) decision prices nothing.
        own_route = workflow.routing_decision
        own_endpoint = (
            own_route.endpoint_url
            if own_route is not None
            and attempt.routing_decision_id is not None
            and attempt.routing_decision_id == own_route.selected_backend_id
            else None
        )
        measurement = self._measure_terminal_cost(
            tier_name=attempt.tier_name,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            premium_counterfactual=None,
            endpoint_url=own_endpoint,
            model_id=attempt.model_used,
            reported_cost_usd=(
                workflow.inference_provider_reported_cost_usd
                if own_endpoint is not None
                and workflow.inference_model_used == attempt.model_used
                else None
            ),
        )
        priced_attempt = attempt.model_copy(
            update={
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "cost_usd": measurement.cash_cost_usd,
            }
        )
        workflow.escalation_history.append(
            self._with_secret_ref(
                workflow,
                self._with_provider_facts(
                    workflow, self._with_backend_ref(workflow, priced_attempt)
                ),
            )
        )
        recorded = workflow.escalation_history[-1]
        workflow.priced_attempt_call = ModelCloudUsageCall(
            model_id=recorded.model_used,
            backend=_usage_backend(
                recorded.backend_ref, recorded.model_used, recorded.tier_name
            ),
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            cost_usd=measurement.cash_cost_usd,
            usage_source=_usage_source(
                measurement,
                served_tokens=prompt_tokens + completion_tokens,
                model_id=recorded.model_used,
            ),
        )
        return measurement.cash_cost_usd

    @staticmethod
    def _bank_attempt_spend(
        workflow: DelegationWorkflowState,
        *,
        cost_usd: float,
        prompt_tokens: int,
        completion_tokens: int,
    ) -> None:
        """Add a non-terminal attempt's metered spend to the cumulative totals.

        OMN-13535: called only on the ESCALATION branches (the attempt ran, was
        rejected/failed, and a NEXT tier will run). The terminal reports
        ``final_tier_cost + cumulative`` so a metered tier that was attempted then
        escalated past still contributes its real cost to the projection row.
        """
        if prompt_tokens + completion_tokens > 0 and workflow.escalation_history:
            workflow.last_served_attempt = workflow.escalation_history[-1]
            workflow.last_served_routing_decision = workflow.routing_decision
        workflow.last_tried_routing_decision = workflow.routing_decision
        workflow.cumulative_attempt_cost_usd += cost_usd
        workflow.cumulative_attempt_prompt_tokens += prompt_tokens
        workflow.cumulative_attempt_completion_tokens += completion_tokens
        # OMN-27474 r6 G5: the banked attempt's model call is a prior usage call.
        if workflow.priced_attempt_call is not None:
            workflow.banked_usage_calls.append(workflow.priced_attempt_call)
            workflow.priced_attempt_call = None

    @staticmethod
    def _measure_terminal_cost(
        *,
        tier_name: str,
        prompt_tokens: int,
        completion_tokens: int,
        premium_counterfactual: ModelPremiumCounterfactual | None,
        endpoint_url: str | None,
        model_id: str,
        reported_cost_usd: Decimal | None = None,
    ) -> ModelActualCostMeasurement:
        """Measure a terminal event's actual cost from the typed tier cost model.

        OMN-13396. The terminal-event construction points (delegate-skill-terminal
        compat events + the baseline intent) previously hardcoded ``cost_usd=0.0``,
        so the live delegation/SEA chain persisted a zero actual cost and the
        savings number was ``counterfactual - 0`` — the full counterfactual,
        overstated by the serving tier's real (non-zero, for metered) cost.

        This mirrors the projection's ``_measure_actual_cost`` exactly by reusing
        the SAME canonical computation (``recompute_actual_cost_and_savings``):
        the serving tier's typed cost model (``ModelTierCost`` /
        ``EnumTierCostType`` from OMN-13234) resolved by tier name from the
        canonical routing registry, priced against the measured token counts —
        ``free_local`` → 0.0, ``metered`` → ``rate_per_1k_usd * tokens / 1000``.
        No parallel formula, no hardcoded 0.0.

        OMN-24874: ``tenant_overlay`` (own key, no registry cost model) is priced from the
        declared per-1M price, booked ``metered``; any other case keeps the measurement.
        """
        measurement = recompute_actual_cost_and_savings(
            tier_name=tier_name,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            premium_counterfactual=premium_counterfactual,
        )
        if (
            tier_name != TENANT_OVERLAY_TIER_NAME
            or measurement.cost_measurement_source != "no_cost_model"
        ):
            return measurement
        # OMN-27474 r6 (pricing decision 2026-12-19): the charge the provider itself stated for the call
        # is the measured price, ahead of the declared catalogue price. No charge, or a stated 0, leaves
        # the declared price (or none) in place: $0 is measured only on a route declared free or local.
        if reported_cost_usd is not None and reported_cost_usd > 0:
            return HandlerDelegationWorkflow._metered_measurement(
                measurement,
                cash=round(float(reported_cost_usd), 10),
                premium_counterfactual=premium_counterfactual,
            )
        declared = byok_declared_price_per_1m(endpoint_url, model_id)
        if declared is None:
            return measurement
        price_in, price_out = declared
        cash = round(
            float(
                (
                    Decimal(prompt_tokens) * price_in
                    + Decimal(completion_tokens) * price_out
                )
                / Decimal(1_000_000)
            ),
            10,
        )
        if cash <= 0:  # no declared price, or no tokens served: the measurement stands
            # OMN-27474 AC38 (operator ruling 2026-12-24): a model id ending ":free"
            # that the catalogue declares at $0 and that served tokens is a measured
            # $0, as the projection books the same call (metered at the declared
            # price) and priced_spend prices its runs row.
            if (
                price_in == 0
                and price_out == 0
                and prompt_tokens + completion_tokens > 0
                and model_id.strip().casefold().endswith(":free")
            ):
                return HandlerDelegationWorkflow._metered_measurement(
                    measurement,
                    cash=0.0,
                    premium_counterfactual=premium_counterfactual,
                )
            return measurement
        return HandlerDelegationWorkflow._metered_measurement(
            measurement, cash=cash, premium_counterfactual=premium_counterfactual
        )

    @staticmethod
    def _metered_measurement(
        measurement: ModelActualCostMeasurement,
        *,
        cash: float,
        premium_counterfactual: ModelPremiumCounterfactual | None,
    ) -> ModelActualCostMeasurement:
        """A customer-key call booked ``metered`` at ``cash``, with the saving against the counterfactual."""
        savings = (
            0.0
            if premium_counterfactual is None
            else float(
                premium_counterfactual.counterfactual_cost_usd - Decimal(str(cash))
            )
        )
        return measurement.model_copy(
            update={
                "cash_cost_usd": cash,
                "cost_savings_usd": savings,
                "cost_tier_type": "metered",
                "cost_measurement_source": "metered",
            }
        )

    @staticmethod
    def _routing_tiers_hash() -> str | None:
        """SHA-256 of routing_tiers.yaml for replay determinism.

        OMN-15628 (round 3). This previously re-derived the config path with its
        own ``Path(__file__).parent`` walk — ``.parent`` **x5**, which from
        ``.../nodes/node_delegation_orchestrator/handlers/`` lands on ``src`` and
        yields ``src/configs/routing_tiers.yaml``: a path that does not exist in
        this repo (the one packaged tiers file is ``src/omnimarket/configs/``).
        It also never read the ``DELEGATION_ROUTING_TIERS_PATH`` env pin that the
        routing authority treats as binding. Both defects made this return
        ``None`` unconditionally, nulling the replay-provenance field on every
        terminal ``ModelDelegationResult``.

        The path is now resolved through the shared, non-node
        :mod:`omnimarket.handlers.routing.routing_tiers_path` —
        :func:`resolve_routing_tiers_path` (env pin first, then the packaged
        file, OMN-16200). That module is the single derivation this surface and
        the routing authority both read, so no ``.parent`` arithmetic is
        re-derived here and the two cannot drift again.
        """
        config_path = resolve_routing_tiers_path()
        try:
            content = config_path.read_bytes()
        except OSError:
            return None
        # OMN-19215: the ladder routing runs on is the tiers file PLUS any
        # bifrost backend placements mirrored into it, so the hash covers both.
        # With no placement it is the file's sha256, byte for byte as before. A
        # bifrost contract that cannot be read leaves the ladder unknown, which
        # is None rather than a hash of the file alone.
        try:
            placements = placement_digest(load_bound_bifrost_placements())
        except (FileNotFoundError, ValueError, yaml.YAMLError):
            return None
        if placements is not None:
            content += b"\0backend-placements\0" + placements.encode()
        return hashlib.sha256(content).hexdigest()

    @staticmethod
    def _escalation_config_hash() -> str | None:
        """SHA-256 of the task-class contract for replay determinism (OMN-17802).

        The escalation ladder a run climbed is declared in the task-class
        contract -- ``escalation_policy.max_escalations`` is read from exactly
        this file by ``resolve_task_class_max_escalations``, and the required
        quality bar the terminal reports is resolved from it too. Hashing it is
        therefore the honest answer to "which escalation configuration was in
        force", and it is resolved through the SAME
        ``TASK_CLASS_CONTRACT_PATH``-aware resolver the routing authority reads,
        so the two cannot name different files.

        The v1 terminal has always carried ``None`` here and continues to: this
        is read by the v2 builder only, which requires the field. Degrading to
        ``None`` on an unreadable or absent file mirrors
        ``_routing_tiers_hash`` -- a provenance record on an already-produced
        result never aborts the workflow.
        """
        try:
            config_path, _ = resolve_path_config(
                TASK_CLASS_CONTRACT_PATH_ENV_KEY,
                TASK_CLASS_CONTRACT_PACKAGED_DEFAULT_PATH,
            )
        except ValueError:
            config_path = TASK_CLASS_CONTRACT_PACKAGED_DEFAULT_PATH
        try:
            content = config_path.read_bytes()
        except OSError:
            return None
        return hashlib.sha256(content).hexdigest()

    @staticmethod
    def _hoist_metered_history_tier(
        escalation_history: tuple[dict[str, object], ...],
    ) -> _HoistedTierCost | None:
        """Find the winning (last) metered ``escalation_history`` tier and re-price it.

        OMN-13408 emitter hoist. Scans ``escalation_history`` from the END
        (the winning/last attempt the FAILED terminal exhausted on) for the first
        entry whose tier name + served tokens re-price to a metered cost > 0
        through the canonical ``recompute_actual_cost_and_savings``. Returns the
        re-priced measurement plus the served tokens, or ``None`` when no metered
        tier with served tokens exists (e.g. a free_local-only ladder — the
        terminal honestly stays 0).

        The per-attempt ``cost_usd`` stamped in history is NOT trusted as the
        top-level value; the cost is re-derived from tier + tokens so one
        canonical formula owns the authoritative top-level cost.
        """
        for entry in reversed(escalation_history):
            tier_name = entry.get("tier_name")
            if not isinstance(tier_name, str) or not tier_name:
                continue
            prompt_tokens = entry.get("prompt_tokens")
            completion_tokens = entry.get("completion_tokens")
            if not isinstance(prompt_tokens, int) or not isinstance(
                completion_tokens, int
            ):
                continue
            if prompt_tokens <= 0 and completion_tokens <= 0:
                continue
            measurement = recompute_actual_cost_and_savings(
                tier_name=tier_name,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                premium_counterfactual=None,
            )
            if measurement.cash_cost_usd > 0.0:
                model_used = entry.get("model_used")
                return _HoistedTierCost(
                    measurement=measurement,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    model_used=model_used
                    if isinstance(model_used, str) and model_used
                    else None,
                )
        return None

    def _emit_terminal(self, inputs: TerminalEmissionInputs) -> list[BaseModel]:
        """ONE builder for the single canonical terminal event (OMN-13629).

        This is the sole construction site for the canonical terminal —
        ``ModelDelegationCompleted`` or ``ModelDelegationFailed`` (both thin,
        no-new-fields subclasses of ``ModelDelegationResult``) per
        ``inputs.completed`` (OMN-14600, canonical two-class split — executes
        OMN-14403 A1: the bespoke ``ModelDelegationEventEnvelope`` carrier is
        no longer used; the terminal is a bare class emit like every other
        intent this handler emits, resolved to its topic by class name
        alone). Cost is measured exactly once here from the inputs' token
        counts + serving tier.

        OMN-13629 (WS-F Phase 1): the legacy compat ``ModelTaskDelegatedEvent``
        co-writer (``task-delegated.v1``) was DELETED. A single terminal outcome
        now emits a single canonical event — collapsing the two-co-writers-of-one
        -row shim that drove the OMN-13408 / 13335 / 13475 / 13535 divergence bug
        class. The savings + delegation projections consume the canonical
        ``delegation-{completed,failed}.v1`` directly (no compat hop), so there is
        no second wire path that could carry a divergent cost or token count.

        The OMN-13335 ``max(0.0, …)`` clamp below is retained as an HONEST VALUE
        FLOOR, not a crash-avoidance shim: ``ModelDelegationResult`` does not
        surface a ``ge=0`` savings field, so a negative subtraction no longer
        crashes terminal construction. The clamp now only keeps a derived saving
        from going negative on an escalation that burned metered budget — that
        spend is already captured in ``cumulative_attempt_cost``; a negative
        "saving" would be dishonest, never terminal-suppressing.
        """
        workflow = self._workflows.get(inputs.correlation_id)
        cost = self._measure_terminal_cost(
            tier_name=inputs.cost_tier_name,
            prompt_tokens=inputs.prompt_tokens,
            completion_tokens=inputs.completion_tokens,
            premium_counterfactual=inputs.premium_counterfactual,
            endpoint_url=inputs.endpoint_url,
            model_id=inputs.model_used,
            reported_cost_usd=_recorded_call_charge(workflow, inputs),
        )

        # OMN-13535: total metered spend = the FINAL tier's measured cost PLUS the
        # metered cost already banked on every PRIOR attempted tier (rejected /
        # failed inference attempts that escalated). Without this, a metered tier
        # that ran and was rejected — escalating to a cheaper/free tier — would
        # contribute $0 to the row because the terminal reflects only the final
        # accepted tier (free → 0). The per-attempt costs are also carried in
        # ``escalation_history`` so the projection can re-derive the same total.
        total_cost_usd = cost.cash_cost_usd + inputs.prior_attempt_cost_usd
        cumulative_input_tokens = (
            inputs.prompt_tokens + inputs.prior_attempt_prompt_tokens
        )
        cumulative_output_tokens = (
            inputs.completion_tokens + inputs.prior_attempt_completion_tokens
        )
        # Honest savings subtract the TOTAL spend across all tiers, not just the
        # final tier's, so an escalation that burned metered budget before landing
        # on a free tier does not overstate the saving. OMN-13335 / OMN-13629: when
        # a metered prior tier's spend exceeds the final tier's counterfactual
        # saving (e.g. a FAILED / escalation-exhausted terminal whose final tier
        # carries no premium counterfactual, so ``cost.cost_savings_usd == 0.0``),
        # this subtraction goes NEGATIVE. Savings cannot be negative — an
        # escalation that burned metered budget did not "save" negative money; that
        # spend is already captured in ``cumulative_attempt_cost``. Clamp to the
        # honest floor of 0.0 so the derived saving is an honest non-negative
        # value. (Pre-OMN-13629 the legacy ``ModelTaskDelegatedEvent.cost_savings_usd``
        # pinned ``ge=0.0`` and a negative value crashed terminal construction,
        # suppressing the whole terminal — the silent loss live-proven by CID
        # 67d2bfc8. The compat event is gone, so the clamp is now a value floor,
        # never terminal-suppressing.)
        total_savings_usd = max(
            0.0, cost.cost_savings_usd - inputs.prior_attempt_cost_usd
        )

        # The served tokens the canonical terminal reports. Defaults to the
        # top-level inputs; overridden by the hoist below on the residual
        # null-top-level FAILED shape.
        served_input_tokens = inputs.prompt_tokens
        served_output_tokens = inputs.completion_tokens
        served_total_tokens = inputs.total_tokens
        hoisted: _HoistedTierCost | None = None

        # OMN-13408 (emitter hoist): on a FAILED terminal whose TOP-LEVEL cost,
        # tokens, and serving tier all resolved to null/zero — the residual shape
        # live-proven by clean-room CID 1f969398 (dev lane 2026-06-24), where the
        # real metered spend survived ONLY in ``escalation_history`` because the
        # workflow's ``current_tier_name`` / ``inference_*`` were not intact at
        # terminal-build time — hoist the winning (last) metered escalation_history
        # tier's measured cost + serving tier + served tokens into the top-level.
        #
        # This REPLACES the zero with the already-priced authoritative value once;
        # it never re-adds, so the OMN-13535 no-double-count invariant holds. It
        # only fires when the measured top-level total is 0 AND no served tokens
        # were carried up — i.e. exactly the bug condition. When the intact path
        # already populated the top level (cost > 0 or tokens > 0), the hoist is a
        # no-op and the authoritative summed total is preserved verbatim. A
        # free_local-only history has no metered winner to hoist, so the terminal
        # honestly stays 0 by the cost model.
        if (
            not inputs.completed
            and total_cost_usd <= 0.0
            and cumulative_input_tokens == 0
            and cumulative_output_tokens == 0
        ):
            hoisted = self._hoist_metered_history_tier(inputs.escalation_history)
            if hoisted is not None:
                cost = hoisted.measurement
                total_cost_usd = cost.cash_cost_usd
                served_input_tokens = hoisted.prompt_tokens
                served_output_tokens = hoisted.completion_tokens
                # Reconcile the canonical wire invariant (total == prompt +
                # completion) against the hoisted served tokens — the residual
                # shape carried total_tokens=0, which would violate the DTO.
                served_total_tokens = served_input_tokens + served_output_tokens
                cumulative_input_tokens = served_input_tokens
                cumulative_output_tokens = served_output_tokens
                # No counterfactual on the failure path -> savings stays 0 (never
                # counterfactual-minus-0); the hoisted measurement already has
                # cost_savings_usd == 0.0 (premium_counterfactual=None below).
                total_savings_usd = cost.cost_savings_usd

        # OMN-14600: the terminal class ITSELF names the outcome — construct
        # ModelDelegationCompleted or ModelDelegationFailed directly (both
        # thin subclasses of ModelDelegationResult, identical flat wire
        # shape) so class-name -> topic routing (_outbox_topic_for /
        # DispatchResultApplier._resolve_mapped_output_topic) disambiguates
        # completed vs failed without any embedded-topic carrier.
        _terminal_cls = (
            ModelDelegationCompleted if inputs.completed else ModelDelegationFailed
        )
        # OMN-27599: routing says in its rationale that the tenant's connected
        # machine was away; a completed terminal repeats that as a scored rule
        # that did not pass, so the answer does not stand in silence.
        rule_evaluations = inputs.rule_evaluations
        rationale = (
            workflow.routing_decision.rationale
            if workflow is not None and workflow.routing_decision is not None
            else ""
        )
        _, _, away = rationale.partition(OWN_MACHINE_AWAY_MARKER)
        if inputs.completed and away:
            rule_evaluations = (
                *rule_evaluations,
                ModelQualityRuleEvaluation(
                    rule=OWN_MACHINE_AWAY_RULE,
                    enforcement="scored",
                    passed=False,
                    detail=away,
                ),
            )
        # OMN-28736: when no model answered, the failed terminal says it in its reason.
        if (
            inputs.completed
            and workflow is not None
            and workflow.routing_decision is not None
        ):
            without_answer = CUSTOMER_MODEL_LIST.without_answer(
                workflow.customer_model_failures,
                answered_by=workflow.routing_decision.selected_model,
            )
            if without_answer is not None:
                rule_evaluations = (*rule_evaluations, without_answer)
        run_facts = _terminal_run_facts(workflow, inputs)
        try:
            delegation_result = _terminal_cls(
                **run_facts,
                correlation_id=inputs.correlation_id,
                task_type=inputs.task_type,
                model_used=inputs.model_used,
                endpoint_url=inputs.endpoint_url,
                content=inputs.content,
                quality_passed=inputs.quality_passed,
                quality_score=inputs.quality_score,
                operational_outcome=inputs.operational_outcome,
                content_verdict=inputs.content_verdict,
                required_quality_bar=inputs.required_quality_bar,
                score_vs_required_bar=inputs.score_vs_required_bar,
                failed_acceptance_criteria=inputs.failed_acceptance_criteria,
                rule_evaluations=rule_evaluations,
                latency_ms=inputs.latency_ms,
                prompt_tokens=served_input_tokens,
                completion_tokens=served_output_tokens,
                total_tokens=served_total_tokens,
                fallback_to_claude=inputs.fallback_to_claude,
                failure_reason=inputs.failure_reason,
                tokens_to_compliance=inputs.tokens_to_compliance,
                compliance_attempts=inputs.compliance_attempts,
                escalation_count=inputs.escalation_count,
                escalation_history=inputs.escalation_history,
                terminal_failure_reason=inputs.terminal_failure_reason,
                terminal_failure_cause=inputs.terminal_failure_cause,
                routing_tiers_hash=inputs.routing_tiers_hash,
                escalation_config_hash=inputs.escalation_config_hash,
                attempts_count=inputs.attempts_count,
                # Cumulative spend across ALL attempted tiers (OMN-13535) — the final
                # tier's measured cost plus the prior attempts' banked metered cost.
                cumulative_attempt_cost=total_cost_usd,
                cumulative_input_tokens=cumulative_input_tokens,
                cumulative_output_tokens=cumulative_output_tokens,
                final_attempt_cost=cost.cash_cost_usd,
                # OMN-13644: persist the context-pack hash (captured at acceptance,
                # threaded through TerminalEmissionInputs) onto the canonical terminal
                # so COMPLETED and FAILED/ESCALATED rows both carry it. '' is the
                # honest OFF-arm default (no context pack supplied).
                context_pack_hash=inputs.context_pack_hash,
                # OMN-13649: carry the AUTHORITATIVE serving tier onto the canonical
                # terminal. ``cost.cost_tier_name`` is the tier the cost was measured
                # against — ``inputs.cost_tier_name`` (= ``workflow.current_tier_name``)
                # on the normal path, or the hoisted metered tier on the residual
                # null-top-level FAILED shape. The projection persists this directly
                # instead of reconstructing the tier from the model name, so the
                # dashboard reads tier from the projection (deletes modelTier.ts).
                cost_tier_name=cost.cost_tier_name,
                # OMN-14058 (OPERATOR-ACCEPTED INTERIM): tenant identity pinned at
                # request-acceptance, carried through TerminalEmissionInputs onto
                # every terminal shape (completed / failed / agent-lifecycle).
                tenant_id=inputs.tenant_id,
                # OMN-18196: the durable answer to "whose credential paid for this".
                # Axiom 9 forbids a customer route binding a house credential; until
                # this field landed, nothing signed by the platform recorded which
                # one served a run, so the prohibition could not be audited after
                # the fact. Stamped from the effect boundary's resolution, never
                # from the model name -- the same model is reachable on both.
                route=inputs.route,
                provider=inputs.provider,
                credential_source=inputs.credential_source,
                **_provider_generation_id_field(
                    _terminal_cls, inputs.provider_generation_id
                ),
                response_contract_evidence=inputs.response_contract_evidence,
                output_refusal=inputs.output_refusal,
                preamble_chars=inputs.preamble_chars,
                provenance=inputs.provenance,
            )
        except ValidationError as exc:
            # OMN-18978. A terminal that cannot be CONSTRUCTED used to be
            # no terminal at all: the exception propagated out of dispatch,
            # nothing was published, and the caller sat until its handler
            # budget expired and a synthesized timeout arrived carrying an
            # empty attempt list. Measured on correlation
            # e379a4b9-8fbc-4408-b277-07ec32ac1876: five rungs answered in
            # 37 seconds, then 196 seconds of silence for a run that was
            # already decided. The decision existed; only its carrier
            # failed. So the carrier degrades and the run still terminates.
            return [_unconstructible_terminal(inputs, exc)]

        # OMN-13629 (WS-F Phase 1): the legacy compat ``ModelTaskDelegatedEvent``
        # (``task-delegated.v1``) is no longer constructed. ``total_savings_usd``
        # remains the honest non-negative derived saving for documentation /
        # invariants but is no longer carried on a wire event — the canonical
        # ``ModelDelegationResult`` carries the cumulative spend
        # (``cumulative_attempt_cost``) + the pinned counterfactual is rebuilt by
        # the savings projection from the served tokens, so the saving is
        # re-derived downstream from the same authoritative cost/token figures.
        assert total_savings_usd >= 0.0  # honest floor invariant (OMN-13335)

        # OMN-14600 (root-cause fix, canonical two-class split — executes
        # OMN-14403 A1): the terminal is now a BARE class emit, no envelope
        # carrier and no topic var — identical to how ModelRoutingIntent /
        # ModelInferenceIntent / ModelQualityGateIntent are already emitted
        # elsewhere in this file. The PRIOR bespoke ``ModelDelegationEvent
        # Envelope{topic, payload}`` carrier's real class name never matched
        # the contract's published_events key ("DelegationEvent" covered
        # only the completed topic, ambiguous for one class on two topics)
        # once stripped by the in-row outbox's _outbox_topic_for lookup
        # (handler_wiring.py) -- every delegation completion raised
        # ModelOnexError there and stranded at COMPLETED/in_flight=true.
        # ModelDelegationCompleted / ModelDelegationFailed each resolve to
        # their OWN contract-declared topic by class name alone — no
        # embedded-topic resolution needed anywhere downstream.
        #
        # OMN-17802 (GD-2 Option 1): the concrete v2 terminal is emitted BESIDE
        # the v1 terminal in this same fan-out list, from the same
        # single-measurement facts, never instead of it and never by upcasting
        # it. Both resolve by class name to their own contract-declared topic,
        # so the two families share no topic and the class -> topic map stays
        # injective. Retiring the v1 pair is a follow-on after the live customer
        # pass, not this change.
        v2_terminal, v2_gaps = _build_v2_terminal(
            inputs,
            _TerminalV2Facts(
                cost_tier_name=cost.cost_tier_name,
                prompt_tokens=served_input_tokens,
                completion_tokens=served_output_tokens,
                total_tokens=served_total_tokens,
                cumulative_attempt_cost=total_cost_usd,
                cumulative_input_tokens=cumulative_input_tokens,
                cumulative_output_tokens=cumulative_output_tokens,
                final_attempt_cost=cost.cash_cost_usd,
                # Resolved here rather than read off ``inputs`` so every v2
                # terminal carries the SAME config provenance, whichever site
                # built it. The v1 terminal's own fields are untouched: several
                # sites have always left them None and this change does not
                # alter a single v1 byte.
                routing_tiers_hash=self._routing_tiers_hash(),
                escalation_config_hash=self._escalation_config_hash(),
            ),
        )
        # The usage calls go first so a terminal stays the last event of the run
        # (OMN-27474 r6 G5); the usage projection reads them off their own topic.
        usage_calls = _usage_call_events(
            workflow,
            inputs,
            cost=cost,
            served_prompt_tokens=served_input_tokens,
            served_completion_tokens=served_output_tokens,
            backend_ref=inputs.backend_ref or run_facts.get("backend_id"),
            hoisted=hoisted,
        )
        if v2_terminal is None:
            # A run whose own facts cannot be stated under the v2 contract. This
            # is recorded, counted and attributable -- never silent. The v1
            # terminal above still answers the caller, so the gap costs the
            # platform a v2 record, not a delegation.
            _logger.warning(
                "metric_name=delegation_terminal_v2_unrepresentable "
                "correlation_id=%s completed=%s missing=%s",
                inputs.correlation_id,
                inputs.completed,
                ",".join(v2_gaps),
            )
            return [*usage_calls, delegation_result]
        return [*usage_calls, delegation_result, v2_terminal]

    @staticmethod
    def _retain_last_served_usage(
        workflow: DelegationWorkflowState,
        inputs: TerminalEmissionInputs,
    ) -> TerminalEmissionInputs:
        """Keep banked usage when a failed final attempt reported no tokens."""
        last_served = workflow.last_served_attempt
        last_route = workflow.last_served_routing_decision
        if inputs.completed or inputs.total_tokens > 0 or last_served is None:
            return inputs
        return replace(
            inputs,
            model_used=last_served.model_used,
            model_name=last_served.model_used,
            endpoint_url=last_route.endpoint_url if last_route is not None else "none",
            prompt_tokens=last_served.prompt_tokens,
            completion_tokens=last_served.completion_tokens,
            total_tokens=last_served.prompt_tokens + last_served.completion_tokens,
            cost_tier_name=last_served.tier_name,
            backend_ref=last_served.backend_ref,
            # The builder prices this attempt once; remove its banked contribution.
            prior_attempt_cost_usd=inputs.prior_attempt_cost_usd - last_served.cost_usd,
            prior_attempt_prompt_tokens=(
                inputs.prior_attempt_prompt_tokens - last_served.prompt_tokens
            ),
            prior_attempt_completion_tokens=(
                inputs.prior_attempt_completion_tokens - last_served.completion_tokens
            ),
        )

    def _gate_terminal_inputs(
        self,
        workflow: DelegationWorkflowState,
        result: ModelQualityGateResult,
        elapsed_ms: int,
        tokens_to_compliance: int,
        compliance_attempts: int,
        *,
        completed: bool,
        fallback_to_claude: bool,
        failure_reason: str,
        terminal_failure_reason: str | None,
        required_bar_authority: RequiredBarAuthority | None,
        required_bar_applied: bool = True,
        terminal_failure_cause: EnumDelegationTerminalFailureCause | None = None,
    ) -> TerminalEmissionInputs:
        """Resolve a quality-gate terminal outcome into the single-source inputs.

        OMN-13475 / OMN-13629: the gate paths (completed-pass,
        required_bar_missing, and gate-failed-escalation-exhausted) all funnel
        through here so the one ``_emit_terminal`` builder produces the single
        canonical ``ModelDelegationResult`` terminal from these identical values
        — no separate or duplicate terminal construction.
        """
        assert workflow.request is not None
        assert workflow.routing_decision is not None
        assert workflow.inference_model_used is not None

        # OMN-13355: pin the premium counterfactual so cost_savings_usd
        # (= counterfactual_cost_usd - cost_usd) is auditable. Only banked on the
        # completed/accepted path; failure paths bank no saving (None).
        premium_counterfactual = (
            build_premium_counterfactual(
                prompt_tokens=workflow.inference_prompt_tokens,
                completion_tokens=workflow.inference_completion_tokens,
            )
            if completed
            else None
        )

        content, history_dicts = _terminal_response_fields(
            workflow,
            workflow.inference_content or "",
            current_answer_recorded=(
                not completed and required_bar_authority is not None
            ),
            retain_best=not completed,
        )
        # OMN-15539: a judge-unavailable deterministic-floor completion does not
        # apply the combined score bar. The judge contribution required to make
        # that bar reachable was absent, so carrying the combined bar together
        # with BELOW_BAR + quality_passed would assert contradictory terminal
        # truth. Preserve the accepted deterministic-floor verdict and omit the
        # unapplied numeric bar/comparison as one typed pair.
        structured_bar_authority = (
            required_bar_authority if required_bar_applied else None
        )
        quality_gates_checked = (
            format_quality_bar_labels(
                required_bar=required_bar_authority.required_bar,
                actual_score=result.quality_score,
                escalation_count=workflow.escalation_count,
                authority_source=required_bar_authority.authority_source,
                score_source=required_bar_authority.score_source,
                request_override_applied=required_bar_authority.request_override_applied,
                override_within_bounds=required_bar_authority.override_within_bounds,
            )
            if required_bar_authority is not None
            else ["required_bar_missing"]
        )
        score_vs_required_bar = (
            (
                EnumQualityScoreComparison.BELOW_BAR
                if result.quality_score < structured_bar_authority.required_bar
                else EnumQualityScoreComparison.AT_OR_ABOVE_BAR
            )
            if structured_bar_authority is not None
            else None
        )

        outcome_pair = _gate_outcome_pair(
            result,
            completed=completed,
            response_contract_declared=workflow.effective_response_contract is not None,
        )
        terminal_inputs = TerminalEmissionInputs(
            completed=completed,
            correlation_id=result.correlation_id,
            task_type=workflow.request.task_type,
            model_used=workflow.inference_model_used,
            endpoint_url=workflow.routing_decision.endpoint_url,
            content=content,
            quality_passed=completed,
            quality_score=result.quality_score,
            operational_outcome=outcome_pair[0],
            content_verdict=outcome_pair[1],
            required_quality_bar=(
                structured_bar_authority.required_bar
                if structured_bar_authority is not None
                else None
            ),
            score_vs_required_bar=score_vs_required_bar,
            # The gate result is the authority for criterion failures. Do not
            # reconstruct these by parsing the human-readable failure_reason.
            failed_acceptance_criteria=(
                tuple(result.failure_reasons) if not result.passed else ()
            ),
            # OMN-18295. The gate result is likewise the authority for WHICH
            # rule decided, on what threshold, and whether it could veto. Copied
            # verbatim, passing rules included -- the terminal is the only
            # carrier that reaches a customer, and a record that exists only on
            # failure cannot tell a rule that passed from one that never ran.
            rule_evaluations=tuple(result.rule_evaluations),
            latency_ms=elapsed_ms,
            prompt_tokens=workflow.inference_prompt_tokens,
            completion_tokens=workflow.inference_completion_tokens,
            total_tokens=workflow.inference_total_tokens,
            fallback_to_claude=fallback_to_claude,
            failure_reason=failure_reason,
            tokens_to_compliance=tokens_to_compliance,
            compliance_attempts=compliance_attempts,
            cost_tier_name=workflow.current_tier_name or "",
            premium_counterfactual=premium_counterfactual,
            escalation_count=workflow.escalation_count,
            escalation_history=history_dicts,
            terminal_failure_reason=terminal_failure_reason,
            terminal_failure_cause=terminal_failure_cause,
            routing_tiers_hash=self._routing_tiers_hash(),
            escalation_config_hash=None,
            # OMN-15464: count every attempt, including same-tier retries that
            # never bump ``escalation_count``.
            attempts_count=self._truthful_attempts_count(workflow, completed=completed),
            model_name=workflow.routing_decision.selected_model,
            session_id=None,
            tenant_id=_resolve_tenant_id(workflow),
            quality_gates_checked=quality_gates_checked,
            quality_gates_failed=[] if completed else list(result.failure_reasons),
            llm_call_id=workflow.inference_llm_call_id,
            provider_generation_id=_provider_generation_id(
                workflow.inference_llm_call_id
            ),
            context_pack_hash=workflow.context_pack_hash,
            # OMN-18196: the effect boundary's report, carried through unchanged.
            route=workflow.inference_route,
            provider=workflow.inference_provider,
            credential_source=workflow.inference_credential_source,
            # When extraction yielded nothing, a failed run can return an
            # earlier draft. The bank stores no contract evidence for that
            # draft. Neither terminal may pair it with the latest response:
            # OMN-28794 moved that rule into the ONE handler every way out
            # asks, next to its boundary sibling above.
            response_contract_evidence=TERMINAL_EVIDENCE.handle(
                content=content,
                inference_content=workflow.inference_content,
                evidence=workflow.response_contract_evidence,
            ),
            output_refusal=workflow.output_refusal,
            preamble_chars=workflow.preamble_chars,
            provenance=workflow.request.provenance,
            # OMN-13535: metered spend banked on every prior attempted tier so the
            # terminal cost_usd reflects total spend, not just the final tier.
            prior_attempt_cost_usd=workflow.cumulative_attempt_cost_usd,
            prior_attempt_prompt_tokens=workflow.cumulative_attempt_prompt_tokens,
            prior_attempt_completion_tokens=workflow.cumulative_attempt_completion_tokens,
            # OMN-17802: every gate outcome -- accepted, required-bar-missing,
            # and escalation-exhausted alike -- reached a selected backend, so
            # all three are ROUTED and all three stamp the same route-time
            # identity. This method is the single funnel for those three sites
            # (OMN-13475), which is why the stamp is written once here.
            backend_ref=_route_identity(workflow)[0],
            pricing_manifest_version=_route_identity(workflow)[1],
        )
        return self._retain_last_served_usage(workflow, terminal_inputs)

    def handle_agent_task_lifecycle(
        self,
        lifecycle_event: ModelAgentTaskLifecycleEvent,
    ) -> list[BaseModel]:
        """Handle remote-agent lifecycle events from the A2A effect lane."""
        cid = lifecycle_event.correlation_id
        workflow = self._workflows.get(cid)
        if workflow is None:
            return []

        next_state = next_state_from_lifecycle(lifecycle_event.lifecycle_type)
        if next_state is EnumDelegationState.EXECUTING:
            if workflow.state == EnumDelegationState.ROUTED:
                self._advance(workflow, EnumDelegationState.EXECUTING)
            return []

        if workflow.state not in {
            EnumDelegationState.ROUTED,
            EnumDelegationState.EXECUTING,
        }:
            return []

        # OMN-18928: lifecycle completion is not evidence of returned content.
        # Decide before advancing the FSM so a missing artifact closes FAILED
        # once, rather than manufacturing a perfect score from the status text.
        # An empty artifact map also contains no returned answer.
        missing_final_artifact = (
            next_state is EnumDelegationState.COMPLETED and not lifecycle_event.artifact
        )
        if missing_final_artifact:
            next_state = EnumDelegationState.FAILED

        if workflow.state != next_state:
            self._advance(workflow, next_state)

        assert workflow.request is not None

        # OMN-14208: wall-clock epoch subtraction — see started_at_ns docstring.
        elapsed_ms = (time.time_ns() - workflow.started_at_ns) // 1_000_000
        delegated_to = (
            workflow.invocation_command.target_ref
            if workflow.invocation_command is not None
            else "remote-agent"
        )
        content = self._render_lifecycle_content(lifecycle_event)
        failure_reason = lifecycle_event.error or ""
        if missing_final_artifact:
            content = ""
            failure_reason = (
                failure_reason or "remote agent completed without a final artifact"
            )

        completed = next_state is EnumDelegationState.COMPLETED
        # A lifecycle error/status is operational evidence, never answer text.
        # Reuse the inference path's retained-answer provenance when this agent
        # returned no artifact; its final verdict and score remain unscored.
        content, history_dicts = _terminal_response_fields(
            workflow,
            content if lifecycle_event.artifact else "",
            retain_best=not completed,
        )
        # OMN-13396/OMN-13475: the remote-agent (A2A) lifecycle carries no token
        # counts and no serving tier — it is not a tier-routed LLM inference. The
        # single terminal builder still prices it through the same typed-tier-cost
        # model so the zero is PROVEN by the cost model (no_cost_model provenance)
        # rather than a silent hardcoded 0.0: an unset tier resolves to
        # no_cost_model and deterministically yields cash_cost_usd == 0.0.
        terminal_inputs = TerminalEmissionInputs(
            completed=completed,
            correlation_id=cid,
            task_type=workflow.request.task_type,
            model_used=delegated_to,
            endpoint_url=delegated_to,
            content=content,
            quality_passed=completed,
            # OMN-18928 (K1): a remote agent that did not complete returned no
            # final content, so it carries no score and a not-applicable
            # verdict. Only an artifact-bearing completion keeps the
            # lifecycle's own acceptance.
            quality_score=1.0 if completed else None,
            operational_outcome=(
                EnumDelegationOperationalOutcome.INFERENCE_FAILED
                if missing_final_artifact
                else _a2a_operational_outcome(lifecycle_event.lifecycle_type)
            ),
            content_verdict=(
                EnumDelegationContentVerdict.USABLE
                if completed
                else EnumDelegationContentVerdict.NOT_APPLICABLE
            ),
            latency_ms=elapsed_ms,
            prompt_tokens=0,
            completion_tokens=0,
            total_tokens=0,
            fallback_to_claude=False,
            failure_reason=failure_reason,
            tokens_to_compliance=0,
            compliance_attempts=1,
            cost_tier_name=workflow.current_tier_name or "",
            premium_counterfactual=None,
            escalation_count=0,
            # Historical grades remain evidence about answered attempts,
            # independent of this lifecycle's unscored final response.
            escalation_history=history_dicts,
            terminal_failure_reason=None,
            routing_tiers_hash=None,
            escalation_config_hash=None,
            attempts_count=1,
            model_name=delegated_to,
            session_id=None,
            tenant_id=_resolve_tenant_id(workflow),
            quality_gates_checked=["agent-task-lifecycle"],
            quality_gates_failed=[failure_reason] if failure_reason else [],
            llm_call_id=lifecycle_event.remote_task_handle or "",
            context_pack_hash=workflow.context_pack_hash,
            provenance=workflow.request.provenance,
            # OMN-18223: a remote-agent lifecycle is not a tier-routed LLM call,
            # so these are None here and the terminal claims nothing — which is
            # the honest answer. Forwarded rather than omitted so that EVERY
            # construction site in this module reads the same workflow fields,
            # and the structural test can require it of all of them. A site that
            # is allowed to leave the field out is how the inference-failure
            # terminal came to drop it.
            route=workflow.inference_route,
            provider=workflow.inference_provider,
            credential_source=workflow.inference_credential_source,
            # OMN-17802: a remote-agent lifecycle reaches a terminal through the
            # invocation command, not through a tier-routed LLM call. It carries
            # whatever route identity the workflow actually holds and claims
            # nothing when it holds none -- forwarded rather than omitted so
            # every construction site in this module reads the same fields, the
            # discipline OMN-18223 established after a site that silently left
            # one out.
            backend_ref=_route_identity(workflow)[0],
            pricing_manifest_version=_route_identity(workflow)[1],
        )
        return self._emit_terminal(terminal_inputs)

    async def handle(self, request: DelegationWorkflowInput) -> list[BaseModel]:
        """Route a typed delegation payload to its per-step FSM handler.

        OMN-14771 (S8 PR1): def-B typed entrypoint. The legacy kernel validates
        each per-topic payload into the contract's declared ``event_model`` and
        delivers that TYPED domain model straight here — the handler param is a
        typed domain model (not an event envelope), so the shared auto-wiring
        uses its typed-delivery branch (no envelope in this core). Dispatch is
        driven off
        ``_PER_STEP_DISPATCH`` (OMN-13477) — one entry per ``handler_routing``
        event_model — with no catch-all: an undeclared payload type fails closed
        (``ValueError``) rather than being silently swallowed by a fallthrough.
        """
        handler = self._resolve_per_step_handler(type(request))
        if handler is None:
            msg = f"Unsupported delegation workflow payload: {type(request).__name__}"
            raise ValueError(msg)
        events = list(handler(request))
        if isinstance(request, ModelInferenceResponseData):
            events = await self._with_named_test_run(request.correlation_id, events)
        return events

    async def _with_named_test_run(
        self, correlation_id: UUID, events: list[BaseModel]
    ) -> list[BaseModel]:
        """Run the request's named tests against the answer a gate intent carries.

        OMN-17427: the deployed lane graded code with no tests, because the bus
        request had nowhere to carry them and no run reached the gate. The
        request now carries them inline; this runs them in the sandbox, off the
        event loop, and folds the run into the gate intent the workflow just
        emitted, so the gate reducer judges the answer on tests that ran. A
        refused run leaves the intent with no run and ``named_tests_requested``
        set, which the gate refuses as INSUFFICIENT; it is never a pass.
        """
        workflow = self._workflows.get(correlation_id)
        request = None if workflow is None else workflow.request
        named_tests = None if request is None else request.named_tests
        if named_tests is None:
            return events
        out: list[BaseModel] = []
        for event in events:
            if isinstance(event, ModelQualityGateIntent):
                event = await self._gate_intent_with_named_tests(event, named_tests)
            out.append(event)
        return out

    async def _gate_intent_with_named_tests(
        self, intent: ModelQualityGateIntent, named_tests: ModelDelegationNamedTests
    ) -> ModelQualityGateIntent:
        payload = intent.payload
        if not resolve_task_class_execution_required(payload.task_type):
            return intent
        run: ModelDelegationNamedTestRun | None = None
        if payload.llm_response_content.strip():
            spec = ModelNamedTestSpec.model_validate(
                {
                    "answer_path": named_tests.answer_path,
                    "test_ids": named_tests.test_ids,
                    "test_files": tuple(
                        ModelNamedTestFile(path=f.path, content=f.content)
                        for f in named_tests.test_files
                    ),
                }
            )
            runner_request = ModelNamedTestRunRequest(
                spec=spec, answer_content=payload.llm_response_content
            )
            bound = (
                self._named_test_bound_seconds
                if self._named_test_bound_seconds is not None
                else runner_request.timeout_seconds * max(1, len(spec.test_ids))
                + _NAMED_TEST_GRACE_SECONDS
            )
            try:
                outcome = await asyncio.wait_for(
                    asyncio.to_thread(self._named_test_runner, runner_request),
                    timeout=bound,
                )
            except TimeoutError:
                outcome = ModelNamedTestRunResult(
                    status=EnumNamedTestRunStatus.REFUSED,
                    detail=f"named test runner gave no result within {bound:g}s",
                )
            _logger.info(
                "HandlerDelegationWorkflow: named test run status=%s correlation=%s %s",
                outcome.status.value,
                payload.correlation_id,
                outcome.detail.splitlines()[0] if outcome.detail else "",
            )
            if outcome.status is EnumNamedTestRunStatus.COMPLETED and outcome.run:
                run = ModelDelegationNamedTestRun.model_validate(
                    outcome.run.model_dump()
                )
        return intent.model_copy(
            update={
                "payload": payload.model_copy(
                    update={"named_test_run": run, "named_tests_requested": True}
                )
            }
        )

    def _resolve_per_step_handler(
        self, payload_type: type
    ) -> Callable[[Any], list[Any]] | None:
        """Resolve the per-step FSM handler bound to ``payload_type``.

        The lookup keys on the most-derived declared payload class first
        (exact ``type`` match), then walks the declared base classes so a
        subclass of a declared event model still routes — without re-introducing
        an isinstance ladder. Returns ``None`` for an undeclared payload type so
        ``handle`` can fail closed.
        """
        method_name = _PER_STEP_DISPATCH.get(payload_type)
        if method_name is None:
            for declared_type, declared_method in _PER_STEP_DISPATCH.items():
                if issubclass(payload_type, declared_type):
                    method_name = declared_method
                    break
        if method_name is None:
            return None
        return cast("Callable[[Any], list[Any]]", getattr(self, method_name))

    async def handle_async(
        self, request: DelegationWorkflowInput
    ) -> ModelHandlerOutput[None]:
        """Runtime auto-wiring entrypoint that returns publishable handler output.

        OMN-14771 (S8 PR1, HOLE-3): the legacy runtime does not stamp outbound
        correlation, so the orchestrator propagates ``correlation_id`` from the
        inbound typed domain model. Every one of the six ``handler_routing``
        event_models types ``correlation_id`` as a required ``UUID``, so it is
        read directly — the prior ``uuid4()`` FABRICATION fallback (which silently
        minted a brand-new workflow identity when correlation was missing) is
        deleted; a legitimate missing correlation must fail, not be papered over.
        """
        events = await self.handle(request)
        # OMN-27474 AC28: the runtime routes every delegation event here (the
        # contract's handler_routing), never through the orchestrator's dispatcher
        # classes, and the kernel's result applier publishes what this returns by
        # class name. So a terminal's run steps ride out beside it from here, as
        # ModelDelegationRunStep (published_events: DelegationRunStep). The per-step
        # ``handle`` the dispatchers call stays step-free, so nothing doubles.
        steps = run_steps_for_terminal(
            events,
            handler=self,
            correlation_id=request.correlation_id,
            tenant_id=self.recorded_tenant_id(request.correlation_id),
        )
        return ModelHandlerOutput.for_orchestrator(
            input_envelope_id=uuid4(),
            correlation_id=request.correlation_id,
            handler_id="node_delegation_orchestrator.workflow",
            events=(*events, *steps),
        )

    @staticmethod
    def _render_lifecycle_content(
        lifecycle_event: ModelAgentTaskLifecycleEvent,
    ) -> str:
        """Render lifecycle payload into the legacy content string field."""
        if lifecycle_event.artifact is not None:
            plain = {
                key: value.to_value() for key, value in lifecycle_event.artifact.items()
            }
            return json.dumps(plain, sort_keys=True)
        if lifecycle_event.error:
            return lifecycle_event.error
        return lifecycle_event.lifecycle_type.value


class InvalidStateTransitionError(Exception):
    """Raised when an FSM state transition is invalid."""


__all__: list[str] = [
    "DelegationWorkflowState",
    "HandlerDelegationWorkflow",
    "InvalidStateTransitionError",
]
