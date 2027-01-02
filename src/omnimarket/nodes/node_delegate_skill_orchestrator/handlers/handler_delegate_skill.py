# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Delegation skill handler — domain translator with an injected dispatch port.

This handler translates consumer-facing delegation requests into runtime-internal
delegation commands. It owns no transport detail: the dispatch port it receives at
construction is runtime-owned and resolved through dependency injection. The
handler never names a wire address, a broker, a message bus subject, or any adapter
internal.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import math
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any, Literal, Protocol, TypedDict
from uuid import UUID

from omnibase_core.models.delegation.wire import (
    EnumDelegationBudgetRefusalReason,
    EnumDelegationTerminalFailureCause,
    EnumQualityScoreComparison,
    ModelDelegationBudgetEvidence,
    ModelDelegationBudgetRefusal,
    ModelDelegationProvenance,
    ModelPremiumCounterfactual,
)
from omnibase_infra.runtime.dispatch_envelope_context import (
    current_dispatch_envelope,
)
from pydantic import ValidationError

from omnimarket.config import get_settings
from omnimarket.delegation.declared_outputs_contract import (
    build_declared_outputs_response_contract,
    render_declared_outputs_instruction,
)
from omnimarket.delegation.deliverable_extraction import final_answer_text
from omnimarket.enums.enum_delegation_acceptance import (
    EnumDelegationAcceptanceDecision,
    EnumDelegationAcceptanceReason,
)
from omnimarket.enums.enum_delegation_attempt_kind import EnumDelegationAttemptKind
from omnimarket.enums.enum_delegation_end_of_ladder_reason import (
    EnumDelegationEndOfLadderReason,
)
from omnimarket.enums.enum_delegation_failure_class import (
    EnumDelegationFailureClass,
)
from omnimarket.enums.enum_delegation_handback_reason import (
    EnumDelegationHandbackReason,
)
from omnimarket.enums.enum_provider_finish_reason import EnumProviderFinishReason
from omnimarket.enums.enum_secret_source import EnumSecretSource
from omnimarket.enums.enum_usage_source import EnumUsageSource
from omnimarket.handlers import task_context
from omnimarket.handlers.execution_budget_overlay import (
    budget_evidence_for,
    execution_budget_source,
)
from omnimarket.inference.task_class_authority import (
    resolve_task_class_execution_budget,
)
from omnimarket.local_deployment.tenant_identity import (
    local_tenant_identity_or_none,
)
from omnimarket.models.delegation.credential_withheld_rung import (
    ModelCredentialWithheldRung,
)
from omnimarket.models.delegation.delegation_attempt_lineage import (
    stamp_attempt_lineage,
)
from omnimarket.models.delegation.delegation_caller_lane import (
    DELEGATION_CALLER_LANE_METADATA_KEY,
    caller_lane_refusal,
)
from omnimarket.models.delegation.delegation_lineage import resolve_lineage
from omnimarket.models.delegation.delegation_ticket_id import (
    DELEGATION_TICKET_METADATA_KEY,
    ticket_id_refusal,
)
from omnimarket.models.delegation.local_credential_refusal import (
    ModelLocalCredentialRefusal,
)
from omnimarket.models.delegation.model_delegation_routing_overlay import (
    ModelDelegationRoutingOverlay,
)
from omnimarket.models.delegation.wire.model_attempt_configuration import (
    ModelAttemptConfiguration,
)
from omnimarket.models.delegation.wire.model_attempt_rubric_verdict import (
    ModelAttemptRubricVerdict,
)
from omnimarket.models.delegation.wire.model_delegate_skill_request import (
    ModelDelegateSkillRequest,
)
from omnimarket.models.delegation.wire.model_delegate_skill_response import (
    NOT_AN_EXHAUSTED_LADDER,
    ModelDelegateSkillAttemptRecord,
    ModelDelegateSkillCompleted,
    ModelDelegateSkillFailed,
    ModelDelegateSkillResponse,
    ModelDelegateSkillResponseMetrics,
    delegate_skill_terminal_from_response,
    resolve_end_of_ladder_reason,
    resolve_terminal_failure_cause,
)
from omnimarket.models.delegation.wire.model_delegation_output_files import (
    ModelDeclaredOutputs,
)
from omnimarket.models.delegation.wire.model_named_test_run_request import (
    ModelNamedTestSpec,
)
from omnimarket.models.delegation.wire.model_probe_faults import ModelProbeFaults
from omnimarket.models.delegation.wire.model_probe_ladder import ModelProbeLadder
from omnimarket.models.delegation.wire.model_quality_gate_record import (
    ModelQualityGateRecord,
)
from omnimarket.models.delegation.wire.model_response_source_attempt import (
    ModelResponseSourceAttempt,
)
from omnimarket.models.delegation.wire.model_tests_outcome import ran_untested
from omnimarket.models.model_delegation_split_recombine import EnumDelegationSizeBand
from omnimarket.models.priced_spend import OTHER_MODEL_ANSWERED
from omnimarket.nodes.node_delegate_skill_orchestrator.dispatch_progress import (
    budget_cancelled_result,
    current_dispatch_progress,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.probe_admission import (
    PROBE_NOT_ADMITTED_PREFIX,
    ProbeAdmission,
    is_probe,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.models.model_delegation_dispatch_progress import (
    ModelDelegationDispatchProgress,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.models.model_delegation_hand_back import (
    ModelDelegationHandBack,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.models.model_delegation_reap_context import (
    DELEGATION_RUNTIME_INSTANCE_ID,
    ModelDelegationReapContext,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.models.model_delegation_terminal_record import (
    terminal_from_record,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.models.model_handler_execution_budget import (
    process_delegation_losing_claim_config,
    process_delegation_reaper_config,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.models.model_prompt_size_bound import (
    load_prompt_size_bound,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_delegation_claim import (
    ModelDelegationClaimOutcome,
    ProtocolDelegationCorrelationGuardPort,
    ProtocolDelegationHandBackPort,
    ProtocolDelegationIdempotencyPort,
    bus_redelivers_cancelled_delivery,
    claim_store_call,
    failed_delivery_redelivers,
    request_input_identity,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_harness_delegation_dispatch import (
    HarnessDelegationDispatch,
    declares_claude_api,
    declares_harness,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_runtime_delegation_dispatch import (
    DispatchOptionRefusedError,
    ProtocolDelegationEventBus,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.session_model import (
    bind_session_model,
    current_session_model,
    drop_saving_priced_elsewhere,
    request_session_model,
)
from omnimarket.nodes.node_delegation_output_extract_compute import (
    ModelDelegationOutputExtractRequest,
    extract_declared_outputs,
)
from omnimarket.pricing import (
    build_premium_counterfactual,
    estimate_baseline_savings_usd,
    estimate_frontier_costs_usd,
    resolve_baseline_model,
)
from omnimarket.tenant_credential_ref import is_tenant_credential_ref

_TERMINAL_STATUSES = frozenset({"completed", "failed", "timeout"})

# OMN-28148: set by handle() around one claimed delivery. The first takes a run
# a stop interrupts and returns True when the next runtime now holds it; the
# second is what an earlier runtime had done on the run this delivery took up.
_current_hand_back: ContextVar[Callable[[int, int | None], bool] | None] = ContextVar(
    "delegation_hand_back", default=None
)
_current_resumed_run: ContextVar[ModelDelegationHandBack | None] = ContextVar(
    "delegation_resumed_run", default=None
)

#: OMN-21264: causes that are not the ladder running out. A run whose clock ran
#: out (its dispatch deadline or a call's own timeout), that the runtime cut
#: off, that was refused before dispatch, or that nothing ever terminated did
#: not exhaust the developer's chosen models, so it keeps its own cause.
_NOT_AN_EXHAUSTED_LADDER = NOT_AN_EXHAUSTED_LADDER
RETURNED_TO_CALLER_MESSAGE = (
    "no model you chose finished the task; do the task in this session"
)


class ProtocolDelegationDispatchPort(Protocol):
    """Injected port for delegation dispatch. Implementation is runtime-owned.

    OMN-13161: ``max_tokens`` is ``int | None``. ``None`` means the request
    omitted an explicit budget; the dispatch implementation resolves the effective
    value from the selected backend's per-backend ceiling in the routing contract.

    OMN-15180: ``backend_id`` is ``str | None``, default ``None``. ``None``
    preserves the pre-existing cheapest-first tier_order resolution.
    ``LocalDelegationDispatchPort`` (bus-less local path) honors a non-None pin
    end-to-end via the OMN-15156 seam. ``RuntimeDelegationDispatchPort`` (deployed
    bus path) declares the same parameter to satisfy this Protocol but does not
    yet thread it downstream — see that port's docstring for the explicit
    fail-loud boundary.

    OMN-15193: ``response_contract`` is ``dict[str, object] | None``, default
    ``None``. ``None`` preserves the exact pre-existing quality-gate behavior
    (task-class keyword heuristics). A non-None value is a caller-declared JSON
    Schema; ``LocalDelegationDispatchPort`` threads it into the quality-gate
    reducer, where structural schema validation REPLACES the keyword heuristics
    for that request. ``RuntimeDelegationDispatchPort`` declares the same
    parameter to satisfy this Protocol but does not yet thread it downstream —
    see that port's docstring for the explicit fail-loud boundary.

    OMN-15482: ``system_prompt`` (``str | None``), ``temperature``
    (``float | None``) and ``response_format`` (``dict[str, object] | None``)
    are the three completion-shaping parameters that close the measured
    fidelity gap against a direct OpenAI-compatible chat-completions call.
    ``None`` on each preserves the exact pre-existing behavior: the task-type
    default system prompt, the effect-layer default temperature, and no
    ``response_format`` key on the outbound payload respectively.
    ``LocalDelegationDispatchPort`` threads all three through to the outbound
    chat-completions payload. ``RuntimeDelegationDispatchPort`` declares them to
    satisfy this Protocol but fails loud on a non-None value — the same boundary
    as ``backend_id``/``response_contract`` above.
    """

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
    ) -> dict[str, object]: ...


class _NoEscalationDispatchKwargs(TypedDict, total=False):
    """The one dispatch keyword passed only when the request sets it (OMN-18931).

    omnibase_infra's runtime wiring injects its own delegation dispatch port
    into this handler, and a released infra port predating the keyword would
    raise ``TypeError`` on ``no_escalation=False``. Passing it only when true
    keeps every ordinary delegation working on such a port, and makes a true
    request fail loudly there instead of being dropped.
    """

    no_escalation: bool


def _no_escalation_dispatch_kwargs(
    request: ModelDelegateSkillRequest,
) -> _NoEscalationDispatchKwargs:
    if request.no_escalation:
        return {"no_escalation": True}
    return {}


class _ProbeLadderDispatchKwargs(TypedDict, total=False):
    """A synthetic probe's ladder, passed only when the request carries one (OMN-23162).

    An ordinary request calls the port exactly as before. A request that carries
    a ladder is never run without it: a port that does not declare
    ``probe_ladder`` (omnibase_infra's runtime dispatch port) raises
    ``TypeError`` on the keyword, which fails the probe loudly instead of
    running it as an ordinary delegation.
    """

    probe_ladder: ModelProbeLadder | ModelProbeFaults


def _probe_ladder_dispatch_kwargs(
    request: ModelDelegateSkillRequest,
) -> _ProbeLadderDispatchKwargs:
    if request.probe_ladder is not None:
        return {"probe_ladder": request.probe_ladder}
    return {}


class _ModelDispatchKwargs(TypedDict, total=False):
    """The per-call model name, passed only when the request names one
    (OMN-20844 step 2).

    A port that predates the keyword must keep working for every request that
    names no model, so an unnamed model calls the port exactly as before. A
    request that names a model is never run on the stored model when it asked
    for another: a port that does not declare ``model`` raises ``TypeError``
    on the keyword, which fails the call loudly instead of running a model
    the caller did not name.
    """

    model: str


def _model_dispatch_kwargs(
    request: ModelDelegateSkillRequest,
) -> _ModelDispatchKwargs:
    if request.model is not None:
        return {"model": request.model}
    return {}


class _AttributionDispatchKwargs(TypedDict, total=False):
    """Who issued a delegation and what it follows, for the port (OMN-20606).

    The in-process port writes its own evidence terminal and published it with
    no caller lane, ticket or lineage, which is why every in-process fallback
    row on the dev lane had an empty caller_lane. Passed only when the request
    names any of them, so an anonymous request calls the port exactly as
    before; a port must declare ``attribution`` before omnimarket pins a
    release that passes it (omnibase_infra declares it from OMN-20606).
    """

    attribution: dict[str, str]


def _request_attribution(request: ModelDelegateSkillRequest) -> dict[str, str]:
    """The request's caller lane, ticket and lineage, each only when well formed."""
    attribution: dict[str, str] = {}
    caller_lane = _request_caller_lane(request)
    if caller_lane is not None:
        attribution[DELEGATION_CALLER_LANE_METADATA_KEY] = caller_lane
    ticket_id = _request_ticket_id(request)
    if ticket_id is not None:
        attribution[DELEGATION_TICKET_METADATA_KEY] = ticket_id
    lineage, refusal = resolve_lineage(
        request.metadata, own_correlation_id=request.correlation_id
    )
    if refusal is not None:
        logger.warning(
            "delegate-skill request lineage refused (correlation_id=%s): %s",
            request.correlation_id,
            refusal,
        )
    elif lineage is not None:
        attribution.update(lineage.as_columns())
    return attribution


def _attribution_dispatch_kwargs(
    request: ModelDelegateSkillRequest,
) -> _AttributionDispatchKwargs:
    attribution = _request_attribution(request)
    if attribution:
        return {"attribution": attribution}
    return {}


class _TerminalMeasureDispatchKwargs(TypedDict, total=False):
    """Terminal trace and measured queue wait for accepting ports (OMN-19448).

    These are evidence only: an older runtime port or an uninspectable dispatch
    must keep working without receiving unknown keywords.
    """

    trace_id: UUID
    queue_wait_ms: int


def _terminal_measure_dispatch_kwargs(
    request: ModelDelegateSkillRequest,
    queue_wait_ms: int | None,
    dispatch: Callable[..., object],
) -> _TerminalMeasureDispatchKwargs:
    try:
        parameters = inspect.signature(dispatch).parameters
    except (TypeError, ValueError):
        return {}
    accepts_kwargs = any(
        parameter.kind is inspect.Parameter.VAR_KEYWORD
        for parameter in parameters.values()
    )
    kwargs: _TerminalMeasureDispatchKwargs = {}
    if request.trace_id is not None and ("trace_id" in parameters or accepts_kwargs):
        kwargs["trace_id"] = request.trace_id
    if queue_wait_ms is not None and ("queue_wait_ms" in parameters or accepts_kwargs):
        kwargs["queue_wait_ms"] = queue_wait_ms
    return kwargs


class _NamedTestsDispatchKwargs(TypedDict, total=False):
    """The tests a code-class request names, for the port (OMN-21077).

    Passed only when the request names tests AND the port declares the keyword.
    omnibase_infra injects its own runtime dispatch port, which runs no tests
    and would raise ``TypeError`` on an unknown keyword; there the tests are
    not run, the gate sees no test run, and the code answer is refused as
    INSUFFICIENT rather than accepted untested.
    """

    named_tests: ModelNamedTestSpec


def _named_tests_dispatch_kwargs(
    request: ModelDelegateSkillRequest, dispatch: Callable[..., object]
) -> _NamedTestsDispatchKwargs:
    try:
        spec = ModelNamedTestSpec.from_metadata(
            request.metadata,
            default_workspace=request.working_directory or request.cwd,
        )
    except (ValueError, ValidationError) as exc:
        logger.warning(
            "delegate-skill named tests refused (correlation_id=%s): %s",
            request.correlation_id,
            exc,
        )
        return {}
    if spec is None:
        return {}
    try:
        parameters = inspect.signature(dispatch).parameters
    except (TypeError, ValueError):
        return {"named_tests": spec}
    accepts = "named_tests" in parameters or any(
        parameter.kind is inspect.Parameter.VAR_KEYWORD
        for parameter in parameters.values()
    )
    if not accepts:
        logger.warning(
            "delegate-skill named tests not run (correlation_id=%s): this dispatch "
            "port runs no tests, so the code answer will be refused as INSUFFICIENT",
            request.correlation_id,
        )
        return {}
    return {"named_tests": spec}


def _as_int(value: object, default: int = 0) -> int:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str) and value.strip():
        try:
            return int(float(value))
        except ValueError:
            return default
    return default


def _as_float(value: object, default: float = 0.0) -> float:
    if isinstance(value, bool):
        return float(value)
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str) and value.strip():
        try:
            return float(value)
        except ValueError:
            return default
    return default


def _as_optional_float(value: object) -> float | None:
    """Parse an optional numeric field without inventing malformed truth."""
    if value is None:
        return None
    if isinstance(value, bool):
        msg = f"expected optional float, got bool {value!r}"
        raise ValueError(msg)
    if isinstance(value, int | float):
        return float(value)
    if isinstance(value, str) and value.strip():
        try:
            return float(value)
        except ValueError as exc:
            msg = f"expected optional float, got {value!r}"
            raise ValueError(msg) from exc
    msg = f"expected optional float, got {value!r}"
    raise ValueError(msg)


def _as_str_list(value: object) -> list[str]:
    if isinstance(value, list | tuple):
        return [str(item) for item in value]
    if isinstance(value, str) and value:
        return [value]
    return []


def _as_acceptance_decision(
    value: object,
) -> EnumDelegationAcceptanceDecision | None:
    """Coerce a serialized accept/climb decision (OMN-16932).

    ``None`` for an attempt record that carries no decision — a transport skip,
    or a record written before the field existed. Unknown values are treated as
    absent rather than raising: this is a read-side projection of history, and a
    terminal must still render when an older row carries a value this build does
    not know.
    """
    if value is None:
        return None
    if isinstance(value, EnumDelegationAcceptanceDecision):
        return value
    if isinstance(value, str):
        try:
            return EnumDelegationAcceptanceDecision(value)
        except ValueError:
            return None
    return None


def _as_finish_reason(value: object) -> EnumProviderFinishReason | None:
    """Coerce a serialized provider stop reason (OMN-19436).

    ``None`` for a rung that recorded none, or recorded a value this build does
    not know: a terminal must still render when an older row carries one.
    """
    if value is None:
        return None
    if isinstance(value, EnumProviderFinishReason):
        return value
    if isinstance(value, str):
        try:
            return EnumProviderFinishReason(value)
        except ValueError:
            return None
    return None


def _as_acceptance_reason(
    value: object,
) -> EnumDelegationAcceptanceReason | None:
    """Coerce a serialized accept/climb reason (OMN-16932). See above."""
    if value is None:
        return None
    if isinstance(value, EnumDelegationAcceptanceReason):
        return value
    if isinstance(value, str):
        try:
            return EnumDelegationAcceptanceReason(value)
        except ValueError:
            return None
    return None


def _as_quality_score_comparison(
    value: object,
) -> EnumQualityScoreComparison | None:
    if value is None:
        return None
    if isinstance(value, EnumQualityScoreComparison):
        return value
    if isinstance(value, str):
        return EnumQualityScoreComparison(value)
    msg = f"invalid score_vs_required_bar {value!r}"
    raise ValueError(msg)


logger = logging.getLogger(__name__)


def _as_credential_refusal(value: object) -> ModelLocalCredentialRefusal | None:
    """Parse the port's typed credential refusal, or ``None`` when absent.

    OMN-18696. Accepts the model itself (the in-process port) and its dumped
    mapping (anything that crossed a serialization boundary). A mapping that
    does not validate returns ``None``: the prose refusal on ``error_message``
    still reaches the caller, and no field of a refusal is ever guessed.
    """
    if value is None:
        return None
    if isinstance(value, ModelLocalCredentialRefusal):
        return value
    if isinstance(value, Mapping):
        try:
            return ModelLocalCredentialRefusal.model_validate(dict(value))
        except ValidationError:
            logger.warning(
                "OMN-18696: dropping an unparseable credential_refusal payload"
            )
            return None
    return None


def _as_credential_withheld(value: object) -> ModelCredentialWithheldRung | None:
    """Parse the port's withheld-rung fact, or ``None`` when absent.

    OMN-18696 second pass, and deliberately a separate parser from
    ``_as_credential_refusal`` rather than a generic one: the two payloads mean
    different things and must not be able to validate into each other's field.
    An unparseable mapping is dropped on the same terms -- no field of a
    credential fact is ever guessed.
    """
    if value is None:
        return None
    if isinstance(value, ModelCredentialWithheldRung):
        return value
    if isinstance(value, Mapping):
        try:
            return ModelCredentialWithheldRung.model_validate(dict(value))
        except ValidationError:
            logger.warning(
                "OMN-18696: dropping an unparseable credential_withheld payload"
            )
            return None
    return None


def _as_secret_source(value: object) -> EnumSecretSource | None:
    """Coerce a terminal's ``secret_source`` to the enum, or ``None``.

    An unrecognised value resolves to ``None`` rather than raising: a receipt
    is evidence about a delegation that already happened, and refusing to build
    it over an unreadable provenance field would lose the delegation's own
    result in order to report a bookkeeping fault.
    """
    if isinstance(value, EnumSecretSource):
        return value
    if not isinstance(value, str) or not value:
        return None
    try:
        return EnumSecretSource(value)
    except ValueError:
        return None


def _as_terminal_failure_cause(
    value: object,
) -> EnumDelegationTerminalFailureCause | None:
    if value is None:
        return None
    if isinstance(value, EnumDelegationTerminalFailureCause):
        return value
    if isinstance(value, str):
        return EnumDelegationTerminalFailureCause(value)
    msg = f"invalid terminal_failure_cause {value!r}"
    raise ValueError(msg)


def _as_usage_source(value: object) -> EnumUsageSource | None:
    """A rung's reported usage source, or None when it reported none.

    OMN-20717. An unrecognised value is read as ``unknown`` rather than
    dropped: the rung did report a source, and it was not a measured one.
    """
    if value is None or value == "":
        return None
    try:
        return EnumUsageSource(str(value))
    except ValueError:
        return EnumUsageSource.UNKNOWN


def _cost_measured(
    attempts: Sequence[ModelDelegateSkillAttemptRecord],
    result: Mapping[str, object] | None = None,
) -> bool | None:
    """Whether the delegation's cost was measured, from its rungs' sources.

    OMN-20717 AC2. True when any rung's cost was measured; False when rungs
    reported a source and none was measured, so the call was not priced and a
    zero cost means unknown rather than free; None when no rung reported a
    source, in which case the cost is taken as given.

    OMN-26688 AC3: False too when the local dispatch marked a rung whose cost is the
    price of another model than the one that answered. The run's cost holds that amount,
    so a measured rung beside it does not make the whole measured.
    """
    rungs = result.get("attempts") if result else None
    if isinstance(rungs, list) and any(
        isinstance(rung, dict) and rung.get(OTHER_MODEL_ANSWERED) for rung in rungs
    ):
        return False
    sources = [a.usage_source for a in attempts if a.usage_source is not None]
    if not sources:
        return None
    return any(source is EnumUsageSource.MEASURED for source in sources)


def _measured_cost_usd(result: dict[str, object]) -> float:
    """Resolve total metered spend from canonical and compatibility shapes.

    Match the Infra runtime normalizer's canonical invariant exactly: when either
    attempt-cost field is present and non-negative, actual spend is the maximum of
    ``cumulative_attempt_cost`` and ``final_attempt_cost``.  This prevents a
    malformed/defaulted cumulative value from understating the final attempt and
    prevents a stale compatibility ``cost_usd`` from overriding canonical truth.
    Local/legacy ports that carry neither canonical field still use ``cost_usd``.
    """
    canonical_costs: list[float] = []
    for key in ("cumulative_attempt_cost", "final_attempt_cost"):
        value = result.get(key)
        if (
            isinstance(value, int | float)
            and not isinstance(value, bool)
            and value >= 0.0
        ):
            canonical_costs.append(float(value))
    if canonical_costs:
        return max(canonical_costs)
    return max(_as_float(result.get("cost_usd")), 0.0)


def _counterfactual_token_counts(result: dict[str, object]) -> tuple[int, int]:
    """Resolve the canonical cumulative token basis with compatibility fallbacks."""

    def _resolve(
        cumulative_key: str,
        normalized_key: str,
        legacy_key: str,
    ) -> int:
        cumulative = result.get(cumulative_key)
        if not isinstance(cumulative, bool):
            parsed_cumulative = _as_int(cumulative, default=-1)
            if parsed_cumulative >= 0:
                return parsed_cumulative
        return _as_int(result.get(normalized_key, result.get(legacy_key, 0)))

    return (
        _resolve("cumulative_input_tokens", "input_tokens", "prompt_tokens"),
        _resolve("cumulative_output_tokens", "output_tokens", "completion_tokens"),
    )


def _estimate_claude_cost_savings(
    result: dict[str, object],
    *,
    actual_cost_usd: float,
    baseline_model: str,
) -> float | None:
    prompt_tokens, completion_tokens = _counterfactual_token_counts(result)
    return estimate_baseline_savings_usd(
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        actual_cost_usd=actual_cost_usd,
        baseline_model=baseline_model,
    )


def _frontier_cost_estimates(result: dict[str, object]) -> dict[str, float]:
    prompt_tokens, completion_tokens = _counterfactual_token_counts(result)
    return estimate_frontier_costs_usd(
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
    )


def _as_optional_int(value: object) -> int | None:
    """Coerce a dispatch-port integer field, preserving an absent value as None.

    OMN-18297: ``None`` here means the comparison did not happen on this rung,
    which is a different fact from a measurement of zero.
    """
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None


def _provider_facts(raw: dict[str, object]) -> dict[str, Any]:
    """The OMN-20154 provider facts a rung carries, typed or dropped."""
    provider_id = raw.get("provider_id")
    provider_code = raw.get("provider_code")
    status = _as_optional_int(raw.get("http_status"))
    return {
        "provider_id": str(provider_id) if provider_id else None,
        "http_status": status if status is not None and 100 <= status <= 599 else None,
        "provider_code": str(provider_code) if provider_code else None,
    }


def _attempt_key(raw: dict[str, object]) -> dict[str, Any]:
    """OMN-22474: the minted tenant key this rung ran on, or none.

    A house-key name or any other ref without the minted tenant-key shape is
    never carried, so only a customer key's last_used_at can move.
    """
    ref = raw.get("secret_ref")
    return {
        "secret_ref": ref
        if isinstance(ref, str) and is_tenant_credential_ref(ref)
        else None
    }


def _sent_calls(raw: dict[str, object]) -> dict[str, Any]:
    """OMN-27977: the POSTs a rung sent and its file tool calls, typed or dropped."""
    posts = _as_optional_int(raw.get("inference_posts"))
    calls = raw.get("file_tool_calls")
    return {
        "inference_posts": posts if posts is not None and posts >= 0 else None,
        "file_tool_calls": [c for c in calls if isinstance(c, dict)]
        if isinstance(calls, list)
        else None,
    }


def _lineage_fields(raw: dict[str, object]) -> dict[str, Any]:
    """The OMN-20168 lineage and placement fields, typed or dropped."""
    fields: dict[str, Any] = {}
    for key in ("attempt_id", "parent_attempt_id", "split_id"):
        value = raw.get(key)
        try:
            fields[key] = value if isinstance(value, UUID) else UUID(str(value))
        except (ValueError, TypeError, AttributeError):
            fields[key] = None
    for key, enum_type in (
        ("attempt_kind", EnumDelegationAttemptKind),
        ("size_band", EnumDelegationSizeBand),
    ):
        value = raw.get(key)
        try:
            fields[key] = enum_type(value) if isinstance(value, str) else None
        except (ValueError, TypeError):
            fields[key] = None
    host = raw.get("host")
    fields["host"] = host if isinstance(host, str) and host else None
    configuration = raw.get("configuration")
    try:
        fields["configuration"] = (
            ModelAttemptConfiguration.model_validate(configuration)
            if isinstance(configuration, dict | ModelAttemptConfiguration)
            else None
        )
    except ValidationError:
        fields["configuration"] = None
    return fields


def _attempt_record_with_lineage(**values: Any) -> ModelDelegateSkillAttemptRecord:
    """OMN-20168: malformed lineage must never lose a terminal."""
    try:
        return ModelDelegateSkillAttemptRecord(**values)
    except ValidationError:
        return ModelDelegateSkillAttemptRecord(**(values | _lineage_fields({})))


def _attempt_records(
    result: dict[str, object],
) -> list[ModelDelegateSkillAttemptRecord]:
    """Build the typed per-tier attempt ladder (OMN-14063).

    ``result["attempts"]`` is the richer dispatch-port-owned record and always
    wins when present. Canonical bus terminals currently expose only serialized
    ``escalation_history``; map that as documented best-effort evidence rather
    than dropping it. History may lack backend aliases, so callers must use the
    separate ``attempts_count`` as the total-call authority.

    OMN-16932: history is no longer rejections-only — the ACCEPTED rung is
    recorded there too, so that the rung which answered is legible rather than
    inferable. Each row's typed ``acceptance_decision`` is therefore the
    authority for whether it passed; a row without one predates the field and
    keeps the old rejected-only reading.
    """
    raw_attempts = result.get("attempts")
    from_escalation_history = not isinstance(raw_attempts, list)
    if isinstance(raw_attempts, list):
        attempt_values = raw_attempts
    else:
        raw_history = result.get("escalation_history")
        if not isinstance(raw_history, list | tuple):
            return []
        attempt_values = list(raw_history)

    try:
        correlation_id = UUID(str(result.get("correlation_id")))
    except (ValueError, TypeError, AttributeError):
        pass
    else:
        attempt_values = stamp_attempt_lineage(
            [v for v in attempt_values if isinstance(v, dict)],
            correlation_id=correlation_id,
        )

    records: list[ModelDelegateSkillAttemptRecord] = []
    for raw in attempt_values:
        if not isinstance(raw, dict):
            continue
        # OMN-19436: preserve an explicit bool; otherwise derive from the reason.
        truncated_fields: dict[str, Any] = {}
        raw_truncated = raw.get("truncated")
        if isinstance(raw_truncated, bool):
            truncated_fields["truncated"] = raw_truncated
        rubric_verdict = None
        raw_verdict = raw.get("rubric_verdict")
        if isinstance(raw_verdict, dict):
            try:
                rubric_verdict = ModelAttemptRubricVerdict.model_validate(raw_verdict)
            except ValidationError:
                rubric_verdict = None
        gate_record = None
        raw_gate_record = raw.get("gate_record")
        if isinstance(raw_gate_record, dict):
            try:
                gate_record = ModelQualityGateRecord.model_validate(raw_gate_record)
            except ValidationError:
                gate_record = None
        if from_escalation_history:
            failure_reasons = _as_str_list(raw.get("failure_reasons"))
            decision = _as_acceptance_decision(raw.get("acceptance_decision"))
            records.append(
                _attempt_record_with_lineage(
                    tier=str(raw.get("tier_name") or raw.get("tier") or ""),
                    # OMN-19234: the backend key the decision selected, which
                    # names the host. ``routing_decision_id`` is uuid5 of the
                    # model id and is identical for every backend serving that
                    # model; it remains the fallback for a terminal from a
                    # runtime that predates ``backend_ref``.
                    backend_id=str(
                        raw.get("backend_ref")
                        or raw.get("backend_id")
                        or raw.get("routing_decision_id")
                        or ""
                    ),
                    model_id=str(raw.get("model_used") or raw.get("model_id") or ""),
                    # OMN-16932: escalation history used to hold ONLY rejected
                    # attempts, so this was hardcoded False. The accepted rung is
                    # now recorded there too — that is the whole point of the
                    # ticket, the winning rung has to be legible — so a hardcoded
                    # False would relabel the attempt that ANSWERED as a failure.
                    # The typed decision is the authority; absent it (a record
                    # predating this field) the old rejected-only reading holds.
                    quality_gate_passed=(
                        decision is EnumDelegationAcceptanceDecision.ACCEPT
                    ),
                    acceptance_decision=decision,
                    acceptance_reason=_as_acceptance_reason(
                        raw.get("acceptance_reason")
                    ),
                    quality_score=(
                        _as_float(raw["quality_score"])
                        if raw.get("quality_score") is not None
                        else None
                    ),
                    cost_usd=_as_float(raw.get("cost_usd")),
                    usage_source=_as_usage_source(raw.get("usage_source")),
                    failure_class=(
                        str(raw["failure_class"])
                        if raw.get("failure_class") is not None
                        else None
                    ),
                    error_message="; ".join(failure_reasons),
                    # OMN-19436: the gate's own record of the seam, carried on
                    # the rung by the workflow. None when no gate judged it.
                    reasoning_preamble_rule=_preamble_rule(raw),
                    finish_reason=_as_finish_reason(raw.get("finish_reason")),
                    **truncated_fields,
                    **_provider_facts(raw),
                    **_attempt_key(raw),
                    **_lineage_fields(raw),
                    rubric_verdict=rubric_verdict,
                )
            )
            continue
        records.append(
            _attempt_record_with_lineage(
                tier=str(raw.get("tier", "")),
                backend_id=str(raw.get("backend_id", "")),
                model_id=str(raw.get("model_id", "")),
                quality_gate_passed=bool(raw.get("quality_gate_passed", False)),
                # OMN-16932: the dispatch-port path records the same typed
                # accept/climb verdict the bus path does, so a reader of either
                # terminal sees WHY a rung was kept or abandoned.
                acceptance_decision=_as_acceptance_decision(
                    raw.get("acceptance_decision")
                ),
                acceptance_reason=_as_acceptance_reason(raw.get("acceptance_reason")),
                quality_score=(
                    _as_float(raw["quality_score"])
                    if raw.get("quality_score") is not None
                    else None
                ),
                cost_usd=_as_float(raw.get("cost_usd")),
                usage_source=_as_usage_source(raw.get("usage_source")),
                failure_class=(
                    str(raw["failure_class"])
                    if raw.get("failure_class") is not None
                    else None
                ),
                error_message=str(raw.get("error_message", "")),
                **_provider_facts(raw),
                **_attempt_key(raw),
                **_sent_calls(raw),
                **_lineage_fields(raw),
                # OMN-19436: declared on the record by OMN-18889 and recorded by
                # the port on every judged rung, but never copied here, so the
                # typed terminal always read "no segmentation attempted".
                acceptance_detail=str(raw.get("acceptance_detail") or ""),
                reasoning_preamble_rule=_preamble_rule(raw),
                finish_reason=_as_finish_reason(raw.get("finish_reason")),
                **truncated_fields,
                rubric_verdict=rubric_verdict,
                # OMN-21842: the port's gate decision, so the receipt carries it.
                gate_record=gate_record,
                reasoning_preamble=str(raw.get("reasoning_preamble") or ""),
                # OMN-18297: the budget comparison, when one was performed.
                input_tokens_measured=_as_optional_int(
                    raw.get("input_tokens_measured")
                ),
                input_token_budget=_as_optional_int(raw.get("input_token_budget")),
                # OMN-19765: which backend the local BYOK route substituted,
                # when it did.
                substituted_from_backend_id=(
                    str(raw["substituted_from_backend_id"])
                    if raw.get("substituted_from_backend_id") is not None
                    else None
                ),
            )
        )
    return records


def _response_source_attempt(
    result: dict[str, object], attempts: list[ModelDelegateSkillAttemptRecord]
) -> ModelResponseSourceAttempt | None:
    """Carry the workflow's response-source marker onto the caller's terminal."""
    raw = result.get("attempts")
    if not isinstance(raw, list):
        raw = result.get("escalation_history")
    if not isinstance(raw, list | tuple):
        return None
    records = [item for item in raw if isinstance(item, dict)]
    sources = [
        index
        for index, item in enumerate(records)
        if item.get("supplied_response") is True
    ]
    if not sources:
        return None
    if len(sources) != 1:
        raise ValueError("response_source_attempt requires exactly one source marker")
    index = sources[0]
    attempt = attempts[index]
    return ModelResponseSourceAttempt(
        attempt_index=index, tier=attempt.tier, backend_id=attempt.backend_id
    )


def _preamble_rule(raw: dict[str, object]) -> str | None:
    """The reasoning-preamble rule a rung recorded, or None when no gate judged it.

    An empty string is the gate's own "field predates this record" value, not a
    rule, so it reads as None rather than as a rule named "".
    """
    value = raw.get("reasoning_preamble_rule")
    return str(value) if value else None


def _response_attempts_count(
    result: dict[str, object],
    attempts: list[ModelDelegateSkillAttemptRecord],
) -> int:
    """Keep an explicit terminal count authoritative; derive only for legacy ports."""
    if result.get("attempts_count") is not None:
        return _as_int(result["attempts_count"], default=1)
    return max(
        1,
        len(attempts),
        _as_int(result.get("compliance_attempts"), default=1),
        _as_int(result.get("escalation_count")) + 1,
    )


def _premium_counterfactual(
    result: dict[str, object],
    *,
    baseline_model: str,
) -> ModelPremiumCounterfactual | None:
    """Build the pinned premium counterfactual from measured tokens (OMN-13355).

    OMN-17427: priced against the RESOLVED baseline the receipt's savings figure
    uses, not a second guess at the model, so the counterfactual a row pins and
    the saving the receipt states share one baseline.
    """
    prompt_tokens, completion_tokens = _counterfactual_token_counts(result)
    return build_premium_counterfactual(
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        premium_model=baseline_model,
    )


def _elapsed_ms(started_monotonic: float) -> int:
    """Return whole milliseconds elapsed since a monotonic start reading."""
    return max(0, int((time.monotonic() - started_monotonic) * 1000.0))


def _queue_wait_ms(
    request: ModelDelegateSkillRequest, picked_up_at: datetime
) -> int | None:
    """Return publish-to-pickup milliseconds, or None when it was not measured.

    OMN-18852. ``published_at`` is stamped by the producer; a request without
    it yields ``None``, never ``0`` -- an unstamped request and an empty queue
    are different facts and must not render the same. A negative interval is
    producer/consumer clock skew rather than a negative wait, and is floored at
    zero: the measurement still happened, it is simply bounded below.
    """
    if request.published_at is None:
        return None
    delta_ms = (picked_up_at - request.published_at).total_seconds() * 1000.0
    return max(0, int(delta_ms))


QUEUE_BUDGET_EXHAUSTED = "queue_budget_exhausted"
"""Leading token of the terminal for a run whose queue wait spent its budget."""


def _remaining_execution_ms(
    execution_timeout_seconds: int, queue_wait_ms: int | None, spare_margin_ms: int
) -> int:
    """Return the execution window left once queue wait is deducted (OMN-22223).

    The caller times ``execution + margin`` from PUBLISH
    (omnibase_infra ``_terminal_wait_seconds``), so the runtime must time the
    same sum from publish: milliseconds spent in the queue are milliseconds
    the run no longer has. ``None`` (an unstamped request) deducts nothing --
    an unmeasured wait is not a zero wait. Zero or less means the queue spent
    the whole execution window.

    ``spare_margin_ms`` is the part of the delivery margin that is not needed
    to carry the terminal back. The caller is still waiting through it, so the
    wait is taken from it first and only the rest from the run.
    """
    charged_ms = max(0, (queue_wait_ms or 0) - spare_margin_ms)
    return execution_timeout_seconds * 1000 - charged_ms


def _request_ticket_id(request: ModelDelegateSkillRequest) -> str | None:
    """The ticket the caller named in the request metadata, or None.

    OMN-19514: the request carries the ticket in ``metadata`` because every
    released request consumer already accepts that map. A value that is not a
    ticket identifier is logged and dropped, never guessed into a ticket.
    """
    value = request.metadata.get(DELEGATION_TICKET_METADATA_KEY)
    if value is None:
        return None
    refusal = ticket_id_refusal(value)
    if refusal is not None:
        logger.warning(
            "delegate-skill request ticket refused (correlation_id=%s): %s",
            request.correlation_id,
            refusal,
        )
        return None
    return value


#: The delivery tag the workflow gateway stamps with the principal it authenticated for a command.
GATEWAY_PRINCIPAL_TAG = "source_tenant_principal_id"


def _delivery_principal_lane() -> str | None:
    """The authenticated principal the gateway stamped on the bound delivery, as a lane; None when absent or not a lane token.

    A gateway caller cannot name a lane (the delegate-skill payload schema allows four keys), so the principal the gateway
    verified is the only attribution its runs have (OMN-23331).
    """
    delivery = current_dispatch_envelope()
    if delivery is None:
        return None
    principal = delivery.metadata.tags.get(GATEWAY_PRINCIPAL_TAG)
    if principal is None:
        return None
    lane = f"principal:{principal}"
    if caller_lane_refusal(lane) is not None:
        logger.warning(
            "delegate-skill delivery principal is not a lane token: %s",
            caller_lane_refusal(lane),
        )
        return None
    return lane


def _request_caller_lane(request: ModelDelegateSkillRequest) -> str | None:
    """The lane the caller named in metadata, else the delivery's authenticated principal, else None; never guess a lane."""
    value = request.metadata.get(DELEGATION_CALLER_LANE_METADATA_KEY)
    if value is None:
        return _delivery_principal_lane()
    refusal = caller_lane_refusal(value)
    if refusal is not None:
        logger.warning(
            "delegate-skill request caller lane refused (correlation_id=%s): %s",
            request.correlation_id,
            refusal,
        )
        return None
    return value


def _request_session_id(request: ModelDelegateSkillRequest) -> str | None:
    """The caller's session, with dispatch's precedence and UUID spelling."""
    value = request.session_id or request.metadata.get("session_id")
    if value is None:
        return None
    try:
        return str(UUID(str(value)))
    except ValueError:
        logger.warning(
            "delegate-skill request session refused (correlation_id=%s): "
            "session_id %r is not a UUID",
            request.correlation_id,
            value,
        )
        return None


def _handback_text(port_stop_reason: str | None) -> str | None:
    """Why a typed hand-back happened, in the words the user reads (OMN-27471)."""
    try:
        return EnumDelegationHandbackReason(port_stop_reason or "").user_text
    except ValueError:
        return None


def _ladder_end_text(result: Mapping[str, object]) -> str:
    """Why no further model was asked, and each rung passed over (OMN-23108).

    Both are the port's own words: the ladder's stop reason and its
    ``skipped_rungs`` rows, each with its rule where the row names one. Carried
    in the message because the terminal's ``terminal_failure_reason`` is a
    closed list. Nothing is added for a fact the port did not state.
    """
    parts: list[str] = []
    stop = str(result.get("terminal_failure_reason") or "")
    if stop:
        parts.append(f"no further model asked: {stop}")
    rows = result.get("skipped_rungs")
    passed_over: list[str] = []
    for row in rows if isinstance(rows, list) else []:
        rule = f" ({row['rule']})" if row.get("rule") else ""
        passed_over.append(
            f"{row.get('tier')}/{row.get('backend_id')}{rule}: {row.get('reason')}"
        )
    if passed_over:
        parts.append(f"rungs passed over: {' | '.join(passed_over)}")
    return "".join(f"; {part}" for part in parts)


def _caller_reply(
    response: ModelDelegateSkillResponse,
) -> ModelDelegateSkillCompleted | ModelDelegateSkillFailed:
    """The terminal the caller is sent, saying what the stored row says (OMN-28293).

    A completed code answer that no test ran stays accepted, with no pass flag
    and no score.
    """
    terminal = delegate_skill_terminal_from_response(response)
    if not (
        isinstance(terminal, ModelDelegateSkillCompleted)
        and terminal.quality_gate_passed
        and ran_untested(terminal.rule_evaluations)
    ):
        return terminal
    return terminal.model_copy(
        update={
            "quality_gate_passed": None,
            "quality_score": None,
            "required_quality_bar": None,
            "score_vs_required_bar": None,
        }
    )


def _last_refusal_reasons(result: dict[str, object]) -> list[str]:
    """Return the quality check's reasons on the last escalation history row."""
    history = result.get("escalation_history")
    if isinstance(history, list | tuple) and history and isinstance(history[-1], dict):
        return _as_str_list(history[-1].get("failure_reasons"))
    return []


def _response_from_result(
    request: ModelDelegateSkillRequest,
    result: dict[str, object],
    *,
    tenant_id: str | None,
    queue_wait_ms: int | None,
    execution_duration_ms: int,
    budget_evidence: ModelDelegationBudgetEvidence | None,
    budget_source: str | None = None,
) -> ModelDelegateSkillResponse:
    raw_status = str(result.get("status", "completed"))
    is_known_status = raw_status in _TERMINAL_STATUSES
    status_value: Literal["completed", "failed", "timeout"] = (
        raw_status  # type: ignore[assignment]
        if is_known_status
        else "failed"
    )
    error_message = str(
        result.get("error_message") or result.get("failure_reason") or ""
    )
    if not is_known_status:
        error_message = f"runtime returned unknown terminal status {raw_status!r}"
    quality_failures = _as_str_list(
        result.get("quality_gates_failed", result.get("failure_reason", ""))
    )
    quality_gate_passed = bool(
        result.get("quality_gate_passed", result.get("quality_passed", False))
    )
    attempts = _attempt_records(result)
    # OMN-18925: a bus terminal whose retry never answered carries no check
    # fields of its own; the refused rung's history row holds the check's reasons.
    if (
        status_value == "failed"
        and "quality_gates_failed" not in result
        and not result.get("rule_evaluations")
        and not result.get("failed_acceptance_criteria")
        and attempts
        and attempts[-1].failure_class
        == EnumDelegationFailureClass.QUALITY_GATE_FAILED.value
    ):
        quality_failures = _last_refusal_reasons(result) or quality_failures
    # OMN-19436: the accepted rung decides the terminal's stop reason, else the
    # last recorded rung. A completed terminal whose history holds no accepted
    # rung (history from before OMN-16932 lists rejected rungs only) names none,
    # because the rung that answered was never recorded and a rejected rung's
    # truncation must not be read as the answer's.
    deciding_attempt = next(
        (
            attempt
            for attempt in attempts
            if attempt.acceptance_decision is EnumDelegationAcceptanceDecision.ACCEPT
        ),
        attempts[-1] if attempts and status_value != "completed" else None,
    )
    # OMN-15469: classify the terminal failure cause from the ladder BEFORE the
    # response is built, so the composite verdict (delegate_skill_succeeded) can
    # see it. A quota refusal that reaches here unclassified is the exact case
    # that used to terminalize as a success.
    terminal_failure_cause = resolve_terminal_failure_cause(
        attempts, error_message=error_message
    )
    explicit_terminal_failure_cause = _as_terminal_failure_cause(
        result.get("terminal_failure_cause")
    )
    # OMN-19004: the record decides. When the ladder shows the quality gate
    # refused the answers it got, a port's explicit provider cause (the last
    # rung's 429 on ``6ce51f77``) is the last thing that went wrong, not what
    # decided the run, and the response model refuses that contradiction.
    # Otherwise an explicit cause stays authoritative, as before.
    #
    # Operator RULING 2026-10-10T00:27:40Z: a run the handler budget cancelled
    # (``budget_cancelled_result``: status timeout, explicit cause timeout)
    # names timeout, whatever its earlier rungs record. The budget stopped the
    # ladder with a rung in flight, so the gate did not decide it; any earlier
    # gate refusals stay on their own rungs in ``attempts``.
    if (
        status_value == "timeout"
        and explicit_terminal_failure_cause
        is EnumDelegationTerminalFailureCause.TIMEOUT
    ):
        terminal_failure_cause = EnumDelegationTerminalFailureCause.TIMEOUT
    elif (
        terminal_failure_cause
        is not EnumDelegationTerminalFailureCause.QUALITY_GATE_REFUSED
    ):
        terminal_failure_cause = (
            explicit_terminal_failure_cause or terminal_failure_cause
        )
    # OMN-18925 AC18: a port that states no attempt made no provider call. The
    # response model admits a zero count only for a refusal before dispatch or a
    # run with no reachable rung, so every other zero-attempt result is the
    # former; a cause the port reported stays readable in the message.
    zero_attempt = (
        status_value != "completed"
        and not attempts
        and result.get("attempts_count") == 0
    )
    # OMN-23165: a run that made no provider call because no rung could be
    # called is handed back to its caller. The port states that fact on
    # ``terminal_failure_reason``; a zero-attempt refusal at the ingress
    # boundary stays ``refused_before_dispatch``.
    zero_attempt_no_rung_reachable = (
        zero_attempt
        and status_value == "failed"
        and result.get("operational_outcome") != "boundary_failure"
        and result.get("terminal_failure_reason")
        == EnumDelegationEndOfLadderReason.NO_RUNG_REACHABLE.value
        and terminal_failure_cause not in _NOT_AN_EXHAUSTED_LADDER
    )
    pre_dispatch_refusal = zero_attempt and not zero_attempt_no_rung_reachable
    refusal_reason: str | None = None
    if pre_dispatch_refusal:
        if explicit_terminal_failure_cause not in (
            None,
            EnumDelegationTerminalFailureCause.REFUSED_BEFORE_DISPATCH,
        ):
            error_message = (
                f"{error_message} (reported cause: "
                f"{explicit_terminal_failure_cause.value}; no attempt was made)"
            )
        terminal_failure_cause = (
            EnumDelegationTerminalFailureCause.REFUSED_BEFORE_DISPATCH
        )
        refusal_reason = str(result.get("terminal_failure_reason") or "") or None
        quality_failures = []
    # OMN-21264, decision D3: every model the developer chose was tried and none
    # was accepted, so the run goes back to its caller. Each attempt's own
    # cause stays on its attempt record; the run's cause names the hand-back,
    # and the message tells the caller plainly that the session does the task.
    #
    returned_to_caller = zero_attempt_no_rung_reachable or (
        status_value == "failed"
        and bool(attempts)
        and not any(attempt.quality_gate_passed for attempt in attempts)
        and terminal_failure_cause not in _NOT_AN_EXHAUSTED_LADDER
    )
    # OMN-23165: the reason is one word from a closed list, read from the whole
    # ladder record. The last rung's own cause stays on its attempt record, so a
    # quota refusal or a rejected key is still told apart there.
    returned_reason: str | None = None
    if returned_to_caller:
        port_stop_reason = str(result.get("terminal_failure_reason") or "") or None
        returned_reason = resolve_end_of_ladder_reason(
            attempts, port_stop_reason=port_stop_reason
        ).value
        terminal_failure_cause = EnumDelegationTerminalFailureCause.RETURNED_TO_CALLER
        if {attempt.failure_class for attempt in attempts} == {
            EnumDelegationFailureClass.CONTEXT_TOO_LARGE.value
        }:
            task_context.say_too_long()
        last_error = error_message or next(
            (a.error_message for a in reversed(attempts) if a.error_message), ""
        )
        error_message = (
            f"{RETURNED_TO_CALLER_MESSAGE} (reason: {returned_reason}; "
            f"last error: {last_error})"
            if last_error
            else f"{RETURNED_TO_CALLER_MESSAGE} (reason: {returned_reason})"
        )
        # The closed end-of-ladder list reads a declined prompt as a gate veto;
        # the port's typed hand-back says what the prompt needs.
        handback_text = _handback_text(port_stop_reason)
        if handback_text:
            error_message = f"{error_message}; {handback_text}"
        error_message += _ladder_end_text(result)
    score_vs_required_bar = _as_quality_score_comparison(
        result.get("score_vs_required_bar")
    )
    failed_acceptance_criteria = tuple(
        _as_str_list(result.get("failed_acceptance_criteria"))
    )
    if terminal_failure_cause is not None:
        quality_gate_passed = False
        # OMN-17979: the downgrade above is what makes a quality-failed response
        # at or above its bar, and the wire model REQUIRES such a response to
        # name the criterion it failed. Pre-fix it named nothing, so the
        # response could not be constructed and the command terminalized as an
        # auto-wiring boundary failure instead of a delegation terminal. The
        # criterion is stated from the typed cause plus the evidence actually
        # observed -- the validator's premise satisfied with a real reason, not
        # relaxed and not filled with a placeholder.
        if (
            score_vs_required_bar is EnumQualityScoreComparison.AT_OR_ABOVE_BAR
            and not failed_acceptance_criteria
        ):
            observed = error_message or "; ".join(
                attempt.error_message for attempt in attempts if attempt.error_message
            )
            criterion = f"terminal_failure_cause:{terminal_failure_cause.value}"
            failed_acceptance_criteria = (
                f"{criterion} ({observed})" if observed else criterion,
            )
    actual_cost_usd = _measured_cost_usd(result)
    if returned_to_caller:
        # OMN-21264: the run cost what every failed attempt cost.
        actual_cost_usd = max(
            actual_cost_usd, sum(attempt.cost_usd for attempt in attempts)
        )
    # OMN-20557: the session model the caller named outranks the port's.
    baseline = resolve_baseline_model(
        overlay=result.get("overlay", {}),
        store=result.get("store", {}),
        session_model=request_session_model(request)
        or str(
            result.get("model_cloud_baseline") or result.get("baseline_model") or ""
        ),
    )
    if returned_to_caller:
        # OMN-21264: no answer was accepted, so nothing was saved, whatever the
        # baseline or the pricing state.
        cost_savings_usd: float | None = 0.0
    elif (
        baseline.state == "BASELINE_UNRESOLVED"
        or _cost_measured(attempts, result) is False
    ):
        # OMN-21260: savings against an unpriced cost would be the full baseline
        # price, counted as measured. Unknown cost, unknown savings.
        cost_savings_usd = None
    elif status_value == "completed" and quality_gate_passed:
        estimate = _estimate_claude_cost_savings(
            result,
            actual_cost_usd=actual_cost_usd,
            baseline_model=baseline.model,
        )
        reported = result.get("cost_savings_usd")
        cost_savings_usd = (
            estimate
            if reported is None
            else max(_as_float(reported, default=estimate or 0.0), 0.0)
        )
    else:
        cost_savings_usd = 0.0
    manifest_version = _as_optional_int(result.get("pricing_manifest_version"))
    final_answer, response_reasoning = final_answer_text(str(result.get("content", "")))
    if returned_to_caller:
        # OMN-21264: no attempt's text was accepted, so none is the result. The
        # attempts keep their own evidence.
        final_answer, response_reasoning = "", ""
    if (
        response_reasoning
        and deciding_attempt is not None
        and response_reasoning not in deciding_attempt.reasoning_preamble
    ):
        # Keep the removed text on the existing wire evidence of the rung
        # that supplied it; older consumers cannot decode a new terminal key.
        updated_attempt = deciding_attempt.model_copy(
            update={
                "reasoning_preamble": "\n\n".join(
                    part
                    for part in (
                        deciding_attempt.reasoning_preamble,
                        response_reasoning,
                    )
                    if part
                )
            }
        )
        attempts = [
            updated_attempt if attempt is deciding_attempt else attempt
            for attempt in attempts
        ]
        deciding_attempt = updated_attempt
    return ModelDelegateSkillResponse(
        status=status_value,
        finish_reason=deciding_attempt.finish_reason if deciding_attempt else None,
        truncated=deciding_attempt.truncated if deciding_attempt else False,
        reasoning_preamble_rule=(
            deciding_attempt.reasoning_preamble_rule if deciding_attempt else None
        ),
        correlation_id=request.correlation_id,
        task_type=request.task_type,
        # OMN-14485: carry the resolved tenant onto the response so the terminal
        # event this becomes stamps a real tenant on the projection row.
        tenant_id=tenant_id,
        provenance=request.provenance,
        # OMN-17013 (DR-02): bind the receipt to a provider IDENTITY, never to the
        # address the rung was reached at. The bus dispatch port returns the parsed
        # terminal — an omnibase_core ModelDelegationCompleted/Failed payload — whose
        # declared ``provider`` (added by OMN-18079, omnibase_core#1675) is the
        # routing authority's own answer for who served the call. That model has
        # never carried ``delegated_to``; only the LOCAL in-process port hand-builds
        # that key, which is why reading it first left every BUS receipt falling
        # through to ``endpoint_url`` — a LAN address for local rungs — while the
        # real identity sat unread in the same payload.
        #
        # ``endpoint_url`` is deliberately NOT a fallback here. It is always present
        # on the wire, so keeping it would mean the absent-identity case is
        # indistinguishable from a resolved one for every downstream cost
        # attribution and provenance audit. An unrouted terminal drops ``provider``
        # entirely (the field carries ``exclude_if`` on None), and an explicit empty
        # is the honest rendering of that: the runtime resolves identity, the
        # receipt reports what it resolved.
        # OMN-18695: the credential's provenance, carried through unchanged.
        # Absent stays absent -- an unauthenticated local backend records no
        # source rather than a default one, so "resolved from the store" on a
        # receipt is always something that was observed.
        secret_source=_as_secret_source(result.get("secret_source")),
        secret_ref=(str(result["secret_ref"]) if result.get("secret_ref") else None),
        provider=str(result.get("provider") or result.get("delegated_to") or ""),
        model_name=str(result.get("model_name") or result.get("model_used") or ""),
        model_cloud_baseline=baseline.model,
        baseline_source=baseline.selection_case,
        baseline_state=baseline.state,
        pricing_manifest_version=(
            baseline.pricing_manifest_version
            if manifest_version is None
            else manifest_version
        ),
        prompt_text=request.prompt,
        # OMN-21088: the caller receives the final answer only. Reasoning the
        # provider returned with it is kept locally and in the attempt evidence.
        response=final_answer,
        quality_gate_passed=quality_gate_passed,
        quality_score=None
        if pre_dispatch_refusal
        else _as_float(result.get("quality_score")),
        required_quality_bar=None
        if pre_dispatch_refusal
        else _as_optional_float(result.get("required_quality_bar")),
        score_vs_required_bar=None if pre_dispatch_refusal else score_vs_required_bar,
        failed_acceptance_criteria=failed_acceptance_criteria,
        # OMN-28293: the per-rule record says whether a code answer was tested;
        # without it the projection stored an untested answer as passed.
        rule_evaluations=result.get("rule_evaluations") or (),
        terminal_failure_cause=terminal_failure_cause,
        terminal_failure_reason=returned_reason or refusal_reason,
        response_contract_evidence=result.get("response_contract_evidence"),
        budget_evidence=budget_evidence,
        budget_source=budget_source,
        preamble_chars=result.get("preamble_chars"),
        output_refusal=result.get("output_refusal"),
        quality_gates_failed=quality_failures,
        # OMN-18696: parsed, never reconstructed. A malformed payload is dropped
        # rather than coerced -- a refusal that names the wrong credential is
        # worse than one the caller has to read out of ``error_message``.
        credential_refusal=_as_credential_refusal(result.get("credential_refusal")),
        # OMN-18696 (second pass): parsed the same way and kept on its own
        # field. See the wire model for why this is not folded into the one
        # above.
        credential_withheld=_as_credential_withheld(result.get("credential_withheld")),
        error_message=error_message,
        metrics=ModelDelegateSkillResponseMetrics(
            input_tokens=_as_int(
                result.get("input_tokens", result.get("prompt_tokens", 0))
            ),
            output_tokens=_as_int(
                result.get("output_tokens", result.get("completion_tokens", 0))
            ),
            total_tokens=_as_int(result.get("total_tokens")),
            tokens_to_compliance=_as_int(result.get("tokens_to_compliance")),
            compliance_attempts=_as_int(result.get("compliance_attempts")),
            cost_usd=actual_cost_usd,
            cost_measured=_cost_measured(attempts, result),
            cost_savings_usd=cost_savings_usd,
            frontier_costs_usd=_frontier_cost_estimates(result),
            premium_counterfactual=_premium_counterfactual(
                result, baseline_model=baseline.model
            ),
            # OMN-19448: a result that names no latency (a budget-cancelled or
            # timed-out run, which the port never timed) reports the duration
            # this handler measured, never a fabricated 0 ms.
            latency_ms=_as_int(
                result.get(
                    "delegation_latency_ms",
                    result.get("latency_ms", execution_duration_ms),
                )
            ),
        ),
        escalation_count=_as_int(result.get("escalation_count")),
        attempts_count=_response_attempts_count(result, attempts),
        attempts=attempts,
        # OMN-21264: a run handed back to its caller carries no answer, so no
        # attempt is named as its source.
        response_source_attempt=None
        if returned_to_caller
        else _response_source_attempt(result, attempts),
        # OMN-18852: queue and execution as separate terminal facts. The
        # dispatch port reports neither -- both are measured by the handler,
        # which is the only party that knows when it picked the record up.
        queue_wait_ms=queue_wait_ms,
        execution_duration_ms=execution_duration_ms,
    ).retain_response_reasoning(response_reasoning)


def _request_with_declared_outputs_contract(
    request: ModelDelegateSkillRequest, declared: ModelDeclaredOutputs
) -> ModelDelegateSkillRequest:
    """Ask for the declared files through the request's existing contract seam.

    OMN-19599: the schema rides as ``response_contract``, so the quality gate
    already refuses a reply that is not the declared files before anything is
    accepted; the instruction tells the model the same thing in words. The
    request model refuses a caller contract beside ``declared_outputs``, so this
    never overwrites one.
    """
    return request.model_copy(
        update={
            "prompt": (
                f"{request.prompt}\n\n{render_declared_outputs_instruction(declared)}"
            ),
            "response_contract": build_declared_outputs_response_contract(declared),
        }
    )


def _terminal_with_output_files(
    terminal: ModelDelegateSkillCompleted | ModelDelegateSkillFailed,
    declared: ModelDeclaredOutputs,
) -> ModelDelegateSkillCompleted | ModelDelegateSkillFailed:
    """Stamp the accepted files and their manifest on a completed terminal.

    A failed terminal accepted no reply, so it names no files. The extract
    compute never raises on model output: every unsafe, undeclared, oversize
    or missing file is a typed refusal inside the manifest, so a completed
    terminal whose files do not match the declaration says so by name.
    """
    if not isinstance(terminal, ModelDelegateSkillCompleted):
        return terminal
    extracted = extract_declared_outputs(
        ModelDelegationOutputExtractRequest(
            response_text=terminal.response, declared_outputs=declared
        )
    )
    return terminal.model_copy(
        update={
            "output_manifest": extracted.manifest,
            "output_files": extracted.files,
        }
    )


#: The share of the time a claim has left that its dispatch may use (OMN-24903). The
#: rest is for writing the ending, so the wait is a share of the claim's own
#: deadline and not a second limit.
_DISPATCH_SHARE_OF_CLAIM = 0.99
#: Cancelled dispatches still cleaning up after their claim was ended (OMN-24903);
#: held here so the event loop does not drop a task before its cleanup finishes.
_ABANDONED_DISPATCHES: set[asyncio.Future[dict[str, object]]] = set()


def _seconds_until(instant: datetime) -> float:
    return (instant - datetime.now(UTC)).total_seconds()


def _discard_abandoned_dispatch(task: asyncio.Future[dict[str, object]]) -> None:
    """Drop an abandoned dispatch. Its answer is late and ends nothing."""
    _ABANDONED_DISPATCHES.discard(task)
    if not task.cancelled() and task.exception() is not None:
        logger.warning(
            "abandoned delegation dispatch raised during cleanup",
            exc_info=task.exception(),
        )


async def _cancel_claimed_dispatch(
    task: asyncio.Future[dict[str, object]], claim_deadline: datetime
) -> None:
    """Cancel a dispatch without letting its cleanup outlive the claim.

    The cleanup gets half of the time the claim has left and the ending keeps the
    other half, so no limit other than the claim's own deadline is involved.
    """
    task.cancel()
    await asyncio.wait({task}, timeout=max(0.0, _seconds_until(claim_deadline) / 2))
    if not task.done():
        _ABANDONED_DISPATCHES.add(task)
        task.add_done_callback(_discard_abandoned_dispatch)


async def _await_dispatch(
    dispatch_call: Awaitable[dict[str, object]],
    *,
    timeout: float,
    claim_deadline: datetime | None,
) -> dict[str, object]:
    """``asyncio.wait_for`` that returns before a claimed delivery's deadline.

    OMN-24903: ``wait_for`` waits for the cancelled dispatch to finish its
    cleanup, so a cleanup that never returns held the handler past the claim's
    deadline and no ending was recorded.
    """
    if claim_deadline is None:
        return await asyncio.wait_for(dispatch_call, timeout=timeout)
    task = asyncio.ensure_future(dispatch_call)
    before_deadline = _seconds_until(claim_deadline) * _DISPATCH_SHARE_OF_CLAIM
    try:
        done, _ = await asyncio.wait(
            {task}, timeout=max(0.0, min(timeout, before_deadline))
        )
        if not done:
            await _cancel_claimed_dispatch(task, claim_deadline)
            if not task.done() or task.cancelled():
                raise TimeoutError
        return task.result()
    except asyncio.CancelledError:
        if not task.done():
            await _cancel_claimed_dispatch(task, claim_deadline)
        raise


def _exception_summary(exc: Exception) -> str:
    """Name an exception without repeating the values a validation refused."""
    if isinstance(exc, ValidationError):
        detail = "; ".join(
            str(error["msg"])
            for error in exc.errors(include_input=False, include_url=False)
        )
    else:
        detail = str(exc)
    return f"{type(exc).__name__}: {detail}"


def _ended_by_error(
    request: ModelDelegateSkillRequest,
    progress: ModelDelegationDispatchProgress,
    exc: Exception,
) -> ModelDelegateSkillFailed:
    """The ending of a run whose own terminal was never built (OMN-18925).

    Before the port is called nothing ran, so the run was refused. After it, the
    cause and words the port reported are what the caller needs; the error that
    stopped the terminal is added to them and never replaces them.
    """
    summary = _exception_summary(exc)
    if progress.dispatch_started:
        stage = (
            "terminal_build"
            if progress.dispatch_returned
            else progress.failed_stage or progress.cancelled_stage or progress.stage
        )
        cause = next(
            (
                member
                for member in EnumDelegationTerminalFailureCause
                if member.value == progress.reported_cause
            ),
            EnumDelegationTerminalFailureCause.NO_TERMINAL,
        )
        message = f"delegation failed at stage={stage}: {summary}"
        if progress.reported_error:
            message = f"{message}; the run reported: {progress.reported_error}"
    else:
        cause = EnumDelegationTerminalFailureCause.REFUSED_BEFORE_DISPATCH
        message = f"run_not_started: {summary}; no rung was run"
    logger.error(
        "delegation ended by an error, correlation_id=%s: %s",
        request.correlation_id,
        message,
        exc_info=exc,
    )
    return ModelDelegateSkillFailed(
        status="failed",
        prompt_text=request.prompt,
        correlation_id=request.correlation_id,
        task_type=request.task_type,
        tenant_id=_request_tenant_id(request),
        provenance=request.provenance,
        error_message=message,
        terminal_failure_cause=cause,
        attempts_count=1 if progress.dispatch_started else 0,
    )


def _attributed_terminal(
    request: ModelDelegateSkillRequest,
    terminal: ModelDelegateSkillCompleted | ModelDelegateSkillFailed,
) -> ModelDelegateSkillCompleted | ModelDelegateSkillFailed:
    """Stamp the request's attribution and delivering command onto a terminal."""
    delivery = current_dispatch_envelope()
    attribution: dict[str, object] = {
        key: value
        for key, value in (
            ("ticket_id", _request_ticket_id(request)),
            ("caller_lane", _request_caller_lane(request)),
            ("session_id", _request_session_id(request)),
            ("trace_id", request.trace_id),
            ("span_id", request.span_id),
            ("command_id", None if delivery is None else delivery.envelope_id),
        )
        if value is not None
    }
    if not attribution:
        return terminal
    return terminal.model_copy(update=attribution)


class HandlerDelegateSkill:
    """Translate a typed delegation request to a runtime command via the port."""

    def __init__(
        self,
        event_bus: ProtocolDelegationEventBus | None = None,
        *,
        dispatch_port: ProtocolDelegationDispatchPort | None = None,
        idempotency_port: ProtocolDelegationIdempotencyPort | None = None,
        harness_overlay: ModelDelegationRoutingOverlay | None = None,
        probe_admission: ProbeAdmission | None = None,
    ) -> None:
        # OMN-18925: probe-provenance requests run through a per-check single
        # flight behind lane work; organic requests are never gated.
        self._probe_admission = (
            probe_admission if probe_admission is not None else ProbeAdmission()
        )
        # OMN-26219: kept so a pin on a kind: harness backend can be published to the harness
        # handler even when the runtime injected its own dispatch port (see _harness_route).
        self._event_bus = event_bus
        self._harness_overlay = harness_overlay
        self._port_injected = dispatch_port is not None
        # OMN-18887: the correlation-keyed claim. Injected on the same terms as
        # the dispatch port and resolved by the same ports package, so this
        # handler owns a protocol rather than a database, and every one of the
        # four construction sites gets the check without being touched.
        if idempotency_port is not None:
            self._idempotency_port: ProtocolDelegationIdempotencyPort | None = (
                idempotency_port
            )
        else:
            from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_selection import (
                select_delegation_idempotency_port,
            )

            self._idempotency_port = select_delegation_idempotency_port()
        if dispatch_port is not None:
            # OMN-19998: the deployed runtime injects its own bus port, which has no
            # harness route; a pin to a ``kind: harness`` backend must still reach the
            # harness handler, so the injected port is wrapped (or kept, when it has
            # no bus to publish on).
            from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_harness_pin_dispatch import (
                with_harness_pin,
            )

            self._dispatch_port: ProtocolDelegationDispatchPort = with_harness_pin(
                dispatch_port
            )
        else:
            # Transport-aware port selection is owned by the ports package, not
            # this domain handler. A bus-less or in-memory single-process runtime
            # resolves to the in-process local port (routing + canonical effect +
            # quality gate + sqlite evidence row, OMN-13160/OMN-13601); an external
            # broker bus resolves to the runtime publish/await port. Imported
            # lazily to avoid a construction-time import cycle with the ports
            # package, which references this handler's port protocol.
            from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_selection import (
                select_delegation_dispatch_port,
            )

            self._dispatch_port = select_delegation_dispatch_port(event_bus)

    def _harness_route(
        self, backend_id: str | None
    ) -> HarnessDelegationDispatch | None:
        """The harness dispatch for a pin the routing overlay declares a harness backend (OMN-26219).

        The runtime auto-wiring injects its own dispatch port, which knows nothing of the
        harness handler, so the pin has to be sent here, ahead of the injected port. Only an
        injected port on a real broker bus takes this route: the port this handler selects
        for itself already carries the harness branch, and an in-memory bus has no harness
        handler consuming the command.
        """
        if backend_id is None or not self._port_injected or self._event_bus is None:
            return None
        from omnibase_core.event_bus.event_bus_inmemory import EventBusInmemory

        if isinstance(self._event_bus, EventBusInmemory):
            return None
        from omnimarket.handlers.routing import routing_tiers_path as rtp
        from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_runtime_delegation_dispatch import (
            load_runtime_delegation_dispatch_config,
        )

        overlay = (
            self._harness_overlay
            if self._harness_overlay is not None
            else rtp.load_delegation_routing_overlay()
        )
        try:
            harness = HarnessDelegationDispatch(
                event_bus=self._event_bus,
                config=load_runtime_delegation_dispatch_config(),
                overlay=overlay,
            )
        except ValueError:
            # The node contract declares no harness-execute route: stay on the injected port.
            return None
        return harness if harness.admits(backend_id) else None

    def _refuse_uncarried_settings(self, request: ModelDelegateSkillRequest) -> None:
        """Refuse, by name, a prompt setting a pinned harness call cannot carry (OMN-15482).

        ``ModelHarnessBackendCallRequest`` has no field for any of the three, whichever
        port would publish or run it, so the check sits ahead of all of them.
        """
        uncarried = [
            name
            for name in ("system_prompt", "temperature", "response_format")
            if getattr(request, name) is not None
        ]
        backend_id = request.backend_id
        if backend_id is None or not uncarried:
            return
        from omnimarket.handlers.routing import routing_tiers_path as rtp

        overlay = (
            self._harness_overlay
            if self._harness_overlay is not None
            else rtp.load_delegation_routing_overlay()
        )
        if declares_harness(overlay, backend_id) or declares_claude_api(
            overlay, backend_id
        ):
            raise DispatchOptionRefusedError(
                f"{', '.join(uncarried)}: not carried by the harness call to backend "
                f"{backend_id}; send the request without it, or to a backend that is "
                "not a harness"
            )

    async def _dispatch_and_build_terminal(
        self,
        request: ModelDelegateSkillRequest,
        *,
        claim_deadline: datetime | None = None,
    ) -> ModelDelegateSkillCompleted | ModelDelegateSkillFailed:
        """End the run, whatever raises on the way to its terminal.

        OMN-24903 ended a claimed delivery here; a direct call has no claim and
        its caller needs the reason just the same (OMN-18925).
        """
        progress = ModelDelegationDispatchProgress()
        try:
            return await self._admit_and_build_terminal(
                request, progress=progress, claim_deadline=claim_deadline
            )
        except Exception as exc:
            return _attributed_terminal(
                request, _ended_by_error(request, progress, exc)
            )

    async def _admit_and_build_terminal(
        self,
        request: ModelDelegateSkillRequest,
        *,
        progress: ModelDelegationDispatchProgress,
        claim_deadline: datetime | None,
    ) -> ModelDelegateSkillCompleted | ModelDelegateSkillFailed:
        """Admit the request (OMN-18925), then dispatch it and build its terminal."""
        verdict = self._probe_admission.admit(request)
        if not verdict.admitted:
            return ModelDelegateSkillFailed(
                status="failed",
                prompt_text=request.prompt,
                correlation_id=request.correlation_id,
                task_type=request.task_type,
                tenant_id=_request_tenant_id(request),
                provenance=request.provenance,
                error_message=(
                    f"{PROBE_NOT_ADMITTED_PREFIX}: reason={verdict.reason}; "
                    "a probe request runs once per check per minimum interval "
                    "and never ahead of lane work, so no rung was run "
                    "(OMN-18925)"
                ),
                terminal_failure_cause=(
                    EnumDelegationTerminalFailureCause.REFUSED_BEFORE_DISPATCH
                ),
                attempts_count=0,
            )
        if is_probe(request):
            return await self._dispatch_and_build_terminal_admitted(
                request, progress=progress, claim_deadline=claim_deadline
            )
        with self._probe_admission.organic_flight():
            return await self._dispatch_and_build_terminal_admitted(
                request, progress=progress, claim_deadline=claim_deadline
            )

    async def _dispatch_and_build_terminal_admitted(
        self,
        request: ModelDelegateSkillRequest,
        *,
        progress: ModelDelegationDispatchProgress,
        claim_deadline: datetime | None,
    ) -> ModelDelegateSkillCompleted | ModelDelegateSkillFailed:
        """Dispatch, build the terminal, and stamp the request's attribution.

        OMN-19514 / OMN-19860: every terminal this handler builds -- completed,
        refused, timed out, failed or runtime shutdown -- carries the ticket,
        caller lane and UUID session the caller named. Stamp them in one place
        so a future terminal path cannot forget them and the projection can
        join the run to its ticket and identify who issued it.

        OMN-20383: the same place stamps ``command_id``, the id of the delivering
        command message the OMN-18887 claim keys on, so two commands sharing a
        correlation yield terminals that differ in it. No bound delivery (a
        direct call) leaves it absent rather than substituting another id.

        OMN-19437: the same place copies the command's ``trace_id`` and
        ``span_id``, so every terminal path answers with the ids of the command
        it answers. A command that carried none leaves them absent.
        """
        declared = request.declared_outputs
        terminal = await self._dispatch_and_build_untagged_terminal(
            request
            if declared is None
            else _request_with_declared_outputs_contract(request, declared),
            progress=progress,
            claim_deadline=claim_deadline,
        )
        if declared is not None:
            terminal = _terminal_with_output_files(terminal, declared)
        return _attributed_terminal(request, terminal)

    async def _dispatch_and_build_untagged_terminal(
        self,
        request: ModelDelegateSkillRequest,
        *,
        progress: ModelDelegationDispatchProgress,
        claim_deadline: datetime | None,
    ) -> ModelDelegateSkillCompleted | ModelDelegateSkillFailed:
        """Dispatch the request and return the typed TERMINAL variant.

        On any dispatch exception, returns ``status="failed"`` with the error text
        rather than propagating — failed delegations must remain observable.

        OMN-15469: the return value is the contract's ONE terminal for this
        command (this handler self-publishes nothing; the definition-B wiring
        owns publication). Which of the contract's two declared terminal events
        it becomes is selected by the returned CLASS —
        ``ModelDelegateSkillCompleted`` vs ``ModelDelegateSkillFailed``, both
        declared in the contract. A bare ``ModelDelegateSkillResponse`` matches
        neither declaration, and the wiring then falls back to the contract's
        SUCCESS terminal, which is how a command whose every attempt was
        refused with HTTP 429 terminalized as completed and reported
        ``ok=true`` to the caller.
        """
        # OMN-14485: resolve the tenant identity ONCE at request-acceptance and
        # carry it onto the response (and thus the auto-published terminal event
        # node_projection_delegation reads). Precedence mirrors the local dispatch
        # port and HandlerDelegationWorkflow: a verified request-carried tenant_id
        # wins; otherwise the ONEX_TENANT_ID interim (OMN-14058) applies; else None.
        # The dispatch port still receives the verified request tenant_id (OMN-14349
        # seam) — the env-var interim is a projection-stamping fallback, not a
        # verified-identity source at the port boundary.
        #
        # OMN-18699 adds the last step, and only the last step: this install's
        # OWN minted identity, read from the local store by reference. This
        # handler serves BOTH the bus and the bus-less local path, so the reader
        # is the non-raising one -- a bus runtime has no local store, reads
        # None, and behaves exactly as it did before. It is still never the
        # house constant. Without this step a local run that HAD minted an
        # identity would have its evidence row stamped with it (the port
        # resolves the same identity) while its RECEIPT carried None, which is
        # the split AC "receipts carry the minted identity" exists to refuse.
        resolved_tenant_id = _request_tenant_id(request)
        # OMN-18852: PICKUP is here, and the budget below is measured from
        # here -- not from the record's publish time. That was already true
        # before this change (``asyncio.wait_for`` starts when ``handle`` is
        # entered) and is now stated rather than inferred, because the two
        # intervals are reported separately on the terminal and a reader has
        # to know which one the budget governs. The monotonic clock times the
        # work; the wall clock is only for the interval against the producer's
        # own stamp, which lives in another process.
        # OMN-28148: a run taken up again keeps the queue wait of its first
        # pickup and the execution time it had used, so the downtime between
        # two runtimes is charged to neither.
        resumed = _current_resumed_run.get()
        if resumed is None:
            picked_up_monotonic = time.monotonic()
            queue_wait_ms = _queue_wait_ms(request, datetime.now(UTC))
        else:
            picked_up_monotonic = time.monotonic() - resumed.executed_ms / 1000.0
            queue_wait_ms = resumed.queue_wait_ms
        execution_budget = resolve_task_class_execution_budget(request.task_type)
        # OMN-21344 AC2: the terminal names the contract entry or overlay
        # file this budget came from, and the receipt copies it.
        budget_source = execution_budget_source(request.task_type)
        requested_timeout_seconds = request.requested_timeout_seconds
        timeout_ceiling_seconds = execution_budget.task_class_timeout_ceiling_seconds
        if (
            requested_timeout_seconds is not None
            and requested_timeout_seconds > timeout_ceiling_seconds
        ):
            return ModelDelegateSkillFailed(
                status="failed",
                prompt_text=request.prompt,
                correlation_id=request.correlation_id,
                task_type=request.task_type,
                tenant_id=resolved_tenant_id,
                provenance=request.provenance,
                budget_refusal=ModelDelegationBudgetRefusal(
                    reason=(
                        EnumDelegationBudgetRefusalReason.TIMEOUT_EXCEEDS_TASK_CLASS_CEILING
                    ),
                    task_type=request.task_type,
                    requested_timeout_seconds=requested_timeout_seconds,
                    task_class_timeout_ceiling_seconds=timeout_ceiling_seconds,
                ),
                budget_source=budget_source,
                error_message=(
                    "timeout_exceeds_task_class_ceiling: "
                    f"requested_timeout_seconds={requested_timeout_seconds}; "
                    f"task_type={request.task_type}; "
                    "task_class_timeout_ceiling_seconds="
                    f"{timeout_ceiling_seconds}"
                ),
                # OMN-19448: a refusal before dispatch has no ladder to derive a
                # cause from, so the terminal names the event itself.
                terminal_failure_cause=(
                    EnumDelegationTerminalFailureCause.REFUSED_BEFORE_DISPATCH
                ),
                # OMN-19004: nothing was attempted, so the count says zero.
                attempts_count=0,
            )
        # OMN-21325: the contract-declared prompt size bound, checked before
        # any rung is resolved so an oversized task reaches no model.
        prompt_bytes = len(request.prompt.encode("utf-8"))
        max_prompt_bytes = load_prompt_size_bound().max_prompt_bytes
        if prompt_bytes > max_prompt_bytes:
            return ModelDelegateSkillFailed(
                status="failed",
                prompt_text=request.prompt,
                correlation_id=request.correlation_id,
                task_type=request.task_type,
                tenant_id=resolved_tenant_id,
                provenance=request.provenance,
                error_message=(
                    "prompt_exceeds_size_bound: "
                    f"prompt_bytes={prompt_bytes}; "
                    f"max_prompt_bytes={max_prompt_bytes}; "
                    f"task_type={request.task_type}"
                ),
                terminal_failure_cause=(
                    EnumDelegationTerminalFailureCause.REFUSED_BEFORE_DISPATCH
                ),
                attempts_count=0,
            )
        impossible_bound = _output_bounds_no_answer_can_meet(request.response_contract)
        if impossible_bound is not None:
            return ModelDelegateSkillFailed(
                status="failed",
                prompt_text=request.prompt,
                correlation_id=request.correlation_id,
                task_type=request.task_type,
                tenant_id=resolved_tenant_id,
                provenance=request.provenance,
                error_message=(
                    f"output_bounds_no_answer_can_meet: {impossible_bound}; "
                    f"task_type={request.task_type}; no rung was run"
                ),
                terminal_failure_cause=(
                    EnumDelegationTerminalFailureCause.REFUSED_BEFORE_DISPATCH
                ),
                attempts_count=0,
            )
        execution_timeout_seconds = (
            timeout_ceiling_seconds
            if requested_timeout_seconds is None
            else requested_timeout_seconds
        )
        budget_evidence = budget_evidence_for(
            execution_budget, budget_source, requested_timeout_seconds
        )
        # OMN-21326: a caller who named a timeout is answered inside it plus the
        # declared grace. The delivery margin stays the allowance for a run
        # whose timeout nobody named, where it also carries a second rung.
        requested_grace_seconds: int | None = getattr(
            execution_budget, "requested_timeout_grace_seconds", None
        )
        wait_allowance_seconds = (
            requested_grace_seconds
            if requested_timeout_seconds is not None
            and requested_grace_seconds is not None
            else execution_budget.terminal_delivery_margin_seconds
        )
        # OMN-22223 AC2: the caller waits execution + the declared margin. A
        # grace larger than that margin would let this handler wait past the
        # caller and record a terminal nobody reads, so it is clamped to it.
        wait_allowance_seconds = min(
            wait_allowance_seconds, execution_budget.terminal_delivery_margin_seconds
        )
        # OMN-22223 AC1: the budget is measured from publish, like the caller's.
        # AC3: whatever the margin holds beyond the allowance above is time the
        # caller still waits. It is zero unless a named limit has its own grace.
        spare_margin_ms = (
            execution_budget.terminal_delivery_margin_seconds - wait_allowance_seconds
        ) * 1000
        # OMN-28148: a run taken up again was already admitted; it gets what is
        # left of its own window and is never refused as a queued command.
        remaining_execution_ms = (
            _remaining_execution_ms(
                execution_timeout_seconds, queue_wait_ms, spare_margin_ms
            )
            if resumed is None
            else max(1, execution_timeout_seconds * 1000 - resumed.executed_ms)
        )
        if remaining_execution_ms <= 0:
            return ModelDelegateSkillFailed(
                status="failed",
                prompt_text=request.prompt,
                correlation_id=request.correlation_id,
                task_type=request.task_type,
                tenant_id=resolved_tenant_id,
                provenance=request.provenance,
                error_message=(
                    f"{QUEUE_BUDGET_EXHAUSTED}: "
                    f"queue_wait_ms={queue_wait_ms}; "
                    f"execution_timeout_seconds={execution_timeout_seconds}; "
                    f"task_type={request.task_type}; the service is full: this "
                    f"request waited {(queue_wait_ms or 0) // 1000} s to be "
                    "picked up, which used up its time, so no rung was run; a "
                    "new try will wait about as long: do not resend it, report "
                    "this refusal as the route's answer (OMN-22223, OMN-20879)"
                ),
                # Nothing was dispatched, which is what this cause (and a zero
                # attempt count) already say; the leading token names why.
                terminal_failure_cause=(
                    EnumDelegationTerminalFailureCause.REFUSED_BEFORE_DISPATCH
                ),
                attempts_count=0,
                queue_wait_ms=queue_wait_ms,
                execution_duration_ms=0,
                budget_evidence=budget_evidence,
                budget_source=budget_source,
            )
        dispatch_execution_timeout_seconds = math.ceil(remaining_execution_ms / 1000)
        # OMN-20557 / OMN-21752: the session model rides a context variable,
        # not a dispatch() keyword -- see session_model.py.
        session_token = bind_session_model(request, self._dispatch_port)
        progress.dispatch_started = True
        progress_token = current_dispatch_progress.set(progress)
        try:
            # OMN-15504: bound the AWAIT, not merely the code around it. The
            # dispatch is a single await, so there is no loop body in which a
            # deadline could be re-checked -- a bound expressed anywhere but
            # here would never be evaluated once the port stopped resolving.
            # The port's terminal waiter owns its declared delivery margin, so
            # this outer cancellation point must include that same interval.
            # _await_dispatch CANCELS the dispatch on expiry, as wait_for does,
            # rather than orphaning it, which matters because an abandoned dispatch keeps
            # the runtime port's correlation-scoped broker subscription open
            # and hands the same stall to the next record.
            self._refuse_uncarried_settings(request)
            harness = self._harness_route(request.backend_id)
            if harness is not None and request.backend_id is not None:
                dispatch_call: Awaitable[dict[str, object]] = harness.dispatch(
                    prompt=request.prompt,
                    task_type=request.task_type,
                    correlation_id=request.correlation_id,
                    wait=request.wait,
                    execution_timeout_seconds=dispatch_execution_timeout_seconds,
                    tenant_id=request.tenant_id,
                    backend_id=request.backend_id,
                    attribution=_request_attribution(request) or None,
                )
            else:
                dispatch_call = self._dispatch_port.dispatch(
                    prompt=request.prompt,
                    task_type=request.task_type,
                    correlation_id=request.correlation_id,
                    max_tokens=request.max_tokens,
                    source_file_path=request.source_file_path,
                    source_session_id=request.session_id
                    or request.metadata.get("session_id"),
                    wait=request.wait,
                    execution_timeout_seconds=dispatch_execution_timeout_seconds,
                    terminal_delivery_margin_seconds=(
                        execution_budget.terminal_delivery_margin_seconds
                    ),
                    quality_contract_mode=request.quality_contract_mode,
                    acceptance_criteria=request.acceptance_criteria,
                    # OMN-14349: thread the verified tenant_id (stamped upstream by
                    # OMN-14208 Path A's ingress node from a verified source, never
                    # self-reported) to the dispatch port. A stamp that stops here is
                    # dead on arrival -- this is the seam pinned by
                    # test_handler_propagates_verified_tenant_id_to_dispatch_port.
                    tenant_id=request.tenant_id,
                    # OMN-18172: carry the canonical typed classifier into the
                    # selected dispatch path. None remains explicit legacy /
                    # unclassified provenance and is never promoted to synthetic.
                    provenance=request.provenance,
                    # OMN-15180: thread the optional wire-level backend pin to the
                    # dispatch port. A pin that stops here is dead on arrival -- this
                    # is the seam pinned by
                    # test_handler_propagates_backend_id_pin_to_dispatch_port.
                    backend_id=request.backend_id,
                    # OMN-15193: thread the optional wire-level declared response
                    # contract to the dispatch port. A contract that stops here is
                    # dead on arrival -- this is the seam pinned by
                    # test_handler_propagates_response_contract_to_dispatch_port.
                    response_contract=request.response_contract,
                    # OMN-15482: thread the three completion-shaping parameters to
                    # the dispatch port. Each one stopping here is precisely the
                    # silent-drop defect this ticket closes -- pinned by
                    # test_handler_propagates_completion_shaping_to_dispatch_port.
                    system_prompt=request.system_prompt,
                    temperature=request.temperature,
                    response_format=request.response_format,
                    # OMN-18931: only when true -- see _NoEscalationDispatchKwargs.
                    **_no_escalation_dispatch_kwargs(request),
                    # OMN-20606: only when named -- see _AttributionDispatchKwargs.
                    **_attribution_dispatch_kwargs(request),
                    # OMN-20844 step 2: only when named.
                    **_model_dispatch_kwargs(request),
                    # OMN-23162: only when carried -- see _ProbeLadderDispatchKwargs.
                    **_probe_ladder_dispatch_kwargs(request),
                    # OMN-21077: only when named -- see _NamedTestsDispatchKwargs.
                    **_named_tests_dispatch_kwargs(
                        request, self._dispatch_port.dispatch
                    ),
                    # OMN-19448: evidence only, when the port accepts the keywords.
                    **_terminal_measure_dispatch_kwargs(
                        request, queue_wait_ms, self._dispatch_port.dispatch
                    ),
                )
            result = await _await_dispatch(
                dispatch_call,
                timeout=remaining_execution_ms / 1000.0 + wait_allowance_seconds,
                claim_deadline=claim_deadline,
            )
        except asyncio.CancelledError:
            # OMN-28148: a run the next runtime can take up again is not ended.
            # The cancellation escapes, so the bus keeps the record's offset and
            # delivers it again (OMN-19260); no terminal is written here.
            hand_back = _current_hand_back.get()
            if hand_back is not None and hand_back(
                _elapsed_ms(picked_up_monotonic), queue_wait_ms
            ):
                raise
            progress.finalize_run_steps(
                "runtime_shutdown", "runtime shut down during the run"
            )
            # OMN-20117: the runtime is shutting down under this run (a
            # redeploy, restart or stop). The runtime drains running dispatches
            # first and cancels the ones still running while its producer is
            # open, so this is the last moment the caller can be told. Letting
            # the cancellation escape returns nothing for the wiring to publish,
            # which is how a collaborator's request on 2026-09-29 waited out its
            # 300 s window in silence. The terminal is returned instead, and
            # handle() records it against the delivery, so a redelivery of the
            # same record answers with it rather than running the delegation
            # again. The cancellation is consumed deliberately: the run is over
            # and this terminal is its outcome.
            current = asyncio.current_task()
            if current is not None:
                current.uncancel()
            return ModelDelegateSkillFailed(
                status="failed",
                prompt_text=request.prompt,
                correlation_id=request.correlation_id,
                task_type=request.task_type,
                tenant_id=resolved_tenant_id,
                provenance=request.provenance,
                error_message=(
                    "the runtime running this delegation shut down (redeploy, "
                    "restart or stop) before it finished; nothing was lost on the "
                    "caller's side and the request can be sent again (OMN-20117)"
                ),
                terminal_failure_cause=(
                    EnumDelegationTerminalFailureCause.RUNTIME_SHUTDOWN
                ),
                # OMN-18925: a run stopped after routing names what it ran on.
                model_name=str(
                    (progress.in_flight_attempt or {}).get("model_id") or ""
                ),
                provider=progress.in_flight_endpoint_ref or "",
                queue_wait_ms=queue_wait_ms,
                execution_duration_ms=_elapsed_ms(picked_up_monotonic),
                budget_evidence=budget_evidence,
                budget_source=budget_source,
            )
        except TimeoutError:
            # OMN-15504/OMN-19619: the handler's own budget expired. This is not
            # routed through resolve_terminal_failure_cause(), because no
            # provider attempt reported it; the handler owns the cancellation
            # and names that terminal fact directly as TIMEOUT.
            # OMN-18852: report the queue wait alongside the budget when it was
            # measured. "Exceeded the 240 s budget" is the same sentence for a
            # job that genuinely ran 240 s and for one that sat 445 s in a
            # queue and then ran 3 s, and the remedies are opposite. When the
            # producer stamped nothing the clause is omitted entirely rather
            # than reported as zero -- the refusal states what was observed.
            queue_clause = ""
            if queue_wait_ms is not None:
                from_margin_ms = min(queue_wait_ms, spare_margin_ms)
                charged = (
                    "deducted from the budget, which is measured from publish"
                    if from_margin_ms == 0
                    else (
                        f"{from_margin_ms} ms taken from the delivery margin, "
                        f"{queue_wait_ms - from_margin_ms} ms deducted from the run"
                    )
                )
                queue_clause = (
                    f"; measured queue wait before pickup: {queue_wait_ms} ms "
                    f"({charged})"
                )
            # OMN-17427: the terminal is built from what the dispatch already
            # learned, not from nothing. Cancelled at stage=inference, a run had
            # already been routed, had resolved its key and had made calls; C29
            # run 37977092319 lost all of it and its receipt named no backend,
            # model, key source or attempt.
            cancelled_stage = progress.cancelled_stage or progress.stage
            progress.finalize_run_steps(
                "timeout",
                f"handler execution budget expired at stage={cancelled_stage}",
            )
            return _caller_reply(
                _response_from_result(
                    request,
                    budget_cancelled_result(
                        progress,
                        cancel_message=(
                            f"delegation exceeded the handler execution budget of "
                            f"{execution_timeout_seconds}s (plus a "
                            f"{wait_allowance_seconds}s allowance) and was cancelled at "
                            f"stage={cancelled_stage}; "
                            "the consumer commits "
                            "this terminal instead of being evicted mid-handle "
                            f"(OMN-15504){queue_clause}"
                        ),
                        cancelled_stage=cancelled_stage,
                    ),
                    tenant_id=resolved_tenant_id,
                    queue_wait_ms=queue_wait_ms,
                    execution_duration_ms=_elapsed_ms(picked_up_monotonic),
                    budget_evidence=budget_evidence,
                    budget_source=budget_source,
                )
            )
        except Exception as exc:
            # A cut connection raises a type with no words; the type is the reason.
            detail = str(exc).strip() or type(exc).__name__
            failure_cause = resolve_terminal_failure_cause((), error_message=detail)
            # OMN-18925: a path that refuses an option has published nothing, so
            # the run was refused: no attempt, and the refusal's own code.
            option_refusal: str | None = None
            if isinstance(exc, DispatchOptionRefusedError):
                option_refusal = exc.refusal_code
                failure_cause = (
                    EnumDelegationTerminalFailureCause.REFUSED_BEFORE_DISPATCH
                )
            progress.finalize_run_steps(
                "unknown" if failure_cause is None else failure_cause.value, detail
            )
            return ModelDelegateSkillFailed(
                status="failed",
                prompt_text=request.prompt,
                correlation_id=request.correlation_id,
                task_type=request.task_type,
                # OMN-14485: a failed delegation still writes a projection row —
                # stamp the resolved tenant so per-tenant failure visibility holds.
                tenant_id=resolved_tenant_id,
                provenance=request.provenance,
                error_message=(
                    detail
                    if claim_deadline is None
                    else f"{detail} (stage reached: "
                    f"{progress.failed_stage or progress.stage})"
                ),
                queue_wait_ms=queue_wait_ms,
                execution_duration_ms=_elapsed_ms(picked_up_monotonic),
                # OMN-15469: a dispatch exception is a failure terminal, so it
                # must carry the FAILED class identity. Returning the base
                # response here routed hard dispatch failures onto the SUCCESS
                # terminal by map-miss fallback.
                terminal_failure_cause=failure_cause,
                terminal_failure_reason=option_refusal,
                attempts_count=1 if option_refusal is None else 0,
                budget_evidence=budget_evidence,
                budget_source=budget_source,
            )

        finally:
            current_dispatch_progress.reset(progress_token)
            if session_token is not None:
                current_session_model.reset(session_token)

        progress.dispatch_returned = True
        progress.reported_cause = str(result.get("terminal_failure_cause") or "")
        progress.reported_error = str(
            result.get("error_message") or result.get("failure_reason") or ""
        )
        result = drop_saving_priced_elsewhere(
            result, request, session_token is not None
        )
        return _caller_reply(
            _response_from_result(
                request,
                result,
                tenant_id=resolved_tenant_id,
                queue_wait_ms=queue_wait_ms,
                execution_duration_ms=_elapsed_ms(picked_up_monotonic),
                budget_evidence=budget_evidence,
                budget_source=budget_source,
            )
        )

    def _may_hand_back(
        self,
        port: ProtocolDelegationHandBackPort,
        request: ModelDelegateSkillRequest,
    ) -> bool:
        """Whether a second take of this run would repeat nothing (OMN-28148).

        The claim must outlive the process, the installed bus must deliver a
        cancelled delivery again, the contract must allow a second delivery, and the run must go through the delegation workflow, which
        absorbs a repeated request for a correlation it already holds. A harness
        run has no such record: a second take would start the harness again.
        """
        return (
            port.survives_process
            and bus_redelivers_cancelled_delivery()
            and failed_delivery_redelivers()
            and self._harness_route(request.backend_id) is None
        )

    async def handle(
        self, request: ModelDelegateSkillRequest
    ) -> ModelDelegateSkillCompleted | ModelDelegateSkillFailed | None:
        """Claim a command, serve its held terminal, or keep a late result as evidence."""
        port = self._idempotency_port
        if port is None:
            return await self._dispatch_and_build_terminal(request)

        # OMN-18887: the claim keys on the DELIVERING RECORD, which the runtime
        # binds around this dispatch. After OMN-18958 that envelope's id IS the
        # wire message id, so a redelivery of one record carries the same value
        # and a genuinely new command carries a different one -- even when a
        # caller reuses the correlation, which callers do.
        #
        # No bound envelope means no delivery: a direct call, the bus-less CLI,
        # or another handler composing this one. None of those is a redelivery,
        # so there is nothing to suppress and the claim is skipped rather than
        # faked against a substitute key.
        delivery = current_dispatch_envelope()
        if delivery is None:
            return await self._dispatch_and_build_terminal(request)
        delivery_id = delivery.envelope_id

        # OMN-27774: a correlation names one operation on one input. Another
        # command that holds it with different content is refused before any
        # dispatch, so no earlier completion on the shared correlation can
        # answer this one. A true replay carries the same input and runs.
        # OMN-28298: building the reap context reads contract files, and the
        # first read parses them, so it runs off the loop with the store calls.
        context, context_cancelled = await claim_store_call(
            partial(_request_reap_context, request)
        )

        def check_and_claim() -> UUID | ModelDelegationClaimOutcome:
            # OMN-28298: one step under the store lock, so two commands on one
            # correlation cannot both pass the check before either claims.
            if isinstance(port, ProtocolDelegationCorrelationGuardPort):
                other = port.conflicting_delivery(
                    delivery_id=delivery_id,
                    correlation_id=request.correlation_id,
                    input_identity=request_input_identity(request),
                )
                if other is not None:
                    return other
            return port.claim(
                delivery_id=delivery_id,
                correlation_id=request.correlation_id,
                reap_context=context,
            )

        claim_deadline = None if context is None else context.deadline_at
        outcome, cancelled = await claim_store_call(check_and_claim)
        cancelled = cancelled or context_cancelled
        if isinstance(outcome, UUID):
            return _refused_reuse(
                request,
                delivery_id,
                "correlation_reused_by_different_command: "
                f"command_id={outcome} holds this correlation with "
                "different content, so no rung was run; issue the "
                "command on a new correlation_id",
            )
        # OMN-27774: the delivery id is the replay key, so it must not answer
        # different content. The first command keeps its terminal slot.
        if outcome.content_conflict:
            return _refused_reuse(
                request,
                delivery_id,
                "delivery_id_reused_by_different_command: "
                f"delivery_id={delivery_id} already holds different content, "
                "so no rung was run; publish the command as a new message",
            )
        hand_backs = port if isinstance(port, ProtocolDelegationHandBackPort) else None
        resumed: ModelDelegationHandBack | None = None
        if not outcome.won and hand_backs is not None:
            # OMN-28148: a stopping runtime handed this run back. Exactly one
            # delivery takes it up.
            resumed, interrupted = await claim_store_call(
                partial(_take_up, hand_backs, delivery_id, request.correlation_id)
            )
            cancelled = cancelled or interrupted
            if resumed is not None and outcome.served_terminal is not None:
                # The answer arrived while the run waited for this runtime and
                # was published then; a replay here would be a second answer.
                return None
        if resumed is None and not outcome.won and outcome.served_terminal is not None:
            replayed = terminal_from_record(outcome.served_terminal)
            if replayed is not None:
                # OMN-20383: a replay answers the same delivery it was recorded
                # for, so it keeps that command's id; a record written before
                # the id existed is filled with this delivery's own.
                if replayed.command_id is None:
                    return replayed.model_copy(update={"command_id": delivery_id})
                return replayed
        if not outcome.won and resumed is None:
            # OMN-27775: the winner owns this delivery and has not finished.
            # Dispatching here would run and bill the inference twice, and
            # returning would acknowledge the record: if the winner then hands
            # the run back, nothing delivers it again. Keep the record until
            # the winner answers (it publishes) or hands back (take it up).
            if (
                hand_backs is None
                or context is None
                or outcome.served_terminal is not None
                # A winner that cannot hand back ends the run itself.
                or not self._may_hand_back(hand_backs, request)
            ):
                return None
            if cancelled:
                # The runtime is stopping: waiting is not possible and returning
                # would acknowledge a record the winner may still hand back.
                raise asyncio.CancelledError
            taken_up = await _await_winner(
                port,
                hand_backs,
                delivery_id,
                request.correlation_id,
                context.deadline_at,
            )
            if taken_up is None:
                return None
            resumed, cancelled = taken_up

        hand_back_token = _current_hand_back.set(
            None
            if hand_backs is None
            or context is None
            or not self._may_hand_back(hand_backs, request)
            else _hand_back_of(hand_backs, delivery_id, request.correlation_id)
        )
        resumed_token = _current_resumed_run.set(resumed)
        if cancelled:
            # The shutdown landed during a store call: deliver it to the
            # dispatch, which hands the run back or answers the command with
            # its shutdown terminal (OMN-20117, OMN-28148).
            current = asyncio.current_task()
            if current is not None:
                current.cancel()
        # OMN-24903: this call owns the claim, so it ends it. A raise anywhere
        # on the way to a terminal is that terminal; a dispatch that does not
        # return is cut off inside _await_dispatch before the claim's deadline.
        try:
            terminal = await self._dispatch_and_build_terminal(
                request, claim_deadline=claim_deadline
            )
        finally:
            _current_resumed_run.reset(resumed_token)
            _current_hand_back.reset(hand_back_token)
        record: dict[str, object] = {
            "cls": type(terminal).__name__,
            "data": terminal.model_dump(mode="json"),
        }
        terminal_outcome, _ = await claim_store_call(
            partial(port.record_terminal, delivery_id=delivery_id, terminal=record)
        )
        if not terminal_outcome.won:
            # The reaper (or another worker) already holds this command's one
            # terminal and this result was kept as attempt evidence. Returning
            # None makes the wiring publish nothing, so the wire carries no
            # second terminal for the command.
            return None
        return terminal


def _refused_reuse(
    request: ModelDelegateSkillRequest, delivery_id: UUID, error_message: str
) -> ModelDelegateSkillFailed:
    """The typed terminal for an identifier reused by a different command."""
    return ModelDelegateSkillFailed(
        status="failed",
        prompt_text=request.prompt,
        correlation_id=request.correlation_id,
        task_type=request.task_type,
        tenant_id=_request_tenant_id(request),
        provenance=request.provenance,
        error_message=error_message,
        terminal_failure_cause=(
            EnumDelegationTerminalFailureCause.REFUSED_BEFORE_DISPATCH
        ),
        attempts_count=0,
        command_id=delivery_id,
    )


def _take_up(
    hand_backs: ProtocolDelegationHandBackPort,
    delivery_id: UUID,
    correlation_id: UUID,
) -> ModelDelegationHandBack | None:
    """Take the run a stopping runtime handed back, if there is one (OMN-28148)."""
    if not hand_backs.hand_backs(
        delivery_id=delivery_id, correlation_id=correlation_id
    ):
        return None
    return hand_backs.take_back(delivery_id=delivery_id, correlation_id=correlation_id)


async def _await_winner(
    port: ProtocolDelegationIdempotencyPort,
    hand_backs: ProtocolDelegationHandBackPort,
    delivery_id: UUID,
    correlation_id: UUID,
    deadline_at: datetime,
) -> tuple[ModelDelegationHandBack, bool] | None:
    """Wait on the winner of a claim this delivery lost (OMN-27775).

    Returns the winner's hand-back when this delivery takes the run up, with a
    flag saying a cancellation arrived while it was taken, and ``None`` once an
    answer is held or the run's deadline has passed (the reaper closes it then).
    A cancellation otherwise escapes, so a waiting record stays unacknowledged
    and is delivered again.
    """

    def read() -> tuple[bool, ModelDelegationHandBack | None]:
        # The claim row exists, so this only reads what the winner left.
        outcome = port.claim(delivery_id=delivery_id, correlation_id=correlation_id)
        if outcome.served_terminal is not None:
            return True, None
        return False, _take_up(hand_backs, delivery_id, correlation_id)

    poll_seconds = process_delegation_losing_claim_config().poll_milliseconds / 1000
    while datetime.now(UTC) < deadline_at:
        await asyncio.sleep(poll_seconds)
        (answered, taken), cancelled = await claim_store_call(read)
        if taken is not None:
            # Taken up is taken: no other delivery can, so this one runs it.
            return taken, cancelled
        if answered:
            return None
        if cancelled:
            raise asyncio.CancelledError
    return None


def _hand_back_of(
    port: ProtocolDelegationHandBackPort, delivery_id: UUID, correlation_id: UUID
) -> Callable[[int, int | None], bool]:
    """The hand-back of one claimed delivery, called as the runtime stops."""

    def _hand_back(executed_ms: int, queue_wait_ms: int | None) -> bool:
        try:
            port.hand_back(
                delivery_id=delivery_id,
                correlation_id=correlation_id,
                record=ModelDelegationHandBack(
                    executed_ms=executed_ms,
                    queue_wait_ms=queue_wait_ms,
                    handed_back_at=datetime.now(UTC),
                ),
            )
        except Exception:
            # Unrecorded, the next runtime could not take it up: end it here.
            logger.exception(
                "delegation not handed back, ending it: correlation_id=%s",
                correlation_id,
            )
            return False
        logger.warning(
            "delegation handed back to the next runtime: correlation_id=%s "
            "command_id=%s executed_ms=%s",
            correlation_id,
            delivery_id,
            executed_ms,
        )
        return True

    return _hand_back


def _numeric_bound(schema: dict[str, object], key: str) -> int | float | None:
    value = schema.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value


def _impossible_bound(schema: dict[str, object], path: str) -> str | None:
    if not isinstance(schema, dict):
        return None
    type_value = schema.get("type")
    if type_value in ("number", "integer"):
        lower_key = "exclusiveMinimum" if "exclusiveMinimum" in schema else "minimum"
        upper_key = "exclusiveMaximum" if "exclusiveMaximum" in schema else "maximum"
        lower = _numeric_bound(schema, lower_key)
        upper = _numeric_bound(schema, upper_key)
        if lower is not None and upper is not None:
            exclusive = lower_key.startswith("exclusive") or upper_key.startswith(
                "exclusive"
            )
            if lower > upper or (lower == upper and exclusive):
                return f"{path}: {lower_key}={lower} is above {upper_key}={upper}"
    for lower_key, upper_key, expected_type in (
        ("minLength", "maxLength", "string"),
        ("minItems", "maxItems", "array"),
        ("minProperties", "maxProperties", "object"),
    ):
        if type_value == expected_type:
            lower = _numeric_bound(schema, lower_key)
            upper = _numeric_bound(schema, upper_key)
            if lower is not None and upper is not None and lower > upper:
                return f"{path}: {lower_key}={lower} is above {upper_key}={upper}"
    all_of = schema.get("allOf")
    if isinstance(all_of, list):
        for index, member in enumerate(all_of):
            if isinstance(member, dict):
                found = _impossible_bound(member, f"{path}.allOf[{index}]")
                if found is not None:
                    return found
    if type_value == "object":
        properties = schema.get("properties")
        required = schema.get("required")
        if isinstance(properties, dict) and isinstance(required, list):
            for name in required:
                if isinstance(name, str) and isinstance(properties.get(name), dict):
                    found = _impossible_bound(
                        properties[name], f"{path}.properties.{name}"
                    )
                    if found is not None:
                        return found
    if type_value == "array":
        min_items = _numeric_bound(schema, "minItems")
        items = schema.get("items")
        if min_items is not None and min_items >= 1 and isinstance(items, dict):
            return _impossible_bound(items, f"{path}.items")
    return None


def _output_bounds_no_answer_can_meet(
    response_contract: dict[str, object] | None,
) -> str | None:
    if not isinstance(response_contract, dict):
        return None
    return _impossible_bound(response_contract, "$")


def _request_tenant_id(request: ModelDelegateSkillRequest) -> str | None:
    return (
        request.tenant_id
        or get_settings().onex_tenant_id
        or local_tenant_identity_or_none()
    )


def _request_reap_context(
    request: ModelDelegateSkillRequest,
) -> ModelDelegationReapContext | None:
    try:
        budget = resolve_task_class_execution_budget(request.task_type)
    except ValueError:
        return None
    requested = request.requested_timeout_seconds
    ceiling = budget.task_class_timeout_ceiling_seconds
    execution_seconds = (
        ceiling if requested is None or requested > ceiling else requested
    )
    config = process_delegation_reaper_config()
    source = execution_budget_source(request.task_type)
    evidence = (
        None
        if requested is not None and requested > ceiling
        else budget_evidence_for(budget, source, requested)
    )
    return ModelDelegationReapContext(
        correlation_id=request.correlation_id,
        task_type=request.task_type,
        tenant_id=_request_tenant_id(request),
        ticket_id=_request_ticket_id(request),
        caller_lane=_request_caller_lane(request),
        session_id=_request_session_id(request),
        provenance=request.provenance,
        runtime_instance_id=DELEGATION_RUNTIME_INSTANCE_ID,
        request=request,
        budget_evidence=evidence,
        budget_source=source,
        # Grace is the whole recovery window after execution. Adding the
        # caller's delivery margin again delays recovery beyond budget + grace.
        deadline_at=datetime.now(UTC)
        + timedelta(seconds=execution_seconds + config.grace_seconds),
    )
