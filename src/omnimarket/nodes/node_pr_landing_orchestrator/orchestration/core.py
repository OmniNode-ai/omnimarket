# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One orchestrator leg: stored row plus one message to next row plus emissions.

Under plan 5.1 revision 1 (OMN-19829, public knowledge-base,
plans/2026-09-27-pr-landing-state-machine-revision.md), the reducer owns
transitions (T6). The orchestrator owns:

* section 6: prompts and ticks request conditional PR reads. Only the
  outstanding reply becomes observations keyed by the per-PR read sequence;
* OBSERVED's evaluation, issued at once whenever a step leaves the row there;
* the in-row outbox (F6, F8, F9) and one GitHub effect in flight per PR (R4),
  with every arm or enqueue carrying its expected head (the intent's head) and
  passed through node_pr_arm_gate_compute before it is queued. A withheld arm is
  never queued, so the row's ``armed`` flag is cleared with it;
* a green head GitHub reports armed (auto-merge or merge queue) and dirty gets one
  conflict request per (head, base head) (OMN-20750, AC-M9), never an arm or
  enqueue (the arm gate already withholds on DIRTY);
* before that gate, the ledger's gate facts (OMN-20866, :mod:`.gate_facts`): a
  green head of a PR a HOLD row holds, of a lab-proof repository with no PASS
  lab proof for the head, or whose facts cannot be read is kept pending, its
  reason named on the transition, and read again on the next poll;
* the completion bound per state entry (R2a, R2b): applied on the tick, tagged
  (episode, state_entry_generation), never in PARKED, once per entry;
* the events: one transitioned per transition with the orchestrator-owned
  per-key ``seq``; agent-needed once per (head, reason); one merged or closed
  terminal per (PR, episode) (P4, F9, F10).

Time and ids come from the message and row. The green-head gate is the only
external read. The handler wraps the leg in a retrying ``state_io`` CAS.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid5

from pydantic import BaseModel

from omnimarket.events.pr_arm_gate import (
    EnumArmActionMode,
    EnumArmDecision,
    ModelArmCandidate,
    ModelArmGatePolicy,
    ModelArmGateRequest,
)
from omnimarket.events.pr_head_check.enum_head_check_verdict import (
    EnumHeadCheckVerdict,
)
from omnimarket.events.pr_landing.model_pr_landing_check_attempt import (
    ModelPrLandingCheckAttempt,
)
from omnimarket.events.pr_landing_companion import (
    EnumPrLandingCompanionOp,
    EnumPrLandingCompanionOutcomeKind,
)
from omnimarket.events.pr_landing_github.enum_pr_landing_github_failure_reason import (
    EnumPrLandingGithubFailureReason,
)
from omnimarket.events.pr_landing_github.enum_pr_landing_github_mode import (
    EnumPrLandingGithubMode,
)
from omnimarket.events.pr_landing_github.enum_pr_landing_github_operation import (
    EnumPrLandingGithubOperation,
)
from omnimarket.events.pr_landing_github.model_github_check_run_fact import (
    run_id_from_details_url,
)
from omnimarket.events.pr_landing_github.model_github_pr_state_fact import (
    ModelGithubPrStateFact,
)
from omnimarket.events.pr_landing_github.model_pr_landing_github_request import (
    ModelPrLandingGithubRequest,
)
from omnimarket.events.pr_landing_reduce import ModelPrLandingReduceInput
from omnimarket.events.pr_lifecycle_fix.model_fix_command import (
    EnumPrBlockReason,
    ModelPrLifecycleFixCommand,
)
from omnimarket.events.pr_state import EnumPrState
from omnimarket.events.topics import (
    PR_LANDING_COMPANION_OUTCOME_TOPIC_V1,
    PR_LANDING_GITHUB_COMPLETED_TOPIC_V1,
    PR_LANDING_GITHUB_FAILED_TOPIC_V1,
    PR_MERGED_TOPIC_V1,
)
from omnimarket.models.pr_landing_github.model_landing_frozen_triple import (
    ModelLandingFrozenTriple,
)
from omnimarket.models.pr_landing_github_failure_reason_rules import NO_REQUEST_REASONS
from omnimarket.models.pr_landing_goal import ModelPrLandingGoalJudged
from omnimarket.models.pr_landing_lab_proof import (
    EnumPrLandingLabProofOutcome,
    ModelPrLandingLabProofRequested,
    ModelPrLandingLabProofResult,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models.enum_pr_landing_agent_reason import (
    EnumPrLandingAgentReason,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models.enum_pr_landing_arm_method import (
    EnumPrLandingArmMethod,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models.enum_pr_landing_companion_outcome import (
    EnumPrLandingCompanionOutcome,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models.enum_pr_landing_companion_status import (
    EnumPrLandingCompanionStatus,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models.enum_pr_landing_intent_kind import (
    EnumPrLandingIntentKind,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models.enum_pr_landing_observation_kind import (
    EnumPrLandingObservationKind,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models.enum_pr_landing_state import (
    EnumPrLandingState,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_agent_needed import (
    ModelPrLandingAgentNeeded,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_closed import (
    ModelPrLandingClosed,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_conflict_command import (
    ModelPrLandingConflictCommand,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_gate_facts import (
    EnumPrLandingWithheldReason,
    ModelPrLandingGateDecision,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_ingress import (
    ModelPrLandingAutobindPrompt,
    ModelPrLandingCompanionOutcomeIngress,
    ModelPrLandingGithubCompletedIngress,
    ModelPrLandingGithubFailedIngress,
    ModelPrLandingGoalJudgedIngress,
    ModelPrLandingLabProofResultIngress,
    ModelPrLandingMergedIngress,
    ModelPrLandingObservedPrompt,
    ModelPrLandingReconcileCommand,
    PrLandingOrchestratorInput,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_intent import (
    ModelPrLandingIntent,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_merged import (
    ModelPrLandingMerged,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_observation import (
    ModelPrLandingObservation,
    landing_key,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_state import (
    ModelPrLandingState,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_transitioned import (
    ModelPrLandingTransitioned,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_workflow_row import (
    ModelPrLandingAgentNeededKey,
    ModelPrLandingCheckRunRef,
    ModelPrLandingConflictKey,
    ModelPrLandingInFlight,
    ModelPrLandingWorkflowRow,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.gate_facts import (
    decide_gate,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.goal_admission import (
    decide_goal,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.outbox import (
    PR_LANDING_NAMESPACE,
    companion_command_id,
    effect_correlation_id,
    is_product_arm,
    next_sendable,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.ports import (
    ProtocolPrLandingArmGate,
    ProtocolPrLandingGateFacts,
    ProtocolPrLandingHeadCheckClassifier,
    ProtocolPrLandingReducer,
    call_reducer,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.snapshot import (
    snapshot_observations,
    ticket_ids_in,
)

# Per-state completion bounds, from the contract's state_machine timeout_ms
# (fixture state_bounds_ms). PARKED has none (R2a); NEEDS_AGENT starts at 24h.
DEFAULT_STATE_BOUNDS: Mapping[EnumPrLandingState, timedelta | None] = {
    EnumPrLandingState.OBSERVED: timedelta(milliseconds=300_000),
    EnumPrLandingState.PARKED: None,
    EnumPrLandingState.COMPANION_PENDING: timedelta(milliseconds=1_800_000),
    EnumPrLandingState.COMPANION_OPEN: timedelta(milliseconds=7_200_000),
    EnumPrLandingState.CHECKS_PENDING: timedelta(milliseconds=7_200_000),
    EnumPrLandingState.READY: timedelta(milliseconds=900_000),
    EnumPrLandingState.ARMED: timedelta(milliseconds=14_400_000),
    EnumPrLandingState.NEEDS_AGENT: timedelta(milliseconds=86_400_000),
}

_TERMINAL = frozenset({EnumPrLandingState.MERGED, EnumPrLandingState.CLOSED})
_RECONCILED = frozenset(
    state
    for state in EnumPrLandingState
    if state not in _TERMINAL  # every non-terminal row, PARKED included (section 6)
)
# Heads remembered as already asked for a lab proof; older ones cannot be a head again
# in practice, and the row stays bounded.
_LAB_PROOF_MEMORY = 20
# OBSERVED evaluates at once; a well-formed reducer leaves OBSERVED in one step.
_MAX_EVALUATIONS = 4
GATE_RELATION_RE = re.compile(r"^[a-z_][a-z0-9_]*\.[a-z_][a-z0-9_]*$")
GATE_ENV_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")

_OPERATION_BY_KIND: Mapping[EnumPrLandingIntentKind, EnumPrLandingGithubOperation] = {
    EnumPrLandingIntentKind.GITHUB_ARM: EnumPrLandingGithubOperation.ARM_AUTO_MERGE,
    EnumPrLandingIntentKind.GITHUB_ENQUEUE: EnumPrLandingGithubOperation.ENQUEUE,
    EnumPrLandingIntentKind.GITHUB_DISARM: EnumPrLandingGithubOperation.DISARM,
    EnumPrLandingIntentKind.GITHUB_RERUN: EnumPrLandingGithubOperation.RERUN_RUNS,
    EnumPrLandingIntentKind.GITHUB_UPDATE_BRANCH: EnumPrLandingGithubOperation.UPDATE_BRANCH,
    EnumPrLandingIntentKind.GITHUB_READ_HEAD_CHECKS: EnumPrLandingGithubOperation.READ_HEAD_CHECKS,
    EnumPrLandingIntentKind.GITHUB_READ_PR_STATE: EnumPrLandingGithubOperation.READ_PR_STATE,
}
_READ_OPERATIONS = frozenset(
    {
        EnumPrLandingGithubOperation.READ_HEAD_CHECKS,
        EnumPrLandingGithubOperation.READ_PR_STATE,
    }
)
_PRE_SEND_REFUSALS = NO_REQUEST_REASONS | {EnumPrLandingGithubFailureReason.QUOTA_FLOOR}
# GitHub mergeable_state values under which a green head is not yet ready.
_MERGE_STATES_NOT_SETTLED = frozenset({"unknown", "blocked", "unstable"})
# GitHub's mergeable_state for a PR that conflicts with its base (OMN-20750).
_MERGE_STATE_CONFLICTED = "dirty"
_OP_BY_COMPANION_KIND: Mapping[EnumPrLandingIntentKind, EnumPrLandingCompanionOp] = {
    EnumPrLandingIntentKind.COMPANION_DERIVE: EnumPrLandingCompanionOp.DERIVE,
    EnumPrLandingIntentKind.COMPANION_REGENERATE: EnumPrLandingCompanionOp.REGENERATE,
    EnumPrLandingIntentKind.COMPANION_VERIFY: EnumPrLandingCompanionOp.VERIFY,
}


@dataclass(frozen=True)
class PrLandingGateFactsConfig:
    """Where the arm decision reads its ledger facts, and which repos need a lab pass.

    Built from the contract's ``landing_gate_facts`` block (OMN-20866).
    """

    # Rule 24: a runtime-affecting PR in these repositories lands only with a
    # PASS lab proof for its head. The workflow reads no changed-file class, so
    # every PR of these repositories counts as runtime-affecting (unknown
    # fails closed as runtime).
    lab_proof_repos: frozenset[str]
    # The ledger projection must have projected a row within this bound, else a
    # hold written since could not be seen and the holds read UNKNOWN.
    ledger_freshness_bound: timedelta
    dsn_env: str
    hold_state_relation: str
    ledger_rows_relation: str
    lab_proof_receipts_relation: str

    def requires_lab_proof(self, repository: str) -> bool:
        """GitHub identifies a repository independently of owner and name casing."""
        return any(
            repo.casefold() == repository.casefold() for repo in self.lab_proof_repos
        )

    def __post_init__(self) -> None:
        for name in (
            "hold_state_relation",
            "ledger_rows_relation",
            "lab_proof_receipts_relation",
        ):
            if not GATE_RELATION_RE.fullmatch(getattr(self, name)):
                msg = f"{name} must be a lowercase schema.table identifier"
                raise ValueError(msg)
        if not GATE_ENV_RE.fullmatch(self.dsn_env):
            msg = "dsn_env must be an environment variable name"
            raise ValueError(msg)


@dataclass(frozen=True)
class PrLandingOrchestratorConfig:
    """Operator-controlled knobs. Defaults are shadow mode (plan 5.5, wave 3).

    The handler builds this from the ``landing_config`` block of the node's
    contract.yaml (OMN-20866); these defaults apply only where a caller builds
    the config itself.
    """

    # The mode of every GitHub mutation and companion command, unless the
    # repository is named in github_mode_by_repository.
    github_mode: EnumPrLandingGithubMode = EnumPrLandingGithubMode.DRY_RUN
    github_mode_by_repository: Mapping[str, EnumPrLandingGithubMode] = field(
        default_factory=dict
    )
    # Mutations that stay dry_run in every repository, whatever its mode: the
    # classes another owner still acts on (no dual owner).
    dry_run_operations: frozenset[EnumPrLandingGithubOperation] = frozenset()
    arm_policy: ModelArmGatePolicy = field(default_factory=ModelArmGatePolicy)
    head_checks_poll_interval: timedelta = timedelta(minutes=2)
    state_bounds: Mapping[EnumPrLandingState, timedelta | None] = field(
        default_factory=lambda: dict(DEFAULT_STATE_BOUNDS)
    )
    # Base branches the workflow lands into; any other base parks the row.
    served_base_refs: frozenset[str] = frozenset({"dev", "main"})
    # Repositories whose PRs need no change-control companion. Every repo that
    # publishes the autobind command needs one unless it is named here.
    companion_exempt_repos: frozenset[str] = frozenset()
    # Repositories landing through a merge queue; every other repo arms auto-merge.
    queue_repos: frozenset[str] = frozenset()
    # Until the producer builds op=verify (T10 treats it as derive), the tick
    # does not verify open companions; companion merged waits for T12.
    verify_open_companions_on_tick: bool = False
    # Repositories whose PR-state observations (the PR watcher's feed) prompt
    # a read, as a push prompt does. Every other repository's observation is
    # dropped.
    observed_prompt_repos: frozenset[str] = frozenset()
    # The ledger gate facts every green head is checked against before an arm
    # (OMN-20866). None, the default of a hand-built config, reads none; the
    # contract declares them, so the runtime always reads them.
    gate_facts: PrLandingGateFactsConfig | None = None
    # OMN-20866: how old a goal judgment may be and still allow an arm. The
    # contract declares it; None reads no judgment (a hand-built config).
    goal_fact_max_age: timedelta | None = None

    def companion_required(self, repository: str) -> bool:
        return repository not in self.companion_exempt_repos

    def github_mode_for(self, repository: str) -> EnumPrLandingGithubMode:
        return self.github_mode_by_repository.get(repository, self.github_mode)

    def mutation_mode(
        self, repository: str, operation: EnumPrLandingGithubOperation
    ) -> EnumPrLandingGithubMode:
        """The mode one GitHub mutation is sent with (reads are always enforce)."""
        if operation in self.dry_run_operations:
            return EnumPrLandingGithubMode.DRY_RUN
        return self.github_mode_for(repository)

    def companion_dry_run(self, repository: str) -> bool:
        return self.github_mode_for(repository) is EnumPrLandingGithubMode.DRY_RUN

    def arm_method(self, repository: str) -> EnumPrLandingArmMethod:
        if repository in self.queue_repos:
            return EnumPrLandingArmMethod.QUEUE
        return EnumPrLandingArmMethod.AUTO_MERGE


@dataclass(frozen=True)
class PrLandingOrchestratorPorts:
    """The pure nodes one leg calls in process."""

    reducer: ProtocolPrLandingReducer
    arm_gate: ProtocolPrLandingArmGate
    classifier: ProtocolPrLandingHeadCheckClassifier
    # The read of the ledger gate facts; None withholds every green head of a
    # config that declares the gate (fail closed).
    gate_facts: ProtocolPrLandingGateFacts | None = None


@dataclass(frozen=True)
class PrLandingStepResult:
    """The row to persist (None: nothing to persist) and what to publish."""

    row: ModelPrLandingWorkflowRow | None
    emitted: tuple[BaseModel, ...] = ()
    dropped_reason: str | None = None


_log = logging.getLogger(__name__)


_LANDING_WRITE_KINDS = frozenset(
    {EnumPrLandingIntentKind.GITHUB_ARM, EnumPrLandingIntentKind.GITHUB_ENQUEUE}
)


def _retire_work(
    row: ModelPrLandingWorkflowRow, landing: ModelPrLandingState
) -> ModelPrLandingWorkflowRow:
    """Only a PR refresh can cross CLOSED to confirm a reopen. MERGED is final."""
    closed = landing.state is EnumPrLandingState.CLOSED
    flight = row.effect_in_flight
    read_pr = EnumPrLandingIntentKind.GITHUB_READ_PR_STATE
    if flight and flight.intent.kind is not read_pr:
        flight = None
    return row.model_copy(
        update={
            "landing": landing.model_copy(update={"outbox": ()}),
            "pending_read": closed and row.pending_read,
            "effect_in_flight": flight if closed else None,
        }
    )


class _Leg:
    """Mutable working state of one leg. Never escapes :func:`run_leg`."""

    def __init__(
        self,
        row: ModelPrLandingWorkflowRow,
        *,
        now: datetime,
        config: PrLandingOrchestratorConfig,
        ports: PrLandingOrchestratorPorts,
    ) -> None:
        self.row = row
        self.now = now
        self.config = config
        self.ports = ports
        self.emitted: list[BaseModel] = []

    # ------------------------------------------------------------------ reduce

    async def apply(
        self,
        observation: ModelPrLandingObservation,
        *,
        withheld_reason: str | None = None,
    ) -> bool:
        """Return whether the reducer took a transition.

        Drain local intents in the transition write. Only GitHub effects
        wait for the single outstanding request (R4).
        """
        before = self.row.landing
        output = await call_reducer(
            self.ports.reducer,
            ModelPrLandingReduceInput(state=before, observation=observation),
        )
        if output.trigger is None:
            return False
        after = output.state
        self.row = self.row.model_copy(update={"landing": after})
        self.emitted.append(
            ModelPrLandingTransitioned(
                repository=after.repository,
                pr_number=after.pr_number,
                head_sha=after.head_sha,
                seq=after.seq,
                from_state=before.state if before is not None else None,
                to_state=after.state,
                trigger=output.trigger,
                intents=output.intents,
                transitioned_at=observation.observed_at,
                withheld_reason=withheld_reason,
            )
        )
        self._terminal(before, after, observation.observed_at)
        self._drain_local(before, observation.observed_at)
        return True

    async def apply_and_evaluate(
        self,
        observation: ModelPrLandingObservation,
        *,
        withheld_reason: str | None = None,
    ) -> None:
        moved = await self.apply(observation, withheld_reason=withheld_reason)
        evaluations = 0
        while (
            moved
            and self.row.landing is not None
            and self.row.landing.state is EnumPrLandingState.OBSERVED
            and evaluations < _MAX_EVALUATIONS
        ):
            evaluations += 1
            moved = await self.apply(self._evaluation(observation.observed_at))

    def _evaluation(self, at: datetime) -> ModelPrLandingObservation:
        landing = self.row.landing
        assert landing is not None  # only called while the row sits in OBSERVED
        return ModelPrLandingObservation(
            repository=landing.repository,
            pr_number=landing.pr_number,
            landing_key=landing_key(landing.repository, landing.pr_number),
            head_sha=landing.head_sha,
            kind=EnumPrLandingObservationKind.EVALUATION,
            observed_at=at,
            source_topic="internal:pr-landing-evaluation",
            source_event_id=f"{self.row.landing_key}:evaluation:{landing.seq}",
            ticket_ids=landing.ticket_ids,
            companion_required=self.config.companion_required(landing.repository),
            base_served=(self.row.base_ref or "") in self.config.served_base_refs,
        )

    def _drain_local(self, before: ModelPrLandingState | None, at: datetime) -> None:
        """Send every outbox entry that is not a GitHub effect, in order (F8).

        agent_needed becomes the agent-needed event, deduplicated per (head,
        reason); companion intents become the autobind command with an op. A
        companion arm (``github.arm`` with ``target_pr``) is a companion write,
        which keeps the producer's credential (plan 5.4), so it goes out as
        ``companion.verify``, whose repair arms the companion.
        """
        landing = self.row.landing
        if landing is None:
            return
        kept: list[ModelPrLandingIntent] = []
        verify_sent = False
        for entry in landing.outbox:
            if entry.kind is EnumPrLandingIntentKind.AGENT_NEEDED:
                self._agent_needed(entry, before, landing, at)
            elif entry.kind in _OP_BY_COMPANION_KIND or entry.target_pr is not None:
                if entry.kind is EnumPrLandingIntentKind.COMPANION_DERIVE or (
                    entry.kind is EnumPrLandingIntentKind.COMPANION_REGENERATE
                ):
                    self.companion_command(entry, at)
                elif not verify_sent:
                    verify_sent = True
                    self.companion_command(
                        entry.model_copy(
                            update={
                                "kind": EnumPrLandingIntentKind.COMPANION_VERIFY,
                                "target_pr": None,
                            }
                        ),
                        at,
                    )
            else:
                kept.append(entry)
        if len(kept) != len(landing.outbox):
            self.row = self.row.model_copy(
                update={"landing": landing.model_copy(update={"outbox": tuple(kept)})}
            )

    async def arm_method_for(
        self, verdict: EnumHeadCheckVerdict
    ) -> EnumPrLandingArmMethod | None:
        """The arm gate's answer for a green head, before the reducer writes an arm.

        The reducer arms only when the observation names a method; None is the
        gate withholding (plan 5.1: every arm or enqueue passes the gate first).
        """
        landing = self.row.landing
        if landing is None or verdict is not EnumHeadCheckVerdict.GREEN:
            return None
        if not await _arm_allowed(
            landing,
            self.row.merge_state_status or landing.merge_state,
            self.config,
            self.ports.arm_gate,
        ):
            return None
        return self.config.arm_method(landing.repository)

    async def gate_decision(self, head_sha: str) -> ModelPrLandingGateDecision:
        """The ledger gate facts' answer for a green head (OMN-20866), fail-closed.

        A draft or held (title or label) row is parked by the reducer and
        never reaches an arm, so it needs no read.
        """
        landing = self.row.landing
        gate = self.config.gate_facts
        if not self.row.tickets_match_admission:
            return ModelPrLandingGateDecision(
                withheld=EnumPrLandingWithheldReason.MUTATION_NOT_AUTHORIZED,
                detail="PR tickets do not match the admitted tickets",
            )
        if gate is None or landing is None or landing.draft or landing.held:
            return ModelPrLandingGateDecision()
        port = self.ports.gate_facts
        if port is None:
            return ModelPrLandingGateDecision(
                withheld=EnumPrLandingWithheldReason.LEDGER_HOLDS_UNKNOWN,
                detail="no gate facts reader is wired",
            )
        read = (landing.repository, landing.pr_number, head_sha, self.now)
        try:
            facts = await port.read(*read)
            if not facts.matches_read(*read):
                return ModelPrLandingGateDecision(
                    withheld=EnumPrLandingWithheldReason.LEDGER_HOLDS_UNKNOWN,
                    detail="gate facts do not match this read",
                )
        except Exception as exc:  # fail closed on any reader failure
            return ModelPrLandingGateDecision(
                withheld=EnumPrLandingWithheldReason.LEDGER_HOLDS_UNKNOWN,
                detail=f"{type(exc).__name__}: {exc}",
            )
        return decide_gate(
            facts,
            now=self.now,
            lab_proof_required=gate.requires_lab_proof(landing.repository),
            ledger_freshness_bound=gate.ledger_freshness_bound,
        )

    # --------------------------------------------------------------- lab proof

    async def ask_for_lab_proof(
        self, head_sha: str, gate: ModelPrLandingGateDecision
    ) -> None:
        """Ask once for the proof of a head that only its absence stops."""
        landing = self.row.landing
        if (
            gate.withheld is not EnumPrLandingWithheldReason.LAB_PASS_MISSING
            or landing is None
            or landing.draft
            or landing.held
            # The proof runs the head's code on a lab host: never a fork's, and
            # never one whose origin was not read.
            or self.row.head_in_base_repository is not True
            or head_sha in self.row.lab_proof_requested
            or self.goal_decision(head_sha).withheld is not None
            or (self.row.merge_state_status or "").lower() == _MERGE_STATE_CONFLICTED
        ):
            return
        # Would the arm gate arm a proven head? Asked as an acting lane would, since
        # a proof request is not a GitHub write.
        acting = replace(
            self.config,
            arm_policy=self.config.arm_policy.model_copy(
                update={"action_mode": EnumArmActionMode.ENFORCE}
            ),
        )
        if not await _arm_allowed(
            landing,
            self.row.merge_state_status or landing.merge_state,
            acting,
            self.ports.arm_gate,
        ):
            return
        if gate.lab_failed_ref is not None:
            self.hand_over_failed_proof(head_sha, gate.lab_failed_ref)
            return
        asked = (*self.row.lab_proof_requested, head_sha)[-_LAB_PROOF_MEMORY:]
        self.row = self.row.model_copy(update={"lab_proof_requested": asked})
        self.emitted.append(
            ModelPrLandingLabProofRequested(
                correlation_id=uuid5(
                    PR_LANDING_NAMESPACE,
                    f"{self.row.landing_key}|lab-proof|{head_sha}",
                ),
                repository=landing.repository,
                pr_number=landing.pr_number,
                head_sha=head_sha,
                requested_at=self.now,
            )
        )

    def hand_over_failed_proof(self, head_sha: str, detail: str) -> None:
        """A proof that did not pass is work for an agent, never a repeat request."""
        landing = self.row.landing
        if landing is None or landing.head_sha != head_sha:
            return
        self._agent_needed(
            ModelPrLandingIntent(
                kind=EnumPrLandingIntentKind.AGENT_NEEDED,
                repository=landing.repository,
                pr_number=landing.pr_number,
                head_sha=head_sha,
                agent_reason=EnumPrLandingAgentReason.REAL_RED,
                detail=f"lab proof did not pass: {detail}"[:500],
            ),
            landing,
            landing,
            self.now,
        )

    # ------------------------------------------------------------------ events

    def _agent_needed(
        self,
        intent: ModelPrLandingIntent,
        before: ModelPrLandingState | None,
        after: ModelPrLandingState,
        at: datetime,
    ) -> None:
        assert intent.agent_reason is not None  # the intent model guarantees it
        key = ModelPrLandingAgentNeededKey(
            head_sha=after.head_sha, reason=intent.agent_reason
        )
        if key in self.row.agent_needed_sent:
            return
        self.row = self.row.model_copy(
            update={"agent_needed_sent": (*self.row.agent_needed_sent, key)}
        )
        self.emitted.append(
            ModelPrLandingAgentNeeded(
                repository=after.repository,
                pr_number=after.pr_number,
                head_sha=after.head_sha,
                reason=intent.agent_reason,
                from_state=before.state if before is not None else after.state,
                detail=intent.detail,
                seq=after.seq,
                raised_at=at,
            )
        )

    def _terminal(
        self,
        before: ModelPrLandingState | None,
        after: ModelPrLandingState,
        at: datetime,
    ) -> None:
        if after.state not in _TERMINAL:
            return
        self.row = _retire_work(self.row, after)
        if before and before.state is after.state and before.episode == after.episode:
            return
        if after.episode in self.row.terminal_episodes:
            return
        self.row = self.row.model_copy(
            update={"terminal_episodes": (*self.row.terminal_episodes, after.episode)}
        )
        fields = after.model_dump(
            include={"repository", "pr_number", "head_sha", "seq", "episode"}
        )
        if after.state is EnumPrLandingState.MERGED:
            self.emitted.append(ModelPrLandingMerged(**fields, merged_at=at))
        else:
            self.emitted.append(ModelPrLandingClosed(**fields, closed_at=at))

    def companion_command(self, intent: ModelPrLandingIntent, at: datetime) -> None:
        """A companion intent goes to the producer as the autobind command with an op."""
        op = _OP_BY_COMPANION_KIND[intent.kind]
        if intent.command_id is not None:
            correlation = companion_command_id(self.row.landing_key, intent.command_id)
        else:
            landing = self.row.landing
            entry = landing.state_entry_generation if landing is not None else 0
            correlation = uuid5(
                PR_LANDING_NAMESPACE,
                f"{self.row.landing_key}|{op.value}|{intent.head_sha or '-'}|{entry}|{at.isoformat()}",
            )
        tickets = self.row.landing.ticket_ids if self.row.landing is not None else ()
        self.emitted.append(
            ModelPrLifecycleFixCommand(
                correlation_id=correlation,
                pr_number=intent.pr_number,
                repo=intent.repository,
                block_reason=EnumPrBlockReason.RECEIPT_EVIDENCE_SOURCE_AUTOBIND,
                ticket_id=tickets[0] if tickets else None,
                op=op,
                dry_run=self.config.companion_dry_run(intent.repository),
                requested_at=at,
            )
        )

    def conflict_request(self, *, green: bool) -> None:
        """Request conflict work for a green head GitHub reports armed and dirty.

        One request per (head, base head), taking update_branch's mode: dry_run in
        every repository while the landing controller owns conflict work
        (plan slice S8).
        """
        landing = self.row.landing
        if landing is None:
            return
        if not green:
            return
        if landing.state in _TERMINAL or landing.state is EnumPrLandingState.PARKED:
            return
        if (self.row.merge_state_status or "").lower() != _MERGE_STATE_CONFLICTED:
            return
        # The reducer reserves an arm before dispatch. Only the PR
        # observation can confirm that GitHub has armed this dirty head.
        if not self.row.github_armed:
            return
        if landing.draft or landing.held:
            return
        if landing.head_sha is None:
            return
        key = ModelPrLandingConflictKey(
            head_sha=landing.head_sha, base_sha=self.row.base_sha
        )
        if key in self.row.conflict_requested:
            return
        self.row = self.row.model_copy(
            update={"conflict_requested": (*self.row.conflict_requested, key)}
        )
        self.emitted.append(
            ModelPrLandingConflictCommand(
                correlation_id=uuid5(
                    PR_LANDING_NAMESPACE,
                    f"{self.row.landing_key}|conflict|{landing.head_sha}|{self.row.base_sha or '-'}",
                ),
                pr_number=self.row.pr_number,
                repo=self.row.repository,
                block_reason=EnumPrBlockReason.CONFLICT,
                ticket_id=landing.ticket_ids[0] if landing.ticket_ids else None,
                dry_run=self.config.mutation_mode(
                    self.row.repository, EnumPrLandingGithubOperation.UPDATE_BRANCH
                )
                is EnumPrLandingGithubMode.DRY_RUN,
                requested_at=self.now,
            )
        )

    # ---------------------------------------------------------------- dispatch

    def want_read(self) -> None:
        self.row = self.row.model_copy(update={"pending_read": True})

    def _align_check_head(
        self, landing: ModelPrLandingState, *, restore_poll: bool
    ) -> None:
        """Keep one current poll, even when a legacy row retained earlier heads."""
        head = landing.head_sha
        row = self.row
        kind = EnumPrLandingIntentKind.GITHUB_READ_HEAD_CHECKS
        queued: list[ModelPrLandingIntent] = []
        has_poll = False
        for intent in landing.outbox:
            if intent.kind is kind and intent.target_pr is None:
                if has_poll or not head or intent.head_sha != head:
                    continue
                has_poll = True
            queued.append(intent)
        if (
            restore_poll
            and head
            and not queued
            and landing.state is EnumPrLandingState.CHECKS_PENDING
        ):
            queued.append(
                ModelPrLandingIntent(
                    kind=kind,
                    repository=landing.repository,
                    pr_number=landing.pr_number,
                    head_sha=head,
                )
            )
        if tuple(queued) != landing.outbox:
            row = row.model_copy(
                update={"landing": landing.model_copy(update={"outbox": tuple(queued)})}
            )
        if row.head_checks_head_sha != head:
            # Unbound legacy data cannot authorize a conditional read or a re-run.
            # Preserve its deadline: a read may have completed on this head.
            row = row.model_copy(
                update={
                    "head_checks_read_at": row.head_checks_read_at
                    if row.head_checks_head_sha is None
                    else None,
                    "head_checks_head_sha": None,
                    "head_checks_etag": None,
                    "check_runs": (),
                }
            )
        self.row = row

    def dispatch(
        self, *, restore_poll: bool = False, read_detail: str | None = None
    ) -> None:
        """Send at most one GitHub effect, and only when none is in flight (R4)."""
        # Preserve the latest prompt time both when queuing and when sending.
        # Reconciliation has already checked expiry at the tick's own time.
        if self.row.pending_read:
            self.now = max(self.now, self.row.updated_at)
        if self.row.effect_in_flight is not None:
            return
        if self.row.landing is not None:
            self._align_check_head(self.row.landing, restore_poll=restore_poll)
        row = self.row
        landing = row.landing
        if row.pending_read:
            read_id = row.reads_issued + 1
            intent = ModelPrLandingIntent(
                kind=EnumPrLandingIntentKind.GITHUB_READ_PR_STATE,
                detail=read_detail,
                repository=row.repository,
                pr_number=row.pr_number,
                head_sha=landing.head_sha if landing is not None else None,
            )
            self.row = row.model_copy(
                update={"pending_read": False, "reads_issued": read_id}
            )
            self._send(intent, read_id=read_id)
            return
        if landing is None:
            return
        index = next_sendable(
            landing.outbox,
            head_checks_read_at=row.head_checks_read_at,
            poll_interval=self.config.head_checks_poll_interval,
            now=self.now,
        )
        if index is None:
            return
        intent = landing.outbox[index]
        remaining = landing.outbox[:index] + landing.outbox[index + 1 :]
        # F8: the entry leaves the outbox in the same write that records it in flight.
        self.row = row.model_copy(
            update={"landing": landing.model_copy(update={"outbox": remaining})}
        )
        if self._goal_refuses(intent):
            return
        self._send(intent, read_id=None)

    def goal_decision(self, head_sha: str) -> ModelPrLandingGateDecision:
        """The goal rule's answer for a head (OMN-20866), fail-closed.

        The newest time the row knows stands for now: an effect's answer is
        timed at its send, and a judgment folded since then is later.
        """
        landing = self.row.landing
        bound = self.config.goal_fact_max_age
        if bound is None or landing is None or landing.draft or landing.held:
            return ModelPrLandingGateDecision()
        return decide_goal(
            self.row.goal,
            head_sha,
            now=max(self.now, self.row.updated_at),
            max_age=bound,
        )

    def _goal_refuses(self, intent: ModelPrLandingIntent) -> bool:
        """Judge an arm or enqueue of this PR again as it is sent (OMN-20866)."""
        if intent.kind not in _LANDING_WRITE_KINDS or intent.target_pr is not None:
            return False
        refusal = self.goal_decision(intent.head_sha or "").reason_text
        if refusal is None:
            return False
        # Never sent; like a moved frozen triple, the row is left to its bound.
        _log.warning(
            "pr-landing %s %s refused: %s",
            self.row.landing_key,
            intent.kind.value,
            refusal,
        )
        self.row = self.row.model_copy(update={"write_refusal": refusal})
        return True

    def _moved_members(self, intent: ModelPrLandingIntent) -> tuple[str, ...]:
        """The frozen members an arm or enqueue of this PR no longer matches."""
        row = self.row
        landing, frozen = row.landing, row.frozen_triple
        if (
            intent.kind not in _LANDING_WRITE_KINDS
            or intent.target_pr is not None
            or frozen is None
            or landing is None
            or frozen.head_sha != (intent.head_sha or landing.head_sha)
        ):
            return ()
        return frozen.moved_members(row.base_ref, row.base_sha, landing.head_sha)

    def refuse_moved(self, intent: ModelPrLandingIntent) -> bool:
        """Name a moved frozen member on the row and in the log."""
        moved = self._moved_members(intent)
        if not moved:
            return False
        refusal = f"frozen triple moved: {', '.join(moved)}"
        _log.warning(
            "pr-landing %s %s refused: %s",
            self.row.landing_key,
            intent.kind.value,
            refusal,
        )
        self.row = self.row.model_copy(update={"write_refusal": refusal})
        return True

    def _send(self, intent: ModelPrLandingIntent, *, read_id: int | None) -> None:
        if self.refuse_moved(intent):
            # Never sent; like a failed arm, the row is left to its bound.
            return
        row = self.row
        number = row.dispatches + 1
        correlation = effect_correlation_id(row.landing_key, number, intent)
        request = self._request(intent, correlation)
        self.row = row.model_copy(
            update={
                "dispatches": number,
                "effect_in_flight": ModelPrLandingInFlight(
                    correlation_id=correlation,
                    intent=intent,
                    read_id=read_id,
                    sent_at=self.now,
                ),
            }
        )
        if request is not None:
            self.emitted.append(request)
        else:
            # Nothing addressable to send (a re-run with no known run id, a
            # GraphQL op before the node id is known): release the slot.
            self.row = self.row.model_copy(update={"effect_in_flight": None})

    def _request(
        self, intent: ModelPrLandingIntent, correlation: UUID
    ) -> ModelPrLandingGithubRequest | None:
        row = self.row
        landing = row.landing
        operation = _OPERATION_BY_KIND[intent.kind]
        mode = (
            EnumPrLandingGithubMode.ENFORCE
            if operation in _READ_OPERATIONS
            else self.config.mutation_mode(row.repository, operation)
        )
        fields: dict[str, object] = {
            "correlation_id": correlation,
            "operation": operation,
            "mode": mode,
            "repository": row.repository,
            "pr_number": row.pr_number,
            "head_sha": intent.head_sha
            or (landing.head_sha if landing is not None else None),
        }
        if operation is EnumPrLandingGithubOperation.READ_PR_STATE:
            # A legacy ETag alone cannot recover the tickets its response named.
            fields["etag"] = (
                row.pr_state_etag if row.observed_ticket_ids is not None else None
            )
        elif operation is EnumPrLandingGithubOperation.READ_HEAD_CHECKS:
            fields["etag"] = row.head_checks_etag
            # The base's required contexts decide which checks block (OMN-20866).
            fields["base_ref"] = row.base_ref
        elif operation is EnumPrLandingGithubOperation.RERUN_RUNS:
            run_ids = sorted(
                {ref.run_id for ref in row.check_runs if ref.check in intent.check_runs}
            )
            if not run_ids:
                return None
            fields["run_ids"] = tuple(run_ids)
        elif operation in (
            EnumPrLandingGithubOperation.ARM_AUTO_MERGE,
            EnumPrLandingGithubOperation.ENQUEUE,
            EnumPrLandingGithubOperation.DISARM,
        ):
            if row.pr_node_id is None:
                return None
            fields["pr_node_id"] = row.pr_node_id
            if operation is EnumPrLandingGithubOperation.DISARM:
                armed = landing.armed if landing is not None else None
                fields["armed_method"] = (
                    armed or EnumPrLandingArmMethod.AUTO_MERGE
                ).value
        if (
            intent.kind in _LANDING_WRITE_KINDS
            and intent.target_pr is None
            and row.frozen_triple is not None
        ):
            # The effect checks the branch name against its own live read. The sha is not
            # sent: this row's base_sha is the pull request's recorded base, not the tip.
            fields["frozen_base_ref"] = row.frozen_triple.base_ref
        if (
            fields["head_sha"] is None
            and operation is not EnumPrLandingGithubOperation.READ_PR_STATE
        ):
            return None
        return ModelPrLandingGithubRequest.model_validate(fields)

    # ------------------------------------------------------------------- bound

    async def expire_bound(self) -> None:
        """R2a, R2b: one expiry per (episode, state entry), never in PARKED."""
        landing = self.row.landing
        if landing is None:
            return
        bound = self.config.state_bounds.get(landing.state)
        if bound is None or self.now - landing.entered_state_at < bound:
            return
        tag = (landing.episode, landing.state_entry_generation)
        if self.row.bound_expired_for == tag:
            return
        self.row = self.row.model_copy(update={"bound_expired_for": tag})
        await self.apply_and_evaluate(
            ModelPrLandingObservation(
                repository=landing.repository,
                pr_number=landing.pr_number,
                landing_key=landing_key(landing.repository, landing.pr_number),
                head_sha=landing.head_sha,
                kind=EnumPrLandingObservationKind.BOUND_EXPIRED,
                observed_at=self.now,
                source_topic="internal:pr-landing-completion-bound",
                source_event_id=f"{self.row.landing_key}:bound:{tag[0]}:{tag[1]}",
                episode=landing.episode,
                state_entry_generation=landing.state_entry_generation,
            )
        )


def _new_row(
    repository: str, pr_number: int, now: datetime
) -> ModelPrLandingWorkflowRow:
    return ModelPrLandingWorkflowRow(
        repository=repository,
        pr_number=pr_number,
        landing_key=landing_key(repository, pr_number),
        updated_at=now,
    )


async def run_leg(
    row: ModelPrLandingWorkflowRow | None,
    message: PrLandingOrchestratorInput,
    *,
    config: PrLandingOrchestratorConfig,
    ports: PrLandingOrchestratorPorts,
) -> PrLandingStepResult:
    """Apply one consumed message to the stored row."""
    if row and row.landing and row.landing.state in _TERMINAL:
        # Older persisted rows can still hold work from the previous episode.
        clean = _retire_work(row, row.landing)
        if row.landing.state is EnumPrLandingState.MERGED:
            return PrLandingStepResult(
                row=clean if clean != row else None, dropped_reason="terminal row"
            )
        row = clean
    if isinstance(message, ModelPrLandingAutobindPrompt):
        return await _on_prompt(row, message, config=config, ports=ports)
    if isinstance(message, ModelPrLandingObservedPrompt):
        return await _on_observed(row, message, config=config, ports=ports)
    if row is None:
        return PrLandingStepResult(
            row=None, dropped_reason="no landing row for this PR"
        )
    if isinstance(message, ModelPrLandingGoalJudgedIngress):
        return _on_goal_judged(row, message, config=config, ports=ports)
    if isinstance(message, ModelPrLandingLabProofResultIngress):
        return _on_lab_proof_result(row, message, config=config, ports=ports)
    if isinstance(message, ModelPrLandingReconcileCommand):
        return await _on_reconcile(row, message, config=config, ports=ports)
    if isinstance(message, ModelPrLandingMergedIngress):
        return await _on_merged(row, message, config=config, ports=ports)
    if isinstance(message, ModelPrLandingCompanionOutcomeIngress):
        return await _on_companion_outcome(row, message, config=config, ports=ports)
    if isinstance(message, ModelPrLandingGithubCompletedIngress):
        return await _on_github_completed(row, message, config=config, ports=ports)
    return await _on_github_failed(row, message, config=config, ports=ports)


def _finish(
    leg: _Leg, original: ModelPrLandingWorkflowRow | None
) -> PrLandingStepResult:
    # Coalesced prompts share a read, but its time governs the next poll.
    newer_prompt = leg.row.pending_read and leg.now > leg.row.updated_at
    if leg.row == original and not leg.emitted and not newer_prompt:
        return PrLandingStepResult(row=None, dropped_reason="nothing changed")
    # Never moved back: an effect's answer is timed at its send, and how old a
    # goal judgment is counts from the newest time the row has seen (OMN-20866).
    at = leg.now if original is None else max(leg.now, original.updated_at)
    row = leg.row.model_copy(update={"updated_at": at})
    return PrLandingStepResult(row=row, emitted=tuple(leg.emitted))


async def _on_prompt(
    row: ModelPrLandingWorkflowRow | None,
    message: ModelPrLandingAutobindPrompt,
    *,
    config: PrLandingOrchestratorConfig,
    ports: PrLandingOrchestratorPorts,
) -> PrLandingStepResult:
    if message.is_companion_command:
        return PrLandingStepResult(
            row=None, dropped_reason="the workflow's own companion command"
        )
    now = message.requested_at
    start = row if row is not None else _new_row(message.repo, message.pr_number, now)
    leg = _Leg(start, now=now, config=config, ports=ports)
    leg.want_read()
    leg.dispatch()
    return _finish(leg, row)


async def _on_observed(
    row: ModelPrLandingWorkflowRow | None,
    message: ModelPrLandingObservedPrompt,
    *,
    config: PrLandingOrchestratorConfig,
    ports: PrLandingOrchestratorPorts,
) -> PrLandingStepResult:
    """I3 (OMN-20866): a watcher observation prompts a read for a named repository."""
    if message.repository not in config.observed_prompt_repos:
        return PrLandingStepResult(
            row=None, dropped_reason="repository not prompted by observations"
        )
    if row is None and message.state is not EnumPrState.OPEN:
        return PrLandingStepResult(
            row=None, dropped_reason="first sight of a PR that is not open"
        )
    landing = row.landing if row is not None else None
    if (
        landing
        and landing.state is EnumPrLandingState.CLOSED
        and message.state is not EnumPrState.OPEN
    ):
        return PrLandingStepResult(row=None, dropped_reason="terminal row")
    if row and message.repeats_read(row.effect_in_flight):
        return PrLandingStepResult(
            row=None, dropped_reason="watcher read already active"
        )
    start = row or _new_row(message.repository, message.pr_number, message.observed_at)
    leg = _Leg(start, now=message.observed_at, config=config, ports=ports)
    leg.want_read()
    leg.dispatch(read_detail=message.read_detail)
    return _finish(leg, row)


def _on_goal_judged(
    row: ModelPrLandingWorkflowRow,
    message: ModelPrLandingGoalJudgedIngress,
    *,
    config: PrLandingOrchestratorConfig,
    ports: PrLandingOrchestratorPorts,
) -> PrLandingStepResult:
    """Keep the newest goal judgment on the row; it prompts no read of its own."""
    if row.landing is not None and row.landing.state is EnumPrLandingState.MERGED:
        return PrLandingStepResult(row=None, dropped_reason="terminal row")
    if row.goal is not None and message.observed_at < row.goal.observed_at:
        return PrLandingStepResult(row=None, dropped_reason="older goal judgment")
    leg = _Leg(
        row,
        now=max(message.observed_at, row.updated_at),
        config=config,
        ports=ports,
    )
    judged = ModelPrLandingGoalJudged(**message.model_dump())
    leg.row = leg.row.model_copy(update={"goal": judged})
    leg.dispatch()
    return _finish(leg, row)


def _on_lab_proof_result(
    row: ModelPrLandingWorkflowRow,
    message: ModelPrLandingLabProofResultIngress,
    *,
    config: PrLandingOrchestratorConfig,
    ports: PrLandingOrchestratorPorts,
) -> PrLandingStepResult:
    """Keep the result on the row. It authorizes nothing: the gate reads the proof."""
    landing = row.landing
    if landing is None or landing.state in _TERMINAL:
        return PrLandingStepResult(row=None, dropped_reason="no active landing")
    if (
        message.head_sha != landing.head_sha
        or message.head_sha not in row.lab_proof_requested
    ):
        return PrLandingStepResult(
            row=None, dropped_reason="a proof of another head or one not asked for"
        )
    result = ModelPrLandingLabProofResult(**message.model_dump())
    if row.lab_proof == result:
        return PrLandingStepResult(row=None, dropped_reason="duplicate result")
    leg = _Leg(row, now=row.updated_at, config=config, ports=ports)
    leg.row = leg.row.model_copy(update={"lab_proof": result})
    if result.outcome is EnumPrLandingLabProofOutcome.PASSED:
        # The next check read is a full one, so the gate reads the proof.
        leg.row = leg.row.model_copy(update={"head_checks_etag": None})
    else:
        leg.hand_over_failed_proof(
            message.head_sha,
            f"{result.outcome.value} on {result.host or 'no host'} {result.detail}",
        )
    leg.dispatch()
    return _finish(leg, row)


async def _on_reconcile(
    row: ModelPrLandingWorkflowRow,
    message: ModelPrLandingReconcileCommand,
    *,
    config: PrLandingOrchestratorConfig,
    ports: PrLandingOrchestratorPorts,
) -> PrLandingStepResult:
    landing = row.landing
    if landing is not None and landing.state not in _RECONCILED:
        return PrLandingStepResult(row=None, dropped_reason="terminal row")
    leg = _Leg(row, now=message.requested_at, config=config, ports=ports)
    await leg.expire_bound()
    landing = leg.row.landing
    if (
        config.verify_open_companions_on_tick
        and landing is not None
        and landing.state is EnumPrLandingState.COMPANION_OPEN
    ):
        # Until the mirror publishes companion merges (T12), the tick verifies
        # every open companion so its merge is seen (section 6).
        leg.companion_command(
            ModelPrLandingIntent(
                kind=EnumPrLandingIntentKind.COMPANION_VERIFY,
                repository=landing.repository,
                pr_number=landing.pr_number,
                head_sha=landing.head_sha,
                detail=f"reconcile tick {message.tick_id}",
            ),
            message.requested_at,
        )
    leg.want_read()
    leg.dispatch(restore_poll=True)
    return _finish(leg, row)


async def _on_merged(
    row: ModelPrLandingWorkflowRow,
    message: ModelPrLandingMergedIngress,
    *,
    config: PrLandingOrchestratorConfig,
    ports: PrLandingOrchestratorPorts,
) -> PrLandingStepResult:
    # An authoritative merge can retire the first PR read before its reply.
    flight = row.effect_in_flight
    if row.landing is None and (flight is None or flight.read_id is None):
        return PrLandingStepResult(row=None, dropped_reason="no active landing")
    merged_at = datetime.fromisoformat(message.merged_at)
    leg = _Leg(row, now=merged_at, config=config, ports=ports)
    await leg.apply_and_evaluate(
        ModelPrLandingObservation(
            repository=row.repository,
            pr_number=row.pr_number,
            landing_key=landing_key(row.repository, row.pr_number),
            kind=EnumPrLandingObservationKind.MERGED,
            observed_at=merged_at,
            source_topic=PR_MERGED_TOPIC_V1,
            source_event_id=message.event_id,
            ticket_ids=(message.ticket,) if message.ticket else (),
        )
    )
    return _finish(leg, row)


async def _on_companion_outcome(
    row: ModelPrLandingWorkflowRow,
    message: ModelPrLandingCompanionOutcomeIngress,
    *,
    config: PrLandingOrchestratorConfig,
    ports: PrLandingOrchestratorPorts,
) -> PrLandingStepResult:
    if row.landing is None or message.correlation_id is None:
        return PrLandingStepResult(
            row=None, dropped_reason="an outcome with no row or no command id"
        )
    # The outcome carries no time of its own; the row's latest time stands in.
    now = row.updated_at
    leg = _Leg(row, now=now, config=config, ports=ports)
    kind = _OUTCOME_KIND[message.kind]
    minted = kind is EnumPrLandingCompanionOutcome.MINTED
    declined = kind is EnumPrLandingCompanionOutcome.DECLINED
    if minted and message.occ_pr is None:
        return PrLandingStepResult(
            row=None, dropped_reason="a MINTED outcome with no occ_pr"
        )
    await leg.apply_and_evaluate(
        ModelPrLandingObservation(
            repository=row.repository,
            pr_number=row.pr_number,
            landing_key=landing_key(row.repository, row.pr_number),
            kind=EnumPrLandingObservationKind.COMPANION_OUTCOME,
            observed_at=now,
            source_topic=PR_LANDING_COMPANION_OUTCOME_TOPIC_V1,
            source_event_id=str(message.correlation_id),
            command_id=_answered_command_id(row, message.correlation_id),
            companion_outcome=kind,
            occ_pr=message.occ_pr if minted else None,
            # Unknown reads as not done, so verify and the companion arm follow.
            companion_stamped=bool(message.stamped) if minted else None,
            companion_armed=bool(message.armed) if minted else None,
            detail=(message.decline_reason or None) if declined else None,
        )
    )
    leg.dispatch()
    return _finish(leg, row)


_OUTCOME_KIND: Mapping[
    EnumPrLandingCompanionOutcomeKind, EnumPrLandingCompanionOutcome
] = {
    EnumPrLandingCompanionOutcomeKind.MINTED: EnumPrLandingCompanionOutcome.MINTED,
    EnumPrLandingCompanionOutcomeKind.DECLINED: EnumPrLandingCompanionOutcome.DECLINED,
    EnumPrLandingCompanionOutcomeKind.ERROR: EnumPrLandingCompanionOutcome.ERROR,
}


def _answered_command_id(row: ModelPrLandingWorkflowRow, correlation_id: UUID) -> str:
    """The reducer's command id this outcome answers (F5), or the raw id when none.

    The orchestrator sends each derive or regenerate with a correlation id
    derived from the reducer's command id, and the producer answers with it.
    An outcome for any other command keeps its raw id, which matches nothing,
    so the reducer drops it (row 14).
    """
    landing = row.landing
    in_flight = landing.companion.command_id if landing is not None else None
    if in_flight is not None and companion_command_id(row.landing_key, in_flight) == (
        correlation_id
    ):
        return in_flight
    return str(correlation_id)


def match_in_flight(
    row: ModelPrLandingWorkflowRow,
    message: ModelPrLandingGithubRequest
    | ModelPrLandingGithubCompletedIngress
    | ModelPrLandingGithubFailedIngress,
) -> ModelPrLandingInFlight | None:
    """Match a command or its reply against the outstanding dispatch."""
    in_flight = row.effect_in_flight
    if in_flight is None or in_flight.correlation_id != message.correlation_id:
        return None
    intent = in_flight.intent
    head = intent.head_sha or (row.landing.head_sha if row.landing else None)
    if (
        message.repository != row.repository
        or message.pr_number != row.pr_number
        or message.operation is not _OPERATION_BY_KIND.get(intent.kind)
        or message.head_sha != head
    ):
        return None
    if (
        not isinstance(message, ModelPrLandingGithubRequest)
        and message.pr_state is not None
        and message.pr_state.pr_number != row.pr_number
    ):
        return None
    return in_flight


async def _arm_allowed(
    state: ModelPrLandingState,
    merge_state: str | None,
    config: PrLandingOrchestratorConfig,
    arm_gate: ProtocolPrLandingArmGate,
) -> bool:
    """Use the same gate on a green verdict and on a serialized READY dispatch."""
    if state.draft or state.held:
        return False
    companion_ok = state.companion.status is EnumPrLandingCompanionStatus.MERGED or (
        state.companion.status is EnumPrLandingCompanionStatus.NONE
        and not config.companion_required(state.repository)
    )
    candidate = ModelArmCandidate(
        repo=state.repository,
        pr_number=state.pr_number,
        is_draft=state.draft,
        merge_state_status=merge_state.upper() if merge_state else None,
        # Only called for a GREEN verdict of the head-check classifier.
        head_check_verdict=EnumHeadCheckVerdict.GREEN,
        occ_companion_verified=companion_ok,
    )
    decision = await arm_gate.handle(
        ModelArmGateRequest(candidate=candidate, policy=config.arm_policy)
    )
    return decision.decision is EnumArmDecision.ARM


async def owns_mutation(
    row: ModelPrLandingWorkflowRow,
    command: ModelPrLandingGithubRequest,
    policy_read: ModelGithubPrStateFact,
    *,
    config: PrLandingOrchestratorConfig,
    arm_gate: ProtocolPrLandingArmGate,
) -> bool:
    """A previously sent product arm still belongs to this READY workflow."""
    landing = row.landing
    outstanding = match_in_flight(row, command)
    return (
        landing is not None
        and landing.state is EnumPrLandingState.READY
        and landing.head_sha == command.head_sha
        and row.pr_node_id == command.pr_node_id
        and row.tickets_match_admission
        and ticket_ids_in(policy_read.title) == landing.ticket_ids
        and row.base_ref == policy_read.base_ref
        and policy_read.base_sha is not None
        and row.base_sha == policy_read.base_sha
        and row.merge_state_status == policy_read.mergeable_state
        # _request leaves the merge method to the typed contract's default.
        and command.merge_method
        == ModelPrLandingGithubRequest.model_fields["merge_method"].default
        and outstanding is not None
        and not outstanding.recovery_uncertain
        and is_product_arm(outstanding.intent)
        # A matching snapshot alone cannot authorize an older READY command.
        and await _arm_allowed(landing, policy_read.mergeable_state, config, arm_gate)
    )


def _check_run_refs(
    message: ModelPrLandingGithubCompletedIngress,
) -> tuple[ModelPrLandingCheckRunRef, ...]:
    """Use the classifier's start-time and job-id order before resolving a rerun."""
    # A newer copy without an Actions link must not redirect to an older job.
    no_start = datetime.min.replace(tzinfo=UTC)
    newest = {
        fact.name: fact
        for fact in sorted(
            message.check_runs,
            key=lambda item: (item.started_at or no_start, item.check_run_id),
        )
    }
    return tuple(
        ModelPrLandingCheckRunRef(check=name, run_id=run_id)
        for name, fact in sorted(newest.items())
        if (run_id := run_id_from_details_url(fact.details_url))
    )


async def _on_github_completed(
    row: ModelPrLandingWorkflowRow,
    message: ModelPrLandingGithubCompletedIngress,
    *,
    config: PrLandingOrchestratorConfig,
    ports: PrLandingOrchestratorPorts,
) -> PrLandingStepResult:
    in_flight = match_in_flight(row, message)
    if in_flight is None:
        return PrLandingStepResult(
            row=None, dropped_reason="not the effect in flight (duplicate or stale)"
        )
    # The effect's answer carries no clock of its own; the leg's time is when
    # the effect was sent, the latest time this row knows.
    leg = _Leg(
        row.model_copy(update={"effect_in_flight": None}),
        now=in_flight.sent_at,
        config=config,
        ports=ports,
    )
    operation = message.operation
    restore_poll = False
    if operation is EnumPrLandingGithubOperation.READ_PR_STATE:
        await _apply_snapshot(leg, message, in_flight)
        # A watcher read also recovers pending rows saved without a poll.
        restore_poll = leg.row.reads_answered > row.reads_answered
    elif operation is EnumPrLandingGithubOperation.READ_HEAD_CHECKS:
        # A legacy dispatch can match the slot while naming a retired head.
        current = row.landing is not None and row.landing.head_sha == message.head_sha
        if current:
            await _apply_head_checks(leg, message)
        restore_poll = not current or message.not_modified
    elif (
        operation
        in (
            EnumPrLandingGithubOperation.ARM_AUTO_MERGE,
            EnumPrLandingGithubOperation.ENQUEUE,
        )
        and message.mode is EnumPrLandingGithubMode.ENFORCE
    ):
        await leg.apply_and_evaluate(
            ModelPrLandingObservation(
                repository=row.repository,
                pr_number=row.pr_number,
                landing_key=landing_key(row.repository, row.pr_number),
                head_sha=message.head_sha,
                kind=EnumPrLandingObservationKind.ARMED_CONFIRMED,
                observed_at=leg.now,
                source_topic=PR_LANDING_GITHUB_COMPLETED_TOPIC_V1,
                source_event_id=str(message.correlation_id),
            )
        )
    leg.dispatch(restore_poll=restore_poll)
    return _finish(leg, row)


async def _apply_snapshot(
    leg: _Leg,
    message: ModelPrLandingGithubCompletedIngress,
    in_flight: ModelPrLandingInFlight,
) -> None:
    read_id = in_flight.read_id
    if read_id is None or read_id <= leg.row.reads_answered:
        return
    leg.row = leg.row.model_copy(
        update={"reads_answered": read_id, "pr_state_etag": message.etag}
    )
    fact = message.pr_state
    if fact is None:  # 304: unchanged since the last read, nothing newer to apply
        if not leg.row.tickets_match_admission:
            await _recheck_waiting_arm(leg, message.correlation_id, base_changed=False)
        return
    authorized_base = (leg.row.base_ref, leg.row.base_sha)
    tickets = ticket_ids_in(fact.title)
    # A check-runs ETag covers neither target, PR mergeability nor ticket edits.
    base_changed = authorized_base != (fact.base_ref, fact.base_sha)
    refresh_checks = (
        base_changed
        or leg.row.merge_state_status != fact.mergeable_state
        or leg.row.observed_ticket_ids != tickets
    )
    leg.row = leg.row.model_copy(
        update={
            "observed_ticket_ids": tickets,
            "head_in_base_repository": fact.head_in_base_repository,
            "head_checks_etag": None if refresh_checks else leg.row.head_checks_etag,
            "pr_node_id": fact.pr_node_id,
            "base_ref": fact.base_ref,
            "merge_state_status": fact.mergeable_state,
            "base_sha": fact.base_sha,
            "github_armed": fact.auto_merge_armed or bool(fact.in_merge_queue),
        }
    )
    observations = snapshot_observations(
        landing=leg.row.landing,
        fact=fact,
        repository=leg.row.repository,
        read_id=read_id,
        observed_at=leg.now,
        source_event_id=str(message.correlation_id),
    )
    for observation in observations:
        await leg.apply_and_evaluate(observation)
    await _recheck_waiting_arm(leg, message.correlation_id, base_changed=base_changed)
    landing = leg.row.landing
    leg.conflict_request(
        green=landing is not None
        and landing.state in (EnumPrLandingState.READY, EnumPrLandingState.ARMED)
    )


async def _recheck_waiting_arm(
    leg: _Leg, correlation: UUID, *, base_changed: bool
) -> None:
    # A read can overtake a queued decision. Never rebind its green verdict
    # to a new target by overwriting the workflow row before dispatch.
    landing = leg.row.landing
    if (
        landing is not None
        and landing.state is EnumPrLandingState.READY
        and any(is_product_arm(entry) for entry in landing.outbox)
        and (
            not leg.row.tickets_match_admission
            or leg.row.base_sha is None
            or base_changed
            # READY holds a green check verdict, but the newer snapshot can
            # invalidate the arm gate's other inputs without either SHA moving.
            or await leg.arm_method_for(EnumHeadCheckVerdict.GREEN) != landing.armed
        )
    ):
        for entry in landing.outbox:
            leg.refuse_moved(entry)
        await _withhold_arm(
            leg,
            PR_LANDING_GITHUB_COMPLETED_TOPIC_V1,
            correlation,
            EnumPrLandingWithheldReason.MUTATION_NOT_AUTHORIZED.value,
        )


async def _apply_head_checks(
    leg: _Leg, message: ModelPrLandingGithubCompletedIngress
) -> None:
    leg.row = leg.row.model_copy(
        update={
            "head_checks_head_sha": leg.row.head_checks_head_sha
            if message.not_modified
            else message.head_sha,
            "head_checks_etag": message.etag,
            "head_checks_read_at": leg.now,
        }
    )
    if message.not_modified or message.head_sha is None:
        return  # No new verdict to classify.
    leg.row = leg.row.model_copy(update={"check_runs": _check_run_refs(message)})
    verdict = await leg.ports.classifier.classify(message, leg.row)
    if verdict.verdict is EnumHeadCheckVerdict.GREEN and (
        (leg.row.merge_state_status or "").lower() in _MERGE_STATES_NOT_SETTLED
        or (
            leg.row.base_ref is not None
            and leg.row.base_ref not in leg.config.served_base_refs
        )
    ):
        # A retarget can leave the PR pending on an unserved base without a
        # push. Wait for a served, settled snapshot before reading arm evidence.
        verdict = verdict.model_copy(update={"verdict": EnumHeadCheckVerdict.PENDING})
    withheld_reason: str | None = None
    if verdict.verdict is EnumHeadCheckVerdict.GREEN:
        gate = await leg.gate_decision(message.head_sha)
        await leg.ask_for_lab_proof(message.head_sha, gate)
        if gate.withheld is None:
            gate = leg.goal_decision(message.head_sha)
        if gate.withheld is not None:
            # A hold in force, no PASS lab proof for this head, or facts that
            # cannot be read: never armed. The head stays pending, its reason
            # named on the transition, and the next poll is a full read (no
            # etag) so a RELEASE or a new PASS is seen without a new push.
            verdict = verdict.model_copy(
                update={"verdict": EnumHeadCheckVerdict.PENDING}
            )
            withheld_reason = gate.reason_text
            leg.row = leg.row.model_copy(update={"head_checks_etag": None})
    if verdict.verdict is EnumHeadCheckVerdict.GREEN and message.head_sha:
        leg.row = leg.row.model_copy(
            update={
                "frozen_triple": ModelLandingFrozenTriple(
                    base_ref=leg.row.base_ref,
                    base_sha=leg.row.base_sha,
                    head_sha=message.head_sha,
                ),
                "write_refusal": None,
            }
        )
    arm_method = await leg.arm_method_for(verdict.verdict)
    await leg.apply_and_evaluate(
        ModelPrLandingObservation(
            repository=leg.row.repository,
            pr_number=leg.row.pr_number,
            landing_key=landing_key(leg.row.repository, leg.row.pr_number),
            head_sha=message.head_sha,
            kind=EnumPrLandingObservationKind.HEAD_CHECKS,
            observed_at=leg.now,
            source_topic=PR_LANDING_GITHUB_COMPLETED_TOPIC_V1,
            source_event_id=str(message.correlation_id),
            verdict=verdict.verdict,
            rerun_checks=verdict.rerun_checks,
            check_attempts=tuple(
                ModelPrLandingCheckAttempt(check=a.check, attempt=a.attempt)
                for a in verdict.check_attempts
            ),
            arm_method=arm_method,
        ),
        withheld_reason=withheld_reason,
    )
    # A head first read green while the newest PR read was dirty (the arm gate withholds the arm).
    leg.conflict_request(green=verdict.verdict is EnumHeadCheckVerdict.GREEN)


async def _withhold_arm(leg: _Leg, topic: str, correlation: UUID, reason: str) -> None:
    row = leg.row
    if row.landing is None:
        return
    moved = await leg.apply(
        ModelPrLandingObservation(
            repository=row.repository,
            pr_number=row.pr_number,
            landing_key=row.landing_key,
            head_sha=row.landing.head_sha,
            kind=EnumPrLandingObservationKind.GATE_WITHHELD,
            observed_at=leg.now,
            source_topic=topic,
            source_event_id=str(correlation),
        ),
        withheld_reason=reason,
    )
    if moved:
        # A release or new proof need not change GitHub's ETags.
        leg.row = leg.row.model_copy(
            update={"pr_state_etag": None, "head_checks_etag": None}
        )


async def _on_github_failed(
    row: ModelPrLandingWorkflowRow,
    message: ModelPrLandingGithubFailedIngress,
    *,
    config: PrLandingOrchestratorConfig,
    ports: PrLandingOrchestratorPorts,
) -> PrLandingStepResult:
    in_flight = match_in_flight(row, message)
    if in_flight is None:
        return PrLandingStepResult(
            row=None, dropped_reason="not the effect in flight (duplicate or stale)"
        )
    product_arm = is_product_arm(in_flight.intent)
    reason: str | None = None
    if message.reason is EnumPrLandingGithubFailureReason.GATE_WITHHELD:
        reason = message.detail
    elif product_arm and message.reason is EnumPrLandingGithubFailureReason.BASE_MOVED:
        # The effect compared the frozen base before any write (OMN-28008).
        reason = EnumPrLandingWithheldReason.MUTATION_NOT_AUTHORIZED.value
    elif product_arm and message.reason in _PRE_SEND_REFUSALS:
        if message.pr_state is not None:
            return PrLandingStepResult(
                row=None, dropped_reason="unexpected policy read"
            )
        reason = EnumPrLandingWithheldReason.MUTATION_NOT_AUTHORIZED.value
    # A pre-send refusal cannot settle an earlier uncertain write.
    if reason is not None and (
        not product_arm
        or in_flight.recovery_uncertain
        or row.landing is None
        or row.landing.head_sha != message.head_sha
        or reason not in EnumPrLandingWithheldReason
    ):
        return PrLandingStepResult(row=None, dropped_reason="not the current arm")
    leg = _Leg(
        row.model_copy(update={"effect_in_flight": None}),
        now=in_flight.sent_at,
        config=config,
        ports=ports,
    )
    if reason is not None:
        await _withhold_arm(
            leg, PR_LANDING_GITHUB_FAILED_TOPIC_V1, message.correlation_id, reason
        )
        # Honor a queued watcher refresh, otherwise wait for the normal poll.
        if leg.row.pending_read:
            leg.dispatch()
        return _finish(leg, row)
    leg.dispatch()
    return _finish(leg, row)


__all__: list[str] = [
    "DEFAULT_STATE_BOUNDS",
    "GATE_ENV_RE",
    "GATE_RELATION_RE",
    "PrLandingGateFactsConfig",
    "PrLandingOrchestratorConfig",
    "PrLandingOrchestratorPorts",
    "PrLandingStepResult",
    "match_in_flight",
    "owns_mutation",
    "run_leg",
]
